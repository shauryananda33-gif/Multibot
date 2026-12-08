"""Bounded, restart-safe SQLite-backed background backtest job runner."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from config import DATA_DIR
from nse_engine.futures import DataUnavailableError, run_futures_backtest
from nse_engine.options import run_options_backtest

_MAX_WORKERS = 2
_MAX_JOBS_RETAINED = 100
_EXECUTOR = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="fno-job")
_LOCK = threading.Lock()
_CANCEL_FLAGS: dict[str, threading.Event] = {}


def _jobs_db_path() -> Path:
    return DATA_DIR / "fno_jobs.db"


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(_jobs_db_path(), timeout=10.0)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fno_jobs (
            job_id TEXT PRIMARY KEY,
            owner_account_id TEXT NOT NULL DEFAULT 'admin',
            status TEXT NOT NULL,
            progress_pct REAL NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            payload_json TEXT NOT NULL,
            result_json TEXT,
            error_text TEXT
        )
        """
    )
    cols = {r[1] for r in con.execute("PRAGMA table_info(fno_jobs)").fetchall()}
    if "owner_account_id" not in cols:
        con.execute("ALTER TABLE fno_jobs ADD COLUMN owner_account_id TEXT NOT NULL DEFAULT 'admin'")
    return con


def mark_stale_jobs_on_startup() -> int:
    """Mark any in-flight jobs left by a prior process exit as INTERRUPTED."""
    with _LOCK:
        con = _connect()
        try:
            cur = con.execute(
                "UPDATE fno_jobs SET status = 'INTERRUPTED', updated_at = ?, "
                "error_text = 'Process restarted while job was running' "
                "WHERE status IN ('QUEUED', 'RUNNING')",
                (time.time(),),
            )
            con.commit()
            return int(cur.rowcount or 0)
        finally:
            con.close()


def _prune_old_jobs(con: sqlite3.Connection) -> None:
    con.execute(
        """
        DELETE FROM fno_jobs
        WHERE job_id NOT IN (
            SELECT job_id FROM fno_jobs ORDER BY created_at DESC LIMIT ?
        )
        """,
        (_MAX_JOBS_RETAINED,),
    )


def submit_fno_job(payload: dict[str, Any], *, owner_account_id: str) -> dict[str, Any]:
    if not owner_account_id or not owner_account_id.strip():
        raise ValueError("owner_account_id is required")
    owner = owner_account_id.strip()
    job_id = uuid.uuid4().hex[:12]
    now_ts = time.time()
    cancel_ev = threading.Event()
    with _LOCK:
        _CANCEL_FLAGS[job_id] = cancel_ev
        con = _connect()
        try:
            con.execute(
                "INSERT INTO fno_jobs (job_id, owner_account_id, status, progress_pct, created_at, updated_at, payload_json, result_json, error_text) "
                "VALUES (?, ?, 'QUEUED', 0.0, ?, ?, ?, NULL, NULL)",
                (job_id, owner, now_ts, now_ts, json.dumps(payload)),
            )
            _prune_old_jobs(con)
            con.commit()
        finally:
            con.close()

    def _run() -> None:
        with _LOCK:
            con = _connect()
            try:
                con.execute("UPDATE fno_jobs SET status='RUNNING', updated_at=? WHERE job_id=?", (time.time(), job_id))
                con.commit()
            finally:
                con.close()

        def _prog(done: int, total: int) -> None:
            if cancel_ev.is_set():
                raise InterruptedError("Job cancelled by user")
            pct = round((done / max(1, total)) * 100.0, 1)
            con_p = _connect()
            try:
                con_p.execute("UPDATE fno_jobs SET progress_pct=?, updated_at=? WHERE job_id=?", (pct, time.time(), job_id))
                con_p.commit()
            finally:
                con_p.close()

        try:
            kind = str(payload.get("kind") or "options").lower()
            legs = list(payload.get("legs") or [])
            if kind == "futures" or (len(legs) == 1 and str(legs[0].get("option_type", "")).upper() == "FUT"):
                res = run_futures_backtest(payload)
            else:
                res = run_options_backtest(payload, progress_cb=_prog)
            status = "CANCELLED" if cancel_ev.is_set() else "COMPLETED"
            with _LOCK:
                con = _connect()
                try:
                    con.execute(
                        "UPDATE fno_jobs SET status=?, progress_pct=100.0, updated_at=?, result_json=? WHERE job_id=?",
                        (status, time.time(), json.dumps(res), job_id),
                    )
                    con.commit()
                finally:
                    con.close()
        except (DataUnavailableError, InterruptedError, Exception) as exc:
            status = "CANCELLED" if isinstance(exc, InterruptedError) else "FAILED"
            with _LOCK:
                con = _connect()
                try:
                    con.execute(
                        "UPDATE fno_jobs SET status=?, updated_at=?, error_text=? WHERE job_id=?",
                        (status, time.time(), str(exc), job_id),
                    )
                    con.commit()
                finally:
                    con.close()
        finally:
            _CANCEL_FLAGS.pop(job_id, None)

    _EXECUTOR.submit(_run)
    return {"ok": True, "job_id": job_id, "owner_account_id": owner, "status": "QUEUED"}


def get_fno_job(
    job_id: str,
    *,
    requester_account_id: str,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    con = _connect()
    try:
        row = con.execute(
            "SELECT job_id, owner_account_id, status, progress_pct, created_at, updated_at, result_json, error_text "
            "FROM fno_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
    finally:
        con.close()
    if not row:
        return None
    owner = row[1]
    if not is_admin and owner != requester_account_id:
        raise PermissionError("Forbidden: cannot access another account's job")
    return {
        "ok": True,
        "job_id": row[0],
        "owner_account_id": owner,
        "status": row[2],
        "progress_pct": float(row[3]),
        "created_at": row[4],
        "updated_at": row[5],
        "result": json.loads(row[6]) if row[6] else None,
        "error": row[7],
    }


def cancel_fno_job(
    job_id: str,
    *,
    requester_account_id: str,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    with _LOCK:
        con = _connect()
        try:
            row = con.execute("SELECT owner_account_id, status FROM fno_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return None
            if not is_admin and row[0] != requester_account_id:
                raise PermissionError("Forbidden: cannot cancel another account's job")
            current = str(row[1])
            if current not in ("QUEUED", "RUNNING"):
                return {"ok": True, "job_id": job_id, "status": current, "cancelled": False}
            ev = _CANCEL_FLAGS.get(job_id)
            if ev is not None:
                ev.set()
            con.execute(
                "UPDATE fno_jobs SET status='CANCELLED', updated_at=? WHERE job_id=? AND status IN ('QUEUED','RUNNING')",
                (time.time(), job_id),
            )
            con.commit()
        finally:
            con.close()
    return {"ok": True, "job_id": job_id, "status": "CANCELLED", "cancelled": True}
