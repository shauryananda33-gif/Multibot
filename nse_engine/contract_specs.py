"""Contract-aware NSE/BSE historical lot sizes and expiry-day specifications.

Resolves lot size by (symbol, expiry_date, trade_date) so newly introduced
contracts and existing long-dated rollovers are handled accurately with
circular provenance and effective dates.
"""
from __future__ import annotations

from datetime import date
from typing import Any

STRIKE_STEP: dict[str, int] = {
    "NIFTY": 50,
    "BANKNIFTY": 100,
    "SENSEX": 100,
}

EXCHANGE_FOR_SYMBOL: dict[str, str] = {
    "NIFTY": "NSE",
    "BANKNIFTY": "NSE",
    "SENSEX": "BSE",
}


def _d(val: str | None) -> str:
    return (val or "").strip()[:10]


def get_contract_lot_size(
    symbol: str,
    expiry_date: str | None = None,
    trade_date: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return (lot_size, spec_metadata) for (symbol, expiry_date, trade_date)."""
    sym = symbol.strip().upper()
    exp = _d(expiry_date)
    td = _d(trade_date)
    if not exp and not td:
        exp = "2026-01-01"
    ref = exp or td

    if sym == "NIFTY":
        # Jan 2026+ series transitioned EOD 2025-12-30 (NSE/FAOP/70616)
        if exp >= "2026-01-01" or (not exp and td >= "2025-12-31"):
            return 65, {"symbol": sym, "lot_size": 65, "effective_date": "2025-12-30 EOD", "circular": "NSE/FAOP/70616"}
        # Nov 20, 2024 new contracts; existing long-dated transitioned late-Dec 2024 EOD
        if exp >= "2025-01-01" or (exp >= "2024-11-21" and (not td or td >= "2024-11-20")) or (not exp and td >= "2024-12-27"):
            return 75, {"symbol": sym, "lot_size": 75, "effective_date": "2024-11-20", "circular": "NSE/FAOP/64625"}
        # Apr 26, 2024 revision (existing long-dated kept 50 until rollover; new contracts got 25)
        if exp >= "2024-04-26" and (not td or td >= "2024-04-26") and ref < "2024-11-21":
            return 25, {"symbol": sym, "lot_size": 25, "effective_date": "2024-04-26", "circular": "NSE/FAOP/61547"}
        return 50, {"symbol": sym, "lot_size": 50, "effective_date": "2021-05-01", "circular": "NSE_HISTORICAL_BASELINE"}

    if sym == "BANKNIFTY":
        if exp >= "2026-01-01" or (not exp and td >= "2025-12-31"):
            return 30, {"symbol": sym, "lot_size": 30, "effective_date": "2025-12-30 EOD", "circular": "NSE/FAOP/70616"}
        if exp >= "2025-05-01" or (not exp and td >= "2025-04-26"):
            return 35, {"symbol": sym, "lot_size": 35, "effective_date": "2025-04-25", "circular": "NSE/FAOP/67372"}
        if exp >= "2024-11-21" or (not exp and td >= "2024-12-27"):
            return 30, {"symbol": sym, "lot_size": 30, "effective_date": "2024-11-20", "circular": "NSE/FAOP/64625"}
        if ref >= "2023-07-01":
            return 15, {"symbol": sym, "lot_size": 15, "effective_date": "2023-07-01", "circular": "NSE_BNF_2023_REV"}
        return 25, {"symbol": sym, "lot_size": 25, "effective_date": "2021-05-01", "circular": "NSE_HISTORICAL_BASELINE"}

    if sym == "SENSEX":
        if exp >= "2027-01-01" or (not exp and td >= "2026-10-30"):
            return 25, {"symbol": sym, "lot_size": 25, "effective_date": "2026-10-30", "circular": "BSE_20260930-58"}
        if exp >= "2025-01-10" or (exp >= "2024-11-21" and (not td or td >= "2024-11-20")) or (not exp and td >= "2024-12-28"):
            return 20, {"symbol": sym, "lot_size": 20, "effective_date": "2024-11-20", "circular": "SEBI/HO/MRD/TPD-1/P/CIR/2024/132"}
        return 10, {"symbol": sym, "lot_size": 10, "effective_date": "2023-05-15", "circular": "BSE_HISTORICAL_BASELINE"}

    return 1, {"symbol": sym, "lot_size": 1, "effective_date": "UNKNOWN", "circular": "FALLBACK"}


def expected_expiry_weekday(symbol: str, expiry_date: str) -> dict[str, Any]:
    """Return expected exchange expiry weekday rule for an expiry date.

    Accounts for SEBI/NSE/BSE Sep 1, 2025 expiry rationalization (including
    July 31, 2025 EOD realignment of existing Sep 2025+ long-dated NSE contracts).
    """
    sym = symbol.strip().upper()
    exp = _d(expiry_date)
    actual_wd = date.fromisoformat(exp).strftime("%a")
    if sym in ("NIFTY", "BANKNIFTY"):
        if exp >= "2025-09-01":
            rule_wd, circ = "Tue", "NSE/FAOP/68589_68685_68747"
        elif sym == "BANKNIFTY" and "2023-09-06" <= exp <= "2024-11-13":
            rule_wd, circ = "Wed", "NSE_BNF_WED_WEEKLY_ERA"
        else:
            rule_wd, circ = "Thu", "NSE_PRE_SEP2025_THU"
    elif sym == "SENSEX":
        if exp >= "2025-09-01":
            rule_wd, circ = "Thu", "BSE_SEP2025_THU"
        elif exp >= "2025-01-01":
            rule_wd, circ = "Tue", "BSE_JAN2025_TUE"
        else:
            rule_wd, circ = "Fri", "BSE_PRE_2025_FRI"
    else:
        rule_wd, circ = actual_wd, "UNKNOWN"

    return {
        "symbol": sym,
        "expiry": exp,
        "actual_weekday": actual_wd,
        "expected_weekday": rule_wd,
        "holiday_shifted": actual_wd != rule_wd,
        "circular": circ,
    }
