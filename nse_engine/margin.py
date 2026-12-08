"""Approximate SPAN + Exposure margin model for historical NSE/BSE options.

Because historical exchange SPAN parameter files are unavailable in data/fno/,
every margin figure is explicitly labeled as an approximation and never
represented as actual historical exchange margin.
"""
from __future__ import annotations

from typing import Any

_SPAN_PCT: dict[str, float] = {
    "NIFTY": 0.11,
    "BANKNIFTY": 0.12,
    "SENSEX": 0.12,
}
_EXPOSURE_PCT = 0.02
_FLOOR_PCT = 0.05

MARGIN_MODEL_DISCLAIMER = (
    "APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA: "
    "Estimated from spot notional, OTM buffer, and spread-wing hedging; "
    "not actual historical exchange SPAN/ELM margin."
)


def _single_short_margin(spot_px: float, strike: float, otype: str, opt_px: float, qty: int, symbol: str) -> float:
    span_pct = _SPAN_PCT.get(symbol.upper(), 0.12)
    otm = max(0.0, strike - spot_px) if otype == "CE" else max(0.0, spot_px - strike)
    base_rate = max(_FLOOR_PCT * spot_px, (span_pct + _EXPOSURE_PCT) * spot_px - 0.5 * otm)
    return (base_rate + opt_px) * qty


def estimate_portfolio_margin(
    legs: list[dict[str, Any]],
    *,
    spot_px: float,
    symbol: str = "NIFTY",
) -> dict[str, Any]:
    """Compute approximate SPAN + Exposure + net-debit margin for a multi-leg structure."""
    if not legs or spot_px <= 0:
        return {
            "required_margin": 0.0,
            "debit_premium": 0.0,
            "short_margin": 0.0,
            "hedge_benefit": 0.0,
            "is_approximation": True,
            "margin_model": "APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA",
            "disclaimer": MARGIN_MODEL_DISCLAIMER,
        }

    debit_premium = 0.0
    short_ce: list[dict[str, Any]] = []
    short_pe: list[dict[str, Any]] = []
    long_ce: list[dict[str, Any]] = []
    long_pe: list[dict[str, Any]] = []

    for lg in legs:
        side = str(lg.get("side") or "SELL").upper()
        otype = str(lg.get("otype") or lg.get("option_type") or "CE").upper()
        qty = int(lg.get("qty") or 0)
        px = float(lg.get("en_px") or lg.get("price") or 0.0)
        strike = float(lg.get("strike") or spot_px)
        item = {"strike": strike, "px": px, "qty": qty, "otype": otype}
        if side == "BUY":
            debit_premium += px * qty
            (long_ce if otype == "CE" else long_pe).append(item)
        else:
            (short_ce if otype == "CE" else short_pe).append(item)

    def _side_margin(shorts: list[dict[str, Any]], longs: list[dict[str, Any]], otype: str) -> tuple[float, float]:
        if not shorts:
            return 0.0, 0.0
        gross_short = sum(_single_short_margin(spot_px, s["strike"], otype, s["px"], s["qty"], symbol) for s in shorts)
        if not longs:
            return gross_short, 0.0
        # Pair short exposure with protective long wings of same option_type
        long_qty_avail = sum(l["qty"] for l in longs)
        hedged_margin = 0.0
        for s in shorts:
            uncovered = max(0, s["qty"] - long_qty_avail)
            covered = s["qty"] - uncovered
            long_qty_avail = max(0, long_qty_avail - covered)
            if covered > 0:
                nearest_long = min(longs, key=lambda l: abs(l["strike"] - s["strike"]))
                width = abs(nearest_long["strike"] - s["strike"])
                hedged_margin += (width + 0.015 * spot_px) * covered
            if uncovered > 0:
                hedged_margin += _single_short_margin(spot_px, s["strike"], otype, s["px"], uncovered, symbol)
        effective = min(gross_short, hedged_margin)
        return effective, max(0.0, gross_short - effective)

    ce_m, ce_benefit = _side_margin(short_ce, long_ce, "CE")
    pe_m, pe_benefit = _side_margin(short_pe, long_pe, "PE")

    # Straddle/Strangle portfolio recognition: 100% of larger side + 50% of smaller side when both CE & PE are short
    if ce_m > 0 and pe_m > 0:
        combined_short = max(ce_m, pe_m) + 0.5 * min(ce_m, pe_m)
        straddle_benefit = (ce_m + pe_m) - combined_short
    else:
        combined_short = ce_m + pe_m
        straddle_benefit = 0.0

    required = round(combined_short + debit_premium, 2)
    return {
        "required_margin": required,
        "debit_premium": round(debit_premium, 2),
        "short_margin": round(combined_short, 2),
        "hedge_benefit": round(ce_benefit + pe_benefit + straddle_benefit, 2),
        "is_approximation": True,
        "margin_model": "APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA",
        "disclaimer": MARGIN_MODEL_DISCLAIMER,
    }
