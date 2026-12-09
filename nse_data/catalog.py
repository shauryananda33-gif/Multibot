"""DuckDB + Parquet catalog for NSE/BSE index spot and options 1m historical data.

Strictly bounded memory (1536MB limit, 1 thread) for 6 GB ARM64 Oracle VM.
Never modifies original Parquet files. Preserves CC-BY-NC-4.0 attribution.
"""
from __future__ import annotations

import glob
import logging
import os
import re
from pathlib import Path
from typing import Any

import duckdb

from config import DATA_DIR
from nse_data.time_contract import (
    SourceTimeConvention,
    inspect_parquet_timestamp_contract,
    ist_trading_day_sql,
    session_close_utc_sql,
    session_open_utc_sql,
)

logger = logging.getLogger(__name__)

SUPPORTED_SYMBOLS: tuple[str, ...] = ("NIFTY", "BANKNIFTY", "SENSEX")

DATASET_PROVENANCE: dict[str, Any] = {
    "source": "thetrademarkk/india-index-options-1m",
    "licence": "CC-BY-NC-4.0",
    "usage_tier": "NON_COMMERCIAL_RESTRICTED",
    "commercial_clearance_required": True,
    "attribution": "thetrademarkk/india-index-options-1m (CC-BY-NC-4.0)",
    "is_current_dataset": False,
    "note": (
        "Historical research dataset ends Jul/Aug 2026 (non-current). "
        "Private research and engineering validation only; separate licence "
        "clearance is required before commercial customer-facing operation."
    ),
}

TIMEFRAME_SECONDS: dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "1d": 86400,
    "1w": 604800,
}

_VALID_OHLC_EXPR = (
    "open IS NOT NULL AND high IS NOT NULL AND low IS NOT NULL AND close IS NOT NULL "
    "AND open > 0 AND close > 0 AND high >= low "
    "AND high >= open AND high >= close AND low <= open AND low <= close"
)

_INVALID_REASON_EXPR = (
    "CASE "
    "WHEN open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL THEN 'NULL_OHLC' "
    "WHEN close <= 0 OR open <= 0 THEN 'NON_POSITIVE_PRICE' "
    "WHEN high < low THEN 'HIGH_LT_LOW' "
    "WHEN high < open OR high < close THEN 'HIGH_LT_OPEN_CLOSE' "
    "WHEN low > open OR low > close THEN 'LOW_GT_OPEN_CLOSE' "
    "ELSE 'OTHER_INVALID' END"
)

_SAFE_SYMBOL_RE = re.compile(r"^[A-Z0-9_-]{2,20}$")
_SAFE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Expiry settlement contract.
# The stored dataset carries no official exchange settlement/closing value, only
# 1-minute index OHLC. Settlement therefore uses the last bar whose IST timestamp
# falls inside the regular session [09:15, 15:30). The result is always labelled
# as a proxy and never presented as the official closing index value.
SETTLEMENT_RULE = "LAST_REGULAR_SESSION_BAR_CLOSE"
SETTLEMENT_IS_PROXY = True
# Final regular-session 1-minute bar (09:15..15:29 inclusive).
SETTLEMENT_SESSION_CLOSE_HM = "15:29"
SETTLEMENT_PROXY_NOTE = (
    "Dataset contains 1-minute index OHLC only; no official NSE/BSE settlement or "
    "closing index value is stored. This value is the last regular-session bar close "
    "and is an explicit proxy, not the official settlement price."
)
SETTLEMENT_FALLBACK_NOTE = (
    "When the 15:29 IST bar is absent (truncated or partially recorded session) the last "
    "available regular-session bar is used and settlement_fallback_used is true. When no "
    "regular-session bar exists at all, settlement fails closed with a typed reason."
)


def default_fno_dir() -> Path:
    return Path(os.getenv("MULTIBOT_FNO_DIR") or (DATA_DIR / "fno"))


def default_catalog_path() -> Path:
    return Path(os.getenv("MULTIBOT_FNO_CATALOG") or (DATA_DIR / "fno_catalog.duckdb"))


def open_duckdb(path: str | Path = ":memory:", *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection constrained for a 6 GB RAM / 1 vCPU VM (canonical UTC)."""
    tmp_dir = "/tmp/multibot_duckdb_tmp"
    os.makedirs(tmp_dir, exist_ok=True)
    con = duckdb.connect(str(path), read_only=read_only)
    con.execute("SET TimeZone = 'UTC'")
    con.execute("SET memory_limit = '1536MB'")
    con.execute("SET threads = 1")
    con.execute(f"SET temp_directory = '{tmp_dir}'")
    con.execute("SET max_temp_directory_size = '4GB'")
    return con


def _init_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS dataset_provenance (
            key VARCHAR PRIMARY KEY,
            val VARCHAR NOT NULL
        );
        CREATE TABLE IF NOT EXISTS spot_manifest (
            symbol VARCHAR PRIMARY KEY,
            file_path VARCHAR NOT NULL,
            file_size_bytes BIGINT NOT NULL,
            row_count BIGINT NOT NULL,
            min_trading_day VARCHAR NOT NULL,
            max_trading_day VARCHAR NOT NULL,
            trading_days BIGINT NOT NULL,
            invalid_ohlc_count BIGINT NOT NULL,
            zero_vol_count BIGINT NOT NULL,
            pos_vol_count BIGINT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expiry_manifest (
            symbol VARCHAR NOT NULL,
            expiry VARCHAR NOT NULL,
            file_path VARCHAR NOT NULL,
            file_size_bytes BIGINT NOT NULL,
            row_count BIGINT NOT NULL,
            min_trading_day VARCHAR NOT NULL,
            max_trading_day VARCHAR NOT NULL,
            min_strike INTEGER NOT NULL,
            max_strike INTEGER NOT NULL,
            invalid_ohlc_count BIGINT NOT NULL,
            missing_vol_count BIGINT NOT NULL,
            zero_vol_count BIGINT NOT NULL,
            pos_vol_count BIGINT NOT NULL,
            missing_oi_count BIGINT NOT NULL,
            zero_oi_count BIGINT NOT NULL,
            pos_oi_count BIGINT NOT NULL,
            PRIMARY KEY (symbol, expiry)
        );
        CREATE TABLE IF NOT EXISTS quarantine_audit (
            symbol VARCHAR NOT NULL,
            expiry VARCHAR NOT NULL,
            ts_ist VARCHAR NOT NULL,
            strike INTEGER,
            option_type VARCHAR,
            open_px DOUBLE,
            high_px DOUBLE,
            low_px DOUBLE,
            close_px DOUBLE,
            invalid_reason VARCHAR NOT NULL
        );
        """
    )


def build_or_refresh_catalog(
    fno_dir: str | Path | None = None,
    catalog_path: str | Path | None = None,
    *,
    force: bool = False,
) -> Path:
    """Build or refresh metadata-only DuckDB catalog one Parquet file at a time."""
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()
    cpath = Path(catalog_path) if catalog_path else default_catalog_path()
    cpath.parent.mkdir(parents=True, exist_ok=True)

    if cpath.exists() and not force:
        return cpath

    tmp_cpath = cpath.with_suffix(".duckdb.tmp")
    if tmp_cpath.exists():
        tmp_cpath.unlink()

    con = open_duckdb(tmp_cpath, read_only=False)
    try:
        _init_schema(con)
        for k, v in DATASET_PROVENANCE.items():
            con.execute("INSERT OR REPLACE INTO dataset_provenance VALUES (?, ?)", [str(k), str(v)])

        # 1. Spot index files
        for sym in SUPPORTED_SYMBOLS:
            sp = fdir / "index" / f"{sym}.parquet"
            if not sp.exists():
                continue
            sz = sp.stat().st_size
            sp_sql = str(sp).replace("'", "''")
            row = con.execute(
                f"""
                SELECT
                    COUNT(*)::BIGINT,
                    COALESCE(MIN(CAST(trading_day AS VARCHAR)), ''),
                    COALESCE(MAX(CAST(trading_day AS VARCHAR)), ''),
                    COUNT(DISTINCT trading_day)::BIGINT,
                    SUM(CASE WHEN NOT ({_VALID_OHLC_EXPR}) THEN 1 ELSE 0 END)::BIGINT,
                    SUM(CASE WHEN COALESCE(volume, 0) <= 0 THEN 1 ELSE 0 END)::BIGINT,
                    SUM(CASE WHEN COALESCE(volume, 0) > 0 THEN 1 ELSE 0 END)::BIGINT
                FROM read_parquet('{sp_sql}')
                """
            ).fetchone()
            con.execute(
                "INSERT OR REPLACE INTO spot_manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [sym, str(sp), sz, *row],
            )
            if row[4] and row[4] > 0:
                con.execute(
                    f"""
                    INSERT INTO quarantine_audit
                    SELECT ?, 'SPOT', CAST(timestamp AS VARCHAR), NULL, NULL,
                           open, high, low, close, {_INVALID_REASON_EXPR}
                    FROM read_parquet('{sp_sql}')
                    WHERE NOT ({_VALID_OHLC_EXPR})
                    """,
                    [sym],
                )

        # 2. Option expiry files (processed one file at a time -> minimal RAM)
        for sym in SUPPORTED_SYMBOLS:
            opt_files = sorted(glob.glob(str(fdir / "options" / sym / "*.parquet")))
            for fp in opt_files:
                ed = Path(fp).stem
                sz = os.path.getsize(fp)
                fp_sql = fp.replace("'", "''")
                row = con.execute(
                    f"""
                    SELECT
                        COUNT(*)::BIGINT,
                        COALESCE(MIN(CAST(trading_day AS VARCHAR)), ''),
                        COALESCE(MAX(CAST(trading_day AS VARCHAR)), ''),
                        COALESCE(MIN(CAST(strike AS INTEGER)), 0),
                        COALESCE(MAX(CAST(strike AS INTEGER)), 0),
                        SUM(CASE WHEN NOT ({_VALID_OHLC_EXPR}) THEN 1 ELSE 0 END)::BIGINT,
                        SUM(CASE WHEN volume IS NULL THEN 1 ELSE 0 END)::BIGINT,
                        SUM(CASE WHEN volume IS NOT NULL AND volume <= 0 THEN 1 ELSE 0 END)::BIGINT,
                        SUM(CASE WHEN volume IS NOT NULL AND volume > 0 THEN 1 ELSE 0 END)::BIGINT,
                        SUM(CASE WHEN open_interest IS NULL THEN 1 ELSE 0 END)::BIGINT,
                        SUM(CASE WHEN open_interest IS NOT NULL AND open_interest <= 0 THEN 1 ELSE 0 END)::BIGINT,
                        SUM(CASE WHEN open_interest IS NOT NULL AND open_interest > 0 THEN 1 ELSE 0 END)::BIGINT
                    FROM read_parquet('{fp_sql}')
                    """
                ).fetchone()
                con.execute(
                    "INSERT OR REPLACE INTO expiry_manifest VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [sym, ed, fp, sz, *row],
                )
                if row[5] and row[5] > 0:
                    con.execute(
                        f"""
                        INSERT INTO quarantine_audit
                        SELECT ?, ?, CAST(timestamp AS VARCHAR), CAST(strike AS INTEGER),
                               CAST(option_type AS VARCHAR), open, high, low, close, {_INVALID_REASON_EXPR}
                        FROM read_parquet('{fp_sql}')
                        WHERE NOT ({_VALID_OHLC_EXPR})
                        """,
                        [sym, ed],
                    )
    finally:
        con.close()

    os.replace(tmp_cpath, cpath)
    return cpath


def _ensure_catalog(fno_dir: str | Path | None = None, catalog_path: str | Path | None = None) -> Path:
    cpath = Path(catalog_path) if catalog_path else default_catalog_path()
    if not cpath.exists():
        return build_or_refresh_catalog(fno_dir=fno_dir, catalog_path=cpath, force=False)
    return cpath


def get_data_audit_summary(
    fno_dir: str | Path | None = None,
    catalog_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return full provenance, coverage, quality, and dated-futures availability."""
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()
    cpath = _ensure_catalog(fdir, catalog_path)
    con = open_duckdb(cpath, read_only=True)
    try:
        spot_rows = con.execute(
            "SELECT symbol, file_size_bytes, row_count, min_trading_day, max_trading_day, "
            "trading_days, invalid_ohlc_count, zero_vol_count, pos_vol_count "
            "FROM spot_manifest ORDER BY symbol"
        ).fetchall()
        opt_rows = con.execute(
            "SELECT symbol, COUNT(*), SUM(file_size_bytes), SUM(row_count), "
            "MIN(expiry), MAX(expiry), MIN(min_trading_day), MAX(max_trading_day), "
            "MIN(min_strike), MAX(max_strike), SUM(invalid_ohlc_count), "
            "SUM(missing_vol_count), SUM(zero_vol_count), SUM(pos_vol_count), "
            "SUM(missing_oi_count), SUM(zero_oi_count), SUM(pos_oi_count) "
            "FROM expiry_manifest GROUP BY symbol ORDER BY symbol"
        ).fetchall()
        q_rows = con.execute(
            "SELECT symbol, invalid_reason, COUNT(*) FROM quarantine_audit GROUP BY symbol, invalid_reason ORDER BY symbol, invalid_reason"
        ).fetchall()
    finally:
        con.close()

    fut_files = sorted(glob.glob(str(fdir / "futures" / "*" / "*.parquet")))
    return {
        "ok": True,
        "provenance": dict(DATASET_PROVENANCE),
        "spot": {
            r[0]: {
                "size_mb": round(r[1] / (1024 * 1024), 2),
                "rows": int(r[2]),
                "min_day": r[3],
                "max_day": r[4],
                "trading_days": int(r[5]),
                "invalid_ohlc": int(r[6]),
                "volume_zero_or_unavailable": int(r[7]),
                "volume_positive": int(r[8]),
                "note": "Index spot carries 0 volume; never filter spot liquidity by volume.",
            }
            for r in spot_rows
        },
        "options": {
            r[0]: {
                "files": int(r[1]),
                "size_mb": round(r[2] / (1024 * 1024), 2),
                "rows": int(r[3]),
                "min_expiry": r[4],
                "max_expiry": r[5],
                "min_day": r[6],
                "max_day": r[7],
                "min_strike": int(r[8]),
                "max_strike": int(r[9]),
                "invalid_ohlc": int(r[10]),
                "volume_states": {"missing": int(r[11]), "zero": int(r[12]), "positive": int(r[13])},
                "oi_states": {"missing": int(r[14]), "zero": int(r[15]), "positive": int(r[16])},
            }
            for r in opt_rows
        },
        "futures": {
            "available": len(fut_files) > 0,
            "files": len(fut_files),
            "message": None if fut_files else "Dated historical futures dataset unavailable under data/fno/futures/.",
        },
        "quarantine_by_reason": [
            {"symbol": r[0], "reason": r[1], "count": int(r[2])} for r in q_rows
        ],
        "row_count_semantics": {
            "basis": "RAW_PARQUET_ROWS",
            "exact_duplicate_rows_included": True,
            "note": (
                "Manifest row_count and volume/OI state counts are computed over raw Parquet "
                "rows and therefore include exact duplicate 1-minute records present in part "
                "of the dataset. Query paths (query_chart_candles, load_spot_bars, "
                "load_day_option_bars, get_expiry_settlement_spot) deduplicate before use."
            ),
        },
        "catalog_size_mb": round(cpath.stat().st_size / (1024 * 1024), 2),
    }


def list_option_contracts(
    symbol: str,
    *,
    fno_dir: str | Path | None = None,
    catalog_path: str | Path | None = None,
) -> dict[str, Any]:
    sym = symbol.strip().upper()
    if not _SAFE_SYMBOL_RE.match(sym) or sym not in SUPPORTED_SYMBOLS:
        raise ValueError(f"Unsupported symbol: {symbol}")
    cpath = _ensure_catalog(fno_dir, catalog_path)
    con = open_duckdb(cpath, read_only=True)
    try:
        rows = con.execute(
            "SELECT expiry, min_trading_day, max_trading_day, min_strike, max_strike, row_count "
            "FROM expiry_manifest WHERE symbol = ? ORDER BY expiry DESC",
            [sym],
        ).fetchall()
    finally:
        con.close()
    return {
        "ok": True,
        "symbol": sym,
        "expiries": [
            {
                "expiry": r[0],
                "min_day": r[1],
                "max_day": r[2],
                "min_strike": int(r[3]),
                "max_strike": int(r[4]),
                "rows": int(r[5]),
            }
            for r in rows
        ],
    }


def query_chart_candles(
    *,
    symbol: str,
    instrument_type: str = "spot",
    tf: str = "5m",
    before_ts: int | None = None,
    after_ts: int | None = None,
    anchor_date: str | None = None,
    limit: int = 500,
    expiry: str | None = None,
    strike: int | None = None,
    option_type: str | None = None,
    fno_dir: str | Path | None = None,
    catalog_path: str | Path | None = None,
    naive_convention: SourceTimeConvention | None = None,
) -> dict[str, Any]:
    """Query NSE 09:15-15:29 IST-session OHLCV+OI candles with UTC epoch cursor pagination.

    `before_ts` pages backwards (older bars, the default view); `after_ts` pages
    forwards (newer bars, used by bar replay); `anchor_date` ends the window at that
    trading day so the chart can jump to a historical date. The two cursors are
    mutually exclusive -- a request that sends both is ambiguous, not merged.
    """
    sym = symbol.strip().upper()
    if sym not in SUPPORTED_SYMBOLS:
        raise ValueError(f"Unsupported symbol: {symbol}")
    itype = instrument_type.strip().lower()
    if itype not in ("spot", "option"):
        raise ValueError(f"Unsupported instrument_type: {instrument_type}")
    tf_key = tf.strip().lower()
    if tf_key not in TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported timeframe: {tf}")

    tf_sec = TIMEFRAME_SECONDS[tf_key]
    lim = max(1, min(int(limit), 1000))
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()

    if before_ts is not None and after_ts is not None:
        raise ValueError("before_ts and after_ts are mutually exclusive")
    anchor = str(anchor_date or "").strip() or None
    if anchor is not None and not _SAFE_DATE_RE.match(anchor):
        raise ValueError("date must be YYYY-MM-DD")
    forward = after_ts is not None

    if itype == "spot":
        parquet_path = fdir / "index" / f"{sym}.parquet"
        if not parquet_path.exists():
            raise FileNotFoundError(f"Spot Parquet missing for {sym}")
        where_extra = ""
        params: list[Any] = []
    else:
        if not expiry or not _SAFE_DATE_RE.match(expiry.strip()):
            raise ValueError("Valid expiry YYYY-MM-DD required for option chart")
        if strike is None or int(strike) <= 0:
            raise ValueError("Positive strike required for option chart")
        otype = (option_type or "").strip().upper()
        if otype not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE")
        parquet_path = fdir / "options" / sym / f"{expiry.strip()}.parquet"
        if not parquet_path.exists():
            raise FileNotFoundError(f"Option Parquet missing for {sym} {expiry}")
        where_extra = " AND strike = ? AND option_type = ?"
        params = [int(strike), otype]

    pq_sql = str(parquet_path).replace("'", "''")
    oi_select = "CAST(LAST(open_interest ORDER BY ts_utc) AS BIGINT)" if itype == "option" else "NULL::BIGINT"
    partition_cols = (
        "symbol, expiry, strike, option_type, trading_day, ts_utc"
        if itype == "option"
        else "symbol, trading_day, ts_utc"
    )
    oi_order = "COALESCE(open_interest, -1) DESC, " if itype == "option" else ""

    con = open_duckdb(":memory:", read_only=False)
    try:
        tcontract = inspect_parquet_timestamp_contract(
            con, parquet_path, instrument_type=itype, naive_convention=naive_convention
        )
        ts_utc_expr = tcontract.ts_utc_sql
        s_open = session_open_utc_sql("CAST(trading_day AS VARCHAR)")
        s_close = session_close_utc_sql("CAST(trading_day AS VARCHAR)")
        ist_day = ist_trading_day_sql("ts_utc")

        base_cte = f"""
            WITH normalized AS (
                SELECT
                    *,
                    {ts_utc_expr} AS ts_utc,
                    {s_open} AS s_open_utc,
                    {s_close} AS s_close_utc
                FROM read_parquet('{pq_sql}')
                WHERE ({_VALID_OHLC_EXPR})
                  AND TRY_CAST(trading_day AS DATE) IS NOT NULL{where_extra}
            ),
            classified AS (
                SELECT
                    *,
                    ({ist_day} = CAST(trading_day AS VARCHAR)) AS day_matches,
                    (ts_utc >= s_open_utc AND ts_utc < s_close_utc) AS in_reg_session,
                    (ts_utc < s_open_utc) AS is_pre_session,
                    (ts_utc >= s_close_utc) AS is_post_session
                FROM normalized
            )
        """

        session_row = con.execute(
            f"""
            {base_cte}
            SELECT
                COUNT(*) FILTER (WHERE day_matches AND in_reg_session)::BIGINT,
                COUNT(*) FILTER (WHERE day_matches AND is_pre_session)::BIGINT,
                COUNT(*) FILTER (WHERE day_matches AND is_post_session)::BIGINT,
                COUNT(*) FILTER (WHERE NOT day_matches)::BIGINT
            FROM classified
            """,
            params,
        ).fetchone()
        in_session_rows = int(session_row[0]) if session_row else 0
        pre_session_rows = int(session_row[1]) if session_row else 0
        post_session_rows = int(session_row[2]) if session_row else 0
        date_mismatch_rows = int(session_row[3]) if session_row else 0

        dup_row = con.execute(
            f"""
            {base_cte}
            SELECT
                COALESCE(SUM(cnt - 1), 0)::BIGINT,
                COALESCE(SUM(CASE WHEN cnt > 1 AND has_conflict THEN 1 ELSE 0 END), 0)::BIGINT
            FROM (
                SELECT COUNT(*) AS cnt,
                       (MIN(open) != MAX(open) OR MIN(high) != MAX(high)
                        OR MIN(low) != MAX(low) OR MIN(close) != MAX(close)) AS has_conflict
                FROM classified
                WHERE day_matches AND in_reg_session
                GROUP BY {partition_cols}
            )
            """,
            params,
        ).fetchone()
        dup_removed = int(dup_row[0]) if dup_row else 0
        conflict_dups = int(dup_row[1]) if dup_row else 0

        day_open_epoch = "CAST(EPOCH(s_open_utc) AS BIGINT)"
        ts_epoch = "CAST(EPOCH(ts_utc) AS BIGINT)"

        if tf_key == "1d":
            group_clause = "GROUP BY CAST(trading_day AS DATE), s_open_utc"
            bucket_select = f"{day_open_epoch} AS bucket_ts"
        elif tf_key == "1w":
            # Anchor weekly bar to the first actual trading_day's 09:15 IST in that ISO week (exchange-calendar safe).
            group_clause = "GROUP BY DATE_TRUNC('week', CAST(trading_day AS DATE))"
            bucket_select = f"MIN({day_open_epoch}) AS bucket_ts"
        else:
            group_clause = "GROUP BY 1"
            bucket_select = f"({day_open_epoch} + FLOOR(GREATEST(0, {ts_epoch} - {day_open_epoch}) / {tf_sec})::BIGINT * {tf_sec}) AS bucket_ts"

        if forward:
            cursor_clause = "WHERE bucket_ts > ?"
            order_clause = "ORDER BY bucket_ts ASC"
        elif before_ts is not None:
            cursor_clause = "WHERE bucket_ts < ?"
            order_clause = "ORDER BY bucket_ts DESC"
        else:
            cursor_clause = ""
            order_clause = "ORDER BY bucket_ts DESC"
        anchor_clause = "\n                  AND CAST(trading_day AS DATE) <= ?" if anchor else ""

        all_params = list(params)
        if anchor:
            all_params.append(anchor)
        if before_ts is not None:
            all_params.append(int(before_ts))
        elif after_ts is not None:
            all_params.append(int(after_ts))
        all_params.append(lim + 1)

        sql = f"""
            {base_cte},
            dedup AS (
                SELECT *
                FROM classified
                WHERE day_matches AND in_reg_session{anchor_clause}
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY {partition_cols}
                    ORDER BY COALESCE(volume, -1) DESC,
                             {oi_order}close DESC, high DESC, low ASC, open DESC
                ) = 1
            ),
            agg AS (
                SELECT
                    {bucket_select},
                    FIRST(open ORDER BY ts_utc) AS open_px,
                    MAX(high) AS high_px,
                    MIN(low) AS low_px,
                    LAST(close ORDER BY ts_utc) AS close_px,
                    SUM(COALESCE(volume, 0))::BIGINT AS vol_sum,
                    {oi_select} AS oi_last
                FROM dedup
                {group_clause}
            )
            SELECT bucket_ts, open_px, high_px, low_px, close_px, vol_sum, oi_last
            FROM agg
            {cursor_clause}
            {order_clause}
            LIMIT ?
        """
        rows = con.execute(sql, all_params).fetchall()
    finally:
        con.close()

    if date_mismatch_rows > 0:
        logger.warning(
            "Timestamp/trading_day mismatch rows excluded | symbol=%s type=%s file=%s count=%d",
            sym, itype, parquet_path, date_mismatch_rows,
        )
    if conflict_dups > 0:
        logger.warning(
            "Conflicting OHLC duplicate 1m bars detected | symbol=%s type=%s expiry=%s strike=%s cp=%s conflicts=%d removed=%d",
            sym, itype, expiry, strike, option_type, conflict_dups, dup_removed,
        )

    has_more = len(rows) > lim
    sliced = rows[:lim]
    if not forward:
        sliced.reverse()  # ascending chronological order

    candles = [
        {
            "time": int(r[0]),
            "open": round(float(r[1]), 2),
            "high": round(float(r[2]), 2),
            "low": round(float(r[3]), 2),
            "close": round(float(r[4]), 2),
            "volume": int(r[5]),
            "open_interest": int(r[6]) if r[6] is not None else None,
        }
        for r in sliced
    ]
    next_cursor = (
        candles[-1]["time"] if forward else candles[0]["time"]
    ) if (has_more and candles) else None
    next_cursor_after = candles[-1]["time"] if candles else None

    return {
        "ok": True,
        "symbol": sym,
        "instrument_type": itype,
        "expiry": expiry.strip() if itype == "option" and expiry else None,
        "strike": int(strike) if itype == "option" and strike is not None else None,
        "option_type": (option_type or "").strip().upper() if itype == "option" else None,
        "tf": tf_key,
        "candles": candles,
        "count": len(candles),
        "has_more": has_more,
        "next_cursor": next_cursor,
        "direction": "forward" if forward else "backward",
        "next_cursor_after": next_cursor_after,
        # A date-anchored window is not the newest data, so newer bars may exist;
        # the client keeps paging forward until a chunk comes back empty.
        "has_more_after": has_more if forward else bool(anchor),
        "anchor_date": anchor,
        "session_anchor": "09:15:00+05:30",
        "time_contract": {
            "source_convention": tcontract.convention.value,
            "column_type": tcontract.column_type,
            "is_tz_aware": tcontract.is_tz_aware,
            "internal_tz": "UTC",
            "display_tz": "Asia/Kolkata",
            "regular_session": "09:15-15:29 IST",
        },
        "session_audit": {
            "in_session_rows": in_session_rows,
            "pre_session_rows": pre_session_rows,
            "post_session_rows": post_session_rows,
            "date_mismatch_rows": date_mismatch_rows,
        },
        "dedup_audit": {
            "policy": "KEEP_HIGHEST_VOLUME_THEN_OI_THEN_CLOSE",
            "duplicate_rows_removed": dup_removed,
            "conflicting_ohlc_duplicates": conflict_dups,
        },
        "provenance": dict(DATASET_PROVENANCE),
    }


def get_expiry_settlement_spot(
    symbol: str,
    expiry_date: str,
    *,
    fno_dir: str | Path | None = None,
    naive_convention: SourceTimeConvention | None = None,
) -> dict[str, Any]:
    """Resolve the expiry-day underlying value under the documented session rule.

    Rule (`SETTLEMENT_RULE` = ``LAST_REGULAR_SESSION_BAR_CLOSE``): the last bar on
    `expiry_date` whose IST timestamp is inside the regular session
    ``[09:15:00, 15:30:00)``, after removing duplicate ``(trading_day, ts)`` rows and
    rejecting rows whose IST date differs from ``trading_day`` or whose OHLC is invalid.

    Fallback: when the ``15:29`` bar is absent (truncated / partially recorded session)
    the last available regular-session bar is used and ``settlement_fallback_used`` is
    true with ``settlement_bar_hm`` reporting the bar actually used. When no
    regular-session bar exists at all, settlement fails closed.

    Post-close ticks (``15:30``-``15:59``) are deliberately excluded: they are flat,
    zero-volume after-hours rows present on nearly every trading day.

    The returned value is an explicit proxy (``settlement_is_proxy=True``) because the
    dataset stores no official exchange settlement price. When no eligible bar exists the
    result carries ``available=False`` and a typed ``reason``
    (``SPOT_FILE_MISSING``, ``DATE_NOT_IN_DATASET``, ``TRADING_DAY_MISMATCH``,
    ``NO_VALID_OHLC_ROWS``, ``NO_REGULAR_SESSION_BAR``); no price is invented.
    """
    sym = symbol.strip().upper()
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()
    sp = fdir / "index" / f"{sym}.parquet"
    base: dict[str, Any] = {
        "symbol": sym,
        "expiry": expiry_date,
        "source": f"index/{sym}.parquet",
        "settlement_rule": SETTLEMENT_RULE,
        "settlement_is_proxy": SETTLEMENT_IS_PROXY,
        "settlement_note": SETTLEMENT_PROXY_NOTE,
        "settlement_fallback_note": SETTLEMENT_FALLBACK_NOTE,
    }
    if not sp.exists():
        return {**base, "available": False, "reason": "SPOT_FILE_MISSING"}
    sp_sql = str(sp).replace("'", "''")
    con = open_duckdb(":memory:", read_only=False)
    try:
        tcontract = inspect_parquet_timestamp_contract(
            con, sp, instrument_type="spot", naive_convention=naive_convention
        )
        ts_utc = tcontract.ts_utc_sql
        ist_day = ist_trading_day_sql(ts_utc)
        s_open = session_open_utc_sql("CAST(trading_day AS VARCHAR)")
        s_close = session_close_utc_sql("CAST(trading_day AS VARCHAR)")
        row = con.execute(
            f"""
            WITH scoped AS (
                SELECT close, {ts_utc} AS ts_utc, CAST(trading_day AS VARCHAR) AS trading_day
                FROM read_parquet('{sp_sql}')
                WHERE CAST(trading_day AS VARCHAR) = ?
                  AND ({ist_day} = CAST(trading_day AS VARCHAR))
                  AND ({_VALID_OHLC_EXPR})
            ),
            sessioned AS (
                SELECT *, {s_open} AS s_open_utc, {s_close} AS s_close_utc FROM scoped
            ),
            dedup AS (
                SELECT * FROM sessioned
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY trading_day, ts_utc
                    ORDER BY close DESC
                ) = 1
            )
            SELECT
                (SELECT COUNT(*) FROM read_parquet('{sp_sql}')
                   WHERE CAST(trading_day AS VARCHAR) = ?)::BIGINT,
                (SELECT COUNT(*) FROM read_parquet('{sp_sql}')
                   WHERE CAST(trading_day AS VARCHAR) = ?
                     AND ({ist_day} != CAST(trading_day AS VARCHAR)))::BIGINT,
                (SELECT COUNT(*) FROM scoped)::BIGINT,
                (SELECT COUNT(*) FROM dedup WHERE ts_utc >= s_open_utc AND ts_utc < s_close_utc)::BIGINT,
                (SELECT COUNT(*) FROM dedup WHERE ts_utc < s_open_utc)::BIGINT,
                (SELECT COUNT(*) FROM dedup WHERE ts_utc >= s_close_utc)::BIGINT,
                (SELECT COUNT(*) FROM sessioned) - (SELECT COUNT(*) FROM dedup),
                (SELECT close FROM dedup
                   WHERE ts_utc >= s_open_utc AND ts_utc < s_close_utc
                   ORDER BY ts_utc DESC LIMIT 1),
                (SELECT STRFTIME(ts_utc AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%d %H:%M:%S+05:30')
                   FROM dedup
                   WHERE ts_utc >= s_open_utc AND ts_utc < s_close_utc
                   ORDER BY ts_utc DESC LIMIT 1),
                (SELECT CAST(EPOCH(ts_utc) AS BIGINT) FROM dedup
                   WHERE ts_utc >= s_open_utc AND ts_utc < s_close_utc
                   ORDER BY ts_utc DESC LIMIT 1)
            """,
            [expiry_date, expiry_date, expiry_date],
        ).fetchone()
    finally:
        con.close()

    date_rows = int(row[0]) if row else 0
    mismatch_rows = int(row[1]) if row else 0
    valid_rows = int(row[2]) if row else 0
    in_session_rows = int(row[3]) if row else 0
    pre_session_rows = int(row[4]) if row else 0
    post_session_rows = int(row[5]) if row else 0
    dup_removed = int(row[6]) if row else 0
    close_px = row[7] if row else None
    bar_ts = row[8] if row else None
    bar_epoch = row[9] if row else None

    diagnostics = {
        "date_rows": date_rows,
        "trading_day_mismatch_rows": mismatch_rows,
        "valid_rows": valid_rows,
        "in_session_rows": in_session_rows,
        "pre_session_rows": pre_session_rows,
        "post_session_rows": post_session_rows,
        "duplicate_rows_removed": dup_removed,
    }
    bar_hm = str(bar_ts)[11:16] if bar_ts else None
    diagnostics["settlement_bar_hm"] = bar_hm
    diagnostics["settlement_is_session_close_bar"] = bar_hm == SETTLEMENT_SESSION_CLOSE_HM
    diagnostics["settlement_fallback_used"] = bool(bar_hm and bar_hm != SETTLEMENT_SESSION_CLOSE_HM)
    if date_rows == 0:
        return {**base, **diagnostics, "available": False, "reason": "DATE_NOT_IN_DATASET"}
    if mismatch_rows == date_rows:
        return {**base, **diagnostics, "available": False, "reason": "TRADING_DAY_MISMATCH"}
    if valid_rows == 0:
        return {**base, **diagnostics, "available": False, "reason": "NO_VALID_OHLC_ROWS"}
    if close_px is None or in_session_rows == 0:
        return {**base, **diagnostics, "available": False, "reason": "NO_REGULAR_SESSION_BAR"}
    return {
        **base,
        **diagnostics,
        "available": True,
        "settlement_price": float(close_px),
        "settlement_ts": str(bar_ts),
        "settlement_bar_epoch": int(bar_epoch) if bar_epoch is not None else None,
        "trading_day": expiry_date,
    }


def load_spot_bars(
    symbol: str,
    start_date: str,
    end_date: str,
    *,
    fno_dir: str | Path | None = None,
    naive_convention: SourceTimeConvention | None = None,
) -> list[dict[str, Any]]:
    """Stream valid regular-session (09:15-15:29 IST) 1m index spot bars."""
    sym = symbol.strip().upper()
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()
    sp = fdir / "index" / f"{sym}.parquet"
    if not sp.exists():
        return []
    sp_sql = str(sp).replace("'", "''")
    con = open_duckdb(":memory:", read_only=False)
    try:
        tcontract = inspect_parquet_timestamp_contract(
            con, sp, instrument_type="spot", naive_convention=naive_convention
        )
        ts_utc = tcontract.ts_utc_sql
        s_open = session_open_utc_sql("CAST(trading_day AS VARCHAR)")
        s_close = session_close_utc_sql("CAST(trading_day AS VARCHAR)")
        ist_day = ist_trading_day_sql(ts_utc)
        rows = con.execute(
            f"""
            SELECT CAST(EPOCH({ts_utc}) AS BIGINT) AS ts_sec,
                   CAST(trading_day AS VARCHAR) AS day,
                   STRFTIME({ts_utc} AT TIME ZONE 'Asia/Kolkata', '%H:%M') AS hm,
                   open, high, low, close
            FROM read_parquet('{sp_sql}')
            WHERE CAST(trading_day AS VARCHAR) BETWEEN ? AND ?
              AND ({ist_day} = CAST(trading_day AS VARCHAR))
              AND {ts_utc} >= {s_open} AND {ts_utc} < {s_close}
              AND ({_VALID_OHLC_EXPR})
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY symbol, trading_day, {ts_utc}
                ORDER BY close DESC, high DESC, low ASC, open DESC
            ) = 1
            ORDER BY ts_sec ASC
            """,
            [start_date, end_date],
        ).fetchall()
    finally:
        con.close()
    return [
        {"ts": int(r[0]), "day": r[1], "hm": r[2], "open": float(r[3]), "high": float(r[4]), "low": float(r[5]), "close": float(r[6])}
        for r in rows
    ]


def load_day_option_bars(
    symbol: str,
    expiry_date: str,
    trading_day: str,
    strikes: list[int] | None = None,
    *,
    fno_dir: str | Path | None = None,
    naive_convention: SourceTimeConvention | None = None,
) -> list[dict[str, Any]]:
    """Stream valid regular-session (09:15-15:29 IST) 1m option bars for one day chunk."""
    sym = symbol.strip().upper()
    fdir = Path(fno_dir) if fno_dir else default_fno_dir()
    op = fdir / "options" / sym / f"{expiry_date}.parquet"
    if not op.exists():
        return []
    op_sql = str(op).replace("'", "''")
    strike_clause = ""
    params: list[Any] = [trading_day]
    if strikes:
        uniq = sorted({int(s) for s in strikes})
        placeholders = ",".join("?" for _ in uniq)
        strike_clause = f" AND strike IN ({placeholders})"
        params.extend(uniq)
    con = open_duckdb(":memory:", read_only=False)
    try:
        tcontract = inspect_parquet_timestamp_contract(
            con, op, instrument_type="option", naive_convention=naive_convention
        )
        ts_utc = tcontract.ts_utc_sql
        s_open = session_open_utc_sql("CAST(trading_day AS VARCHAR)")
        s_close = session_close_utc_sql("CAST(trading_day AS VARCHAR)")
        ist_day = ist_trading_day_sql(ts_utc)
        rows = con.execute(
            f"""
            SELECT CAST(EPOCH({ts_utc}) AS BIGINT) AS ts_sec,
                   STRFTIME({ts_utc} AT TIME ZONE 'Asia/Kolkata', '%H:%M') AS hm,
                   CAST(strike AS INTEGER) AS strike,
                   CAST(option_type AS VARCHAR) AS option_type,
                   open, high, low, close,
                   volume, open_interest
            FROM read_parquet('{op_sql}')
            WHERE CAST(trading_day AS VARCHAR) = ?
              AND ({ist_day} = CAST(trading_day AS VARCHAR))
              AND {ts_utc} >= {s_open} AND {ts_utc} < {s_close}
              AND ({_VALID_OHLC_EXPR}){strike_clause}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY symbol, expiry, strike, option_type, trading_day, {ts_utc}
                ORDER BY COALESCE(volume, -1) DESC, COALESCE(open_interest, -1) DESC, close DESC
            ) = 1
            ORDER BY ts_sec ASC
            """,
            params,
        ).fetchall()
    finally:
        con.close()
    return [
        {
            "ts": int(r[0]),
            "hm": r[1],
            "strike": int(r[2]),
            "option_type": r[3],
            "open": float(r[4]),
            "high": float(r[5]),
            "low": float(r[6]),
            "close": float(r[7]),
            "volume": int(r[8]) if r[8] is not None else None,
            "open_interest": int(r[9]) if r[9] is not None else None,
        }
        for r in rows
    ]
