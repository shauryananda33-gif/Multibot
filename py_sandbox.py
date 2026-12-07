
"""Isolated Python Strategy Sandbox & Backtest Runner (OpenAlgo-inspired process isolation)."""
from __future__ import annotations

import ast
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from config import DATA_DIR
from fsm_states import DayPosState, ExitReason, transition_day_pos
from nse_costs import get_lot_size, nse_futures_cost

SCRIPTS_DIR = str(DATA_DIR / "py_strategies")
FNO_DIR = str(DATA_DIR / "fno" / "index")
CANDLES_DIR = str(DATA_DIR / "candles")

_ALLOWED_IMPORTS = frozenset({
    "math", "statistics", "datetime", "json", "re",
    "collections", "itertools", "functools", "numpy", "pandas",
})
_BLOCKED_CALLS = frozenset({"__import__", "eval", "exec", "compile", "open", "input", "breakpoint", "globals", "locals"})

TEMPLATES: list[dict[str, str]] = [
    {
        "id": "ema_crossover",
        "name": "EMA 9 / 21 Crossover",
        "description": "Trend-following crossover with 0.40% SL and 0.80% TP.",
        "code": '''import pandas as pd

def on_init(ctx):
    ctx.sl_pct = 0.40
    ctx.tp_pct = 0.80
    ctx.log("EMA 9/21 Crossover initialized")

def on_bar(ctx, bar, history):
    if len(history) < 25:
        return
    ema9 = history["close"].ewm(span=9, adjust=False).mean()
    ema21 = history["close"].ewm(span=21, adjust=False).mean()
    if ema9.iloc[-2] <= ema21.iloc[-2] and ema9.iloc[-1] > ema21.iloc[-1]:
        ctx.buy(reason="EMA9_CROSS_UP")
    elif ema9.iloc[-2] >= ema21.iloc[-2] and ema9.iloc[-1] < ema21.iloc[-1]:
        ctx.sell(reason="EMA9_CROSS_DN")
''',
    },
    {
        "id": "orb_15m",
        "name": "15m ORB + EMA20",
        "description": "Intraday 09:15-09:30 Opening Range Breakout aligned with EMA20.",
        "code": '''def on_init(ctx):
    ctx.sl_pct = 0.35
    ctx.tp_pct = 0.70

def on_bar(ctx, bar, history):
    if len(history) < 25:
        return
    ts = bar["ts"]
    hm = ts.strftime("%H:%M")
    if hm < "09:30" or hm > "15:05":
        return
    day_df = history[history["day"] == bar["day"]]
    orb = day_df[day_df["hm"] < "09:30"]
    if orb.empty:
        return
    hi, lo = float(orb["high"].max()), float(orb["low"].min())
    ema20 = float(history["close"].ewm(span=20, adjust=False).mean().iloc[-1])
    if bar["close"] > hi and bar["close"] > ema20:
        ctx.buy(reason=f"ORB_UP>{hi:.0f}")
    elif bar["close"] < lo and bar["close"] < ema20:
        ctx.sell(reason=f"ORB_DN<{lo:.0f}")
''',
    },
    {
        "id": "rsi_reversion",
        "name": "RSI(14) Mean Reversion",
        "description": "Buy oversold RSI < 28, Sell overbought RSI > 72 with tight 0.30% SL.",
        "code": '''def on_init(ctx):
    ctx.sl_pct = 0.30
    ctx.tp_pct = 0.55

def on_bar(ctx, bar, history):
    if len(history) < 20:
        return
    delta = history["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain.iloc[-1] / (loss.iloc[-1] or 1e-9)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    if rsi < 28:
        ctx.buy(reason=f"RSI_LOW={rsi:.1f}")
    elif rsi > 72:
        ctx.sell(reason=f"RSI_HIGH={rsi:.1f}")
''',
    },
]


def _validate_ast(code: str) -> None:
    tree = ast.parse(code, mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in _ALLOWED_IMPORTS:
                    raise ValueError(f"Blocked import in sandbox: '{alias.name}'")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in _ALLOWED_IMPORTS:
                raise ValueError(f"Blocked import in sandbox: '{node.module}'")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _BLOCKED_CALLS:
                raise ValueError(f"Blocked builtin in sandbox: '{node.func.id}()'")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise ValueError(f"Blocked dunder access in sandbox: '{node.attr}'")


def _safe_name(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "_", str(name or "").strip()).strip("_")
    if not clean:
        raise ValueError("Invalid script name")
    return clean[:48]


def list_scripts() -> list[dict[str, Any]]:
    os.makedirs(SCRIPTS_DIR, exist_ok=True)
    out = []
    for fn in sorted(os.listdir(SCRIPTS_DIR)):
        if fn.endswith(".py"):
            p = os.path.join(SCRIPTS_DIR, fn)
            out.append({"name": fn[:-3], "size": os.path.getsize(p), "mtime": int(os.path.getmtime(p))})
    return out


def load_script(name: str) -> str:
    sn = _safe_name(name)
    p = os.path.join(SCRIPTS_DIR, f"{sn}.py")
    if not os.path.exists(p):
        raise FileNotFoundError(f"Script '{sn}' not found")
    return open(p, "r", encoding="utf-8").read()


def save_script(name: str, code: str) -> dict[str, Any]:
    sn = _safe_name(name)
    _validate_ast(code)
    os.makedirs(SCRIPTS_DIR, exist_ok=True)
    p = os.path.join(SCRIPTS_DIR, f"{sn}.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(code)
    return {"ok": True, "name": sn}


def delete_script(name: str) -> dict[str, Any]:
    sn = _safe_name(name)
    p = os.path.join(SCRIPTS_DIR, f"{sn}.py")
    if os.path.exists(p):
        os.remove(p)
    return {"ok": True, "name": sn}


def get_pylab_init() -> dict[str, Any]:
    symbols = []
    for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
        if os.path.exists(f"{FNO_DIR}/{idx}.parquet"):
            symbols.append({"id": idx, "label": f"{idx} (Local 1m Parquet · Lot {get_lot_size(idx)})"})
    if os.path.exists(CANDLES_DIR):
        for fn in sorted(os.listdir(CANDLES_DIR)):
            if fn.endswith("__1h.csv") or fn.endswith("__15m.csv"):
                sym = fn.split("__")[0]
                if not any(x["id"] == sym for x in symbols):
                    symbols.append({"id": sym, "label": f"{sym} (Local CSV)"})
    return {
        "ok": True,
        "templates": TEMPLATES,
        "scripts": list_scripts(),
        "symbols": symbols,
    }


def _load_candles(symbol: str, tf: str, start: str, end: str) -> pd.DataFrame:
    sym = symbol.upper()
    pq = f"{FNO_DIR}/{sym}.parquet"
    if os.path.exists(pq):
        df = pd.read_parquet(pq)
        df["ts"] = pd.to_datetime(df["timestamp"])
        df = df.sort_values("ts")
        df["hm"] = df["ts"].dt.strftime("%H:%M")
        df["day"] = df["trading_day"].astype(str)
        df = df[(df["hm"] >= "09:15") & (df["hm"] <= "15:29")]
        if start:
            df = df[df["day"] >= start]
        if end:
            df = df[df["day"] <= end]
        rule = {"1m": None, "5m": "5min", "15m": "15min", "1h": "1h"}.get(tf)
        if rule and not df.empty:
            df = df.set_index("ts")[["open", "high", "low", "close", "volume"]].resample(rule).agg(
                {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
            ).dropna().reset_index()
            df["hm"] = df["ts"].dt.strftime("%H:%M")
            df["day"] = df["ts"].dt.strftime("%Y-%m-%d")
        return df.reset_index(drop=True)

    for suffix in ("5m", "15m", "1h", "1d"):
        csv_p = f"{CANDLES_DIR}/{sym}__{suffix}.csv"
        if os.path.exists(csv_p):
            df = pd.read_csv(csv_p)
            tcol = "timestamp" if "timestamp" in df.columns else df.columns[0]
            df["ts"] = pd.to_datetime(df[tcol], utc=True).dt.tz_convert("Asia/Kolkata")
            df.columns = [c.lower() for c in df.columns]
            df["day"] = df["ts"].dt.strftime("%Y-%m-%d")
            df["hm"] = df["ts"].dt.strftime("%H:%M")
            if start:
                df = df[df["day"] >= start]
            if end:
                df = df[df["day"] <= end]
            return df.sort_values("ts").reset_index(drop=True)
    raise FileNotFoundError(f"No candle data found for {symbol}")


class _SandboxCtx:
    def __init__(self, lot_size: int):
        self.lot_size = lot_size
        self.sl_pct = 0.40
        self.tp_pct = 0.80
        self.logs: list[str] = []
        self._pending_action: tuple[str, str] | None = None

    def log(self, msg: Any) -> None:
        if len(self.logs) < 200:
            self.logs.append(str(msg)[:240])

    def buy(self, reason: str = "BUY") -> None:
        self._pending_action = ("BUY", str(reason)[:64])

    def sell(self, reason: str = "SELL") -> None:
        self._pending_action = ("SELL", str(reason)[:64])


def _execute_worker(job_path: str, out_path: str) -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024 * 1024, 1536 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024, 10 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    except Exception:
        pass

    t0 = time.monotonic()
    with open(job_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    code = str(cfg.get("code") or "")
    _validate_ast(code)

    symbol = str(cfg.get("symbol") or "NIFTY").upper()
    tf = str(cfg.get("tf") or "5m")
    start = str(cfg.get("start") or "2026-05-01")
    end = str(cfg.get("end") or "2026-07-02")
    capital = float(cfg.get("capital") or 200000.0)
    slip_pct = float(cfg.get("slippage_pct") if cfg.get("slippage_pct") is not None else 0.02)
    include_costs = bool(cfg.get("include_costs", True))

    df = _load_candles(symbol, tf, start, end)
    if df.empty:
        raise ValueError(f"No bars for {symbol} ({start} -> {end})")
    # Cap simulation bars at 10,000 for 15s sandbox responsiveness
    if len(df) > 10000:
        df = df.tail(10000).reset_index(drop=True)

    ns: dict[str, Any] = {"pd": pd, "np": np, "math": math}
    stdout_buf = io.StringIO()
    with redirect_stdout(stdout_buf):
        exec(compile(code, "<sandbox_strategy>", "exec"), ns)

    on_init = ns.get("on_init")
    on_bar = ns.get("on_bar")
    if not callable(on_bar):
        raise ValueError("Strategy must define `def on_bar(ctx, bar, history):`")

    lot_sz = get_lot_size(symbol)
    ctx = _SandboxCtx(lot_sz)
    if callable(on_init):
        with redirect_stdout(stdout_buf):
            on_init(ctx)

    pos = DayPosState.FLAT
    entry_px = sl_lvl = tp_lvl = 0.0
    entry_ts = ""
    entry_reason = ""
    trades: list[dict[str, Any]] = []
    slip = slip_pct / 100.0
    is_nse = symbol in ("NIFTY", "BANKNIFTY", "SENSEX")

    with redirect_stdout(stdout_buf):
        for i in range(len(df)):
            row = df.iloc[i]
            hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
            ts_iso = row["ts"].isoformat()

            # Check SL/TP exits first
            if pos in (DayPosState.LONG, DayPosState.SHORT):
                is_long = pos is DayPosState.LONG
                hit_reason = None
                ex_raw = cl
                if is_long:
                    if lo <= sl_lvl:
                        ex_raw, hit_reason = sl_lvl, ExitReason.SL_HIT.value
                    elif hi >= tp_lvl:
                        ex_raw, hit_reason = tp_lvl, ExitReason.TP_HIT.value
                else:
                    if hi >= sl_lvl:
                        ex_raw, hit_reason = sl_lvl, ExitReason.SL_HIT.value
                    elif lo <= tp_lvl:
                        ex_raw, hit_reason = tp_lvl, ExitReason.TP_HIT.value

                if hit_reason:
                    ex_px = ex_raw * (1 - slip if is_long else 1 + slip)
                    gross = ((ex_px - entry_px) if is_long else (entry_px - ex_px)) * lot_sz
                    bv = (entry_px if is_long else ex_px) * lot_sz
                    sv = (ex_px if is_long else entry_px) * lot_sz
                    cost = nse_futures_cost(bv, sv) if (include_costs and is_nse) else 0.0
                    trades.append({
                        "timestamp": entry_ts, "exit_timestamp": ts_iso,
                        "direction": "BUY" if is_long else "SELL",
                        "entry": round(entry_px, 2), "exit": round(ex_px, 2),
                        "gross_pnl": round(gross, 2), "costs": round(cost, 2),
                        "pnl": round(gross - cost, 2),
                        "reason": f"{entry_reason} → {hit_reason}", "exit_reason": hit_reason,
                    })
                    pos = transition_day_pos(pos, DayPosState.EXITED_DAY)
                    pos = DayPosState.FLAT  # allow next trade on subsequent bar

            if pos is DayPosState.FLAT:
                ctx._pending_action = None
                bar = {"ts": row["ts"], "day": row["day"], "hm": row["hm"], "open": float(row["open"]), "high": hi, "low": lo, "close": cl}
                on_bar(ctx, bar, df.iloc[max(0, i - 120):i + 1])
                if ctx._pending_action:
                    act, rsn = ctx._pending_action
                    if act == "BUY":
                        pos = transition_day_pos(pos, DayPosState.LONG)
                        entry_px = cl * (1 + slip)
                        sl_lvl = entry_px * (1 - ctx.sl_pct / 100.0)
                        tp_lvl = entry_px * (1 + ctx.tp_pct / 100.0)
                    else:
                        pos = transition_day_pos(pos, DayPosState.SHORT)
                        entry_px = cl * (1 - slip)
                        sl_lvl = entry_px * (1 + ctx.sl_pct / 100.0)
                        tp_lvl = entry_px * (1 - ctx.tp_pct / 100.0)
                    entry_ts, entry_reason = ts_iso, rsn

    # Metrics
    tdf = pd.DataFrame(trades)
    if tdf.empty:
        metrics = {"trades": 0, "win_rate_pct": 0.0, "net_pnl_inr": 0.0, "return_pct": 0.0, "max_dd_pct": 0.0, "profit_factor": 0.0, "total_costs_inr": 0.0}
        eq_curve = []
    else:
        eq = capital + tdf["pnl"].cumsum()
        dd = float(((eq - eq.cummax()) / eq.cummax() * 100.0).min())
        wins = tdf[tdf["pnl"] > 0]["pnl"]
        losses = tdf[tdf["pnl"] <= 0]["pnl"]
        gw, gl = float(wins.sum()), abs(float(losses.sum()))
        metrics = {
            "trades": int(len(tdf)),
            "win_rate_pct": round(float(len(wins)) / len(tdf) * 100.0, 1),
            "net_pnl_inr": round(float(tdf["pnl"].sum()), 2),
            "return_pct": round((float(eq.iloc[-1]) - capital) / capital * 100.0, 2),
            "max_dd_pct": round(dd, 2),
            "profit_factor": round(gw / gl, 2) if gl > 0 else (999.99 if gw > 0 else 0.0),
            "total_costs_inr": round(float(tdf["costs"].sum()), 2),
        }
        eq_curve = [{"time": int(pd.Timestamp(tdf.iloc[k]["exit_timestamp"]).timestamp()), "equity": round(float(eq.iloc[k]), 2)} for k in range(len(tdf))]

    candles = [
        {"time": int(r["ts"].timestamp()), "open": round(float(r["open"]), 2), "high": round(float(r["high"]), 2), "low": round(float(r["low"]), 2), "close": round(float(r["close"]), 2)}
        for _, r in df.iterrows()
    ]
    out = {
        "ok": True,
        "symbol": symbol,
        "tf": tf,
        "runtime_ms": int((time.monotonic() - t0) * 1000),
        "metrics": metrics,
        "candles": candles,
        "equity_curve": eq_curve,
        "trades": trades[-2000:],
        "logs": ctx.logs,
        "stdout": stdout_buf.getvalue()[:4000],
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(out, f)


def run_isolated_python(payload: dict[str, Any]) -> dict[str, Any]:
    """Spawn an isolated subprocess to execute & backtest user Python strategy."""
    if os.getenv("ENABLE_PY_SANDBOX", "false").strip().lower() != "true":
        raise PermissionError("Python sandbox is disabled (ENABLE_PY_SANDBOX!=true)")
    code = str(payload.get("code") or "")
    _validate_ast(code)

    with tempfile.TemporaryDirectory(prefix="py_sandbox_") as tmpdir:
        job_p = os.path.join(tmpdir, "job.json")
        out_p = os.path.join(tmpdir, "out.json")
        with open(job_p, "w", encoding="utf-8") as f:
            json.dump(payload, f)

        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(Path(__file__).resolve().parent),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        try:
            proc = subprocess.run(
                [sys.executable, __file__, "--worker", job_p, out_p],
                cwd=tmpdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Sandbox timeout (15s limit exceeded)"}

        if os.path.exists(out_p):
            with open(out_p, "r", encoding="utf-8") as f:
                return json.load(f)
        err = (proc.stderr or proc.stdout or f"Worker exited with code {proc.returncode}").strip()
        return {"ok": False, "error": err[-1500:]}


if __name__ == "__main__" and len(sys.argv) >= 4 and sys.argv[1] == "--worker":
    try:
        _execute_worker(sys.argv[2], sys.argv[3])
    except Exception:
        with open(sys.argv[3], "w", encoding="utf-8") as ef:
            json.dump({"ok": False, "error": traceback.format_exc()[-1800:]}, ef)
        sys.exit(1)
