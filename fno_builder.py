"""NSE/BSE Indices Strategy Builder & Tester facade backed by nse_data + nse_engine."""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from config import DATA_DIR
from nse_costs import get_lot_size
from nse_data.catalog import DATASET_PROVENANCE, get_data_audit_summary
from nse_engine.contract_specs import STRIKE_STEP
from nse_engine.futures import run_futures_backtest
from nse_engine.options import run_options_backtest

FNO_DATA_DIR = str(DATA_DIR / "fno")
SAVED_STRATEGIES_PATH = str(DATA_DIR / "builder_strategies.json")

PREBUILT_STRATEGIES: list[dict[str, Any]] = [
    {
        "id": "short_straddle_920",
        "name": "9:20 Short Straddle",
        "kind": "options",
        "description": "Sell ATM CE + ATM PE at 09:20 IST with 25% leg SL, EOD exit 15:15.",
        "entry_time": "09:20",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 25.0, "tp_pct": 0.0},
            {"side": "SELL", "option_type": "PE", "offset": 0, "lots": 1, "sl_pct": 25.0, "tp_pct": 0.0},
        ],
    },
    {
        "id": "short_strangle",
        "name": "Short Strangle (±200)",
        "kind": "options",
        "description": "Sell OTM +200 CE & -200 PE at 09:20 IST with 30% leg SL.",
        "entry_time": "09:20",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "SELL", "option_type": "CE", "offset": 200, "lots": 1, "sl_pct": 30.0, "tp_pct": 0.0},
            {"side": "SELL", "option_type": "PE", "offset": -200, "lots": 1, "sl_pct": 30.0, "tp_pct": 0.0},
        ],
    },
    {
        "id": "iron_condor",
        "name": "Iron Condor (±200 / ±500)",
        "kind": "options",
        "description": "Defined-risk condor: Sell ±200 CE/PE, Buy ±500 wings, 35% SL on short legs.",
        "entry_time": "09:20",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "SELL", "option_type": "CE", "offset": 200, "lots": 1, "sl_pct": 35.0, "tp_pct": 0.0},
            {"side": "SELL", "option_type": "PE", "offset": -200, "lots": 1, "sl_pct": 35.0, "tp_pct": 0.0},
            {"side": "BUY", "option_type": "CE", "offset": 500, "lots": 1, "sl_pct": 0.0, "tp_pct": 0.0},
            {"side": "BUY", "option_type": "PE", "offset": -500, "lots": 1, "sl_pct": 0.0, "tp_pct": 0.0},
        ],
    },
    {
        "id": "bull_call_spread",
        "name": "Bull Call Spread (ATM / +200)",
        "kind": "options",
        "description": "Debit spread: Buy ATM CE + Sell +200 OTM CE at 09:30 IST.",
        "entry_time": "09:30",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "BUY", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 35.0, "tp_pct": 60.0},
            {"side": "SELL", "option_type": "CE", "offset": 200, "lots": 1, "sl_pct": 35.0, "tp_pct": 60.0},
        ],
    },
    {
        "id": "orb_ema_15m",
        "name": "15m ORB + EMA20 (Futures — Requires Dated Futures Data)",
        "kind": "futures",
        "description": "Dated historical futures ORB+EMA20 (blocked until data/fno/futures/{SYMBOL}/*.parquet supplied).",
        "entry_time": "09:30",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.01,
        "sl_pct": 0.35,
        "tp_pct": 0.70,
        "legs": [
            {"side": "BUY", "option_type": "FUT", "offset": 0, "lots": 1, "sl_pct": 0.35, "tp_pct": 0.70},
        ],
    },
]


def load_saved_strategies() -> list[dict[str, Any]]:
    if not os.path.exists(SAVED_STRATEGIES_PATH):
        return []
    try:
        with open(SAVED_STRATEGIES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_custom_strategy(payload: dict[str, Any]) -> dict[str, Any]:
    # A strategy with no legs cannot be tested or traded, so it is rejected at the
    # boundary instead of being persisted as an unusable chip in the picker.
    legs = [leg for leg in (payload.get("legs") or []) if isinstance(leg, dict)]
    if not legs:
        raise ValueError("A strategy needs at least one leg before it can be saved.")
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("A strategy needs a name before it can be saved.")
    os.makedirs(os.path.dirname(SAVED_STRATEGIES_PATH), exist_ok=True)
    items = load_saved_strategies()
    sid = str(payload.get("id") or f"custom_{int(datetime.utcnow().timestamp())}").strip()
    entry = {
        "id": sid,
        "name": name,
        "kind": str(payload.get("kind") or "options"),
        "description": str(payload.get("description") or "Custom multi-leg strategy"),
        "entry_time": str(payload.get("entry_time") or "09:20"),
        "exit_time": str(payload.get("exit_time") or "15:15"),
        "expiry_filter": str(payload.get("expiry_filter") or "all"),
        "slippage_pct": float(payload.get("slippage_pct") or 0.5),
        "move_sl_cost": bool(payload.get("move_sl_cost", False)),
        "tsl_pct": float(payload.get("tsl_pct") or 0.0),
        "mtm_sl": float(payload.get("mtm_sl") or 0.0),
        "mtm_tp": float(payload.get("mtm_tp") or 0.0),
        "legs": legs,
        "custom": True,
    }
    items = [x for x in items if x.get("id") != sid]
    items.append(entry)
    with open(SAVED_STRATEGIES_PATH, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)
    return entry


def delete_custom_strategy(sid: str) -> bool:
    """Remove a saved strategy. Returns True when a row was actually removed."""
    target = str(sid or "").strip()
    if not target:
        raise ValueError("A strategy id is required.")
    os.makedirs(os.path.dirname(SAVED_STRATEGIES_PATH), exist_ok=True)
    items = load_saved_strategies()
    remaining = [x for x in items if x.get("id") != target]
    removed = len(items) - len(remaining)
    if removed:
        with open(SAVED_STRATEGIES_PATH, "w", encoding="utf-8") as f:
            json.dump(remaining, f, indent=2)
    return bool(removed)


def purge_empty_strategies() -> int:
    """Drop saved strategies that have no legs (unusable, left by old callers)."""
    items = load_saved_strategies()
    kept = [x for x in items if (x.get("legs") or [])]
    removed = len(items) - len(kept)
    if removed:
        os.makedirs(os.path.dirname(SAVED_STRATEGIES_PATH), exist_ok=True)
        with open(SAVED_STRATEGIES_PATH, "w", encoding="utf-8") as f:
            json.dump(kept, f, indent=2)
    return removed


def get_builder_metadata() -> dict[str, Any]:
    audit = get_data_audit_summary()
    indices = {}
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        sp = audit["spot"].get(sym)
        op = audit["options"].get(sym)
        if sp:
            indices[sym] = {
                "lot_size": get_lot_size(sym),
                "strike_step": STRIKE_STEP[sym],
                "min_date": sp["min_day"],
                "max_date": sp["max_day"],
                "option_expiries": op["files"] if op else 0,
            }
    return {
        "ok": True,
        "indices": indices,
        "futures": audit["futures"],
        "provenance": dict(DATASET_PROVENANCE),
        "prebuilt": PREBUILT_STRATEGIES,
        "saved": load_saved_strategies(),
    }


def _build_payoff_preview(legs: list[dict[str, Any]], spot_ref: float, step: int, lot_sz: int) -> list[dict[str, float]]:
    if not legs or spot_ref <= 0:
        return []
    atm = round(spot_ref / step) * step
    pts = []
    for k in range(-8, 9):
        px = atm + k * step
        total = 0.0
        for lg in legs:
            side = 1.0 if str(lg.get("side", "BUY")).upper() == "BUY" else -1.0
            otype = str(lg.get("option_type", "CE")).upper()
            lots = max(1, int(lg.get("lots") or 1))
            strike = atm + int(lg.get("offset") or 0)
            if otype == "FUT":
                total += side * (px - spot_ref) * lot_sz * lots
            elif otype == "CE":
                total += side * max(0.0, px - strike) * lot_sz * lots
            elif otype == "PE":
                total += side * max(0.0, strike - px) * lot_sz * lots
        pts.append({"spot": float(px), "pnl": round(total, 2)})
    return pts


def run_builder_backtest(cfg: dict[str, Any]) -> dict[str, Any]:
    kind = str(cfg.get("kind") or "options").lower()
    legs = list(cfg.get("legs") or [])
    if kind == "futures" or (len(legs) == 1 and str(legs[0].get("option_type", "")).upper() == "FUT"):
        return run_futures_backtest(cfg)

    res = run_options_backtest(cfg)
    symbol = res["symbol"]
    spot_ref = float(res["candles"][-1]["close"]) if res.get("candles") else 24000.0
    res["payoff"] = _build_payoff_preview(legs, spot_ref, STRIKE_STEP[symbol], get_lot_size(symbol))
    return res
