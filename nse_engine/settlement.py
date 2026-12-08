"""European index option expiry settlement calculator.

Settles open positions on expiry day using the underlying index's official
closing/settlement value — NEVER the final option candle price.
"""
from __future__ import annotations

from typing import Any

from nse_data.catalog import get_expiry_settlement_spot
from nse_engine.cost_model import BrokeragePlan, calculate_options_costs


def settle_option_at_expiry(
    *,
    symbol: str,
    expiry_date: str,
    strike: int,
    option_type: str,
    side: str,
    entry_px: float,
    qty: int,
    brokerage_plan: BrokeragePlan | None = None,
    fno_dir: str | None = None,
    underlying_settle_override: float | None = None,
) -> dict[str, Any]:
    """Compute European expiry settlement and independent ledger record."""
    if underlying_settle_override is not None:
        settle_info = {
            "available": True,
            "settlement_price": float(underlying_settle_override),
            "settlement_ts": f"{expiry_date} 15:30:00+05:30",
            "trading_day": expiry_date,
            "source": "override",
            "settlement_rule": "EXPLICIT_OVERRIDE",
            "settlement_is_proxy": False,
            "settlement_bar_hm": "15:30",
            "settlement_is_session_close_bar": False,
            "settlement_fallback_used": False,
        }
    else:
        settle_info = get_expiry_settlement_spot(symbol, expiry_date, fno_dir=fno_dir)

    if not settle_info or not settle_info.get("available", True):
        reason = (settle_info or {}).get("reason") or "SETTLEMENT_VALUE_UNAVAILABLE"
        return {
            "ok": False,
            "status": "SETTLEMENT_VALUE_UNAVAILABLE",
            "reason": reason,
            "record_type": "EXPIRY_SETTLEMENT",
            "symbol": symbol,
            "expiry": expiry_date,
            "strike": strike,
            "option_type": option_type,
            "settlement_rule": (settle_info or {}).get("settlement_rule"),
            "settlement_source": (settle_info or {}).get("source"),
            "error": (
                f"Underlying settlement value unavailable for {symbol} on {expiry_date} "
                f"(reason={reason})."
            ),
        }

    spot_settle = float(settle_info["settlement_price"])
    otype = option_type.strip().upper()
    intrinsic = max(0.0, spot_settle - float(strike)) if otype == "CE" else max(0.0, float(strike) - spot_settle)
    exercised = intrinsic > 0.0

    is_buy = side.strip().upper() == "BUY"
    gross = (intrinsic - entry_px) * qty if is_buy else (entry_px - intrinsic) * qty

    turnover_buy = entry_px * qty if is_buy else intrinsic * qty
    turnover_sell = intrinsic * qty if is_buy else entry_px * qty
    # Exercise STT applies ONLY to the option buyer (purchaser) on ITM exercise.
    # Option writers (sellers) do not pay exercise STT at settlement.
    costs = calculate_options_costs(
        turnover_buy,
        turnover_sell,
        trade_date=expiry_date,
        symbol=symbol,
        orders=1 if not exercised else 2,
        is_expiry_exercise=(exercised and is_buy),
        settlement_value_turnover=(intrinsic * qty) if (exercised and is_buy) else 0.0,
        brokerage_plan=brokerage_plan,
    )

    return {
        "ok": True,
        "status": "SETTLED_ITM_EXERCISED" if exercised else "EXPIRED_OTM_WORTHLESS",
        "record_type": "EXPIRY_SETTLEMENT",
        "symbol": symbol,
        "expiry": expiry_date,
        "strike": strike,
        "option_type": otype,
        "side": side.strip().upper(),
        "qty": qty,
        "entry_px": round(entry_px, 2),
        "underlying_settle_px": round(spot_settle, 2),
        "intrinsic_value": round(intrinsic, 2),
        "exercised": exercised,
        "gross_pnl": round(gross, 2),
        "costs": costs["total_cost"],
        "cost_breakdown": costs,
        "net_pnl": round(gross - costs["total_cost"], 2),
        "settlement_source": settle_info["source"],
        "settlement_ts": settle_info["settlement_ts"],
        "settlement_rule": settle_info.get("settlement_rule"),
        "settlement_is_proxy": bool(settle_info.get("settlement_is_proxy", False)),
        "settlement_bar_epoch": settle_info.get("settlement_bar_epoch"),
        "settlement_bar_hm": settle_info.get("settlement_bar_hm"),
        "settlement_is_session_close_bar": settle_info.get("settlement_is_session_close_bar"),
        "settlement_fallback_used": bool(settle_info.get("settlement_fallback_used", False)),
        "settlement_duplicate_rows_removed": int(settle_info.get("duplicate_rows_removed") or 0),
    }
