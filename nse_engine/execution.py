"""Execution helpers, 3-state liquidity classification, and model-estimated BS Greeks."""
from __future__ import annotations

import math


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bs_price_delta(spot: float, strike: float, t_years: float, rate: float, sigma: float, otype: str) -> tuple[float, float]:
    if t_years <= 1e-6 or sigma <= 1e-6 or spot <= 0 or strike <= 0:
        intrinsic = max(0.0, spot - strike) if otype == "CE" else max(0.0, strike - spot)
        delta = (1.0 if spot > strike else 0.0) if otype == "CE" else (-1.0 if spot < strike else 0.0)
        return intrinsic, delta
    sqt = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * t_years) / (sigma * sqt)
    d2 = d1 - sigma * sqt
    disc = math.exp(-rate * t_years)
    if otype == "CE":
        px = spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
        delta = _norm_cdf(d1)
    else:
        px = strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
    return px, delta


def estimate_bs_iv_delta(
    *,
    option_px: float,
    spot_px: float,
    strike: float,
    t_years: float,
    option_type: str,
    rate: float = 0.065,
) -> dict[str, float | None]:
    """Pure-math Black-Scholes estimator (zero scipy).

    Returned values are MODEL-ESTIMATED, never exchange-observed Greeks.
    """
    otype = option_type.strip().upper()
    intrinsic = max(0.0, spot_px - strike) if otype == "CE" else max(0.0, strike - spot_px)
    if option_px <= intrinsic + 1e-4 or t_years <= 1e-6 or spot_px <= 0 or strike <= 0:
        _, delta = _bs_price_delta(spot_px, strike, max(t_years, 1e-6), rate, 0.18, otype)
        return {"estimated_iv": None, "estimated_delta": round(delta, 4)}

    lo, hi = 0.01, 3.0
    for _ in range(36):
        mid = 0.5 * (lo + hi)
        px, _ = _bs_price_delta(spot_px, strike, t_years, rate, mid, otype)
        if px < option_px:
            lo = mid
        else:
            hi = mid
    sigma = 0.5 * (lo + hi)
    _, delta = _bs_price_delta(spot_px, strike, t_years, rate, sigma, otype)
    return {"estimated_iv": round(sigma, 4), "estimated_delta": round(delta, 4)}


def classify_liquidity(volume: int | None, open_interest: int | None) -> dict[str, str]:
    """3-state liquidity classification: MISSING, ZERO, or POSITIVE."""
    vol_state = "MISSING" if volume is None else ("ZERO" if volume <= 0 else "POSITIVE")
    oi_state = "MISSING" if open_interest is None else ("ZERO" if open_interest <= 0 else "POSITIVE")
    return {"volume_state": vol_state, "oi_state": oi_state}


def evaluate_intrabar_exit(
    *,
    side: str,
    bar_high: float,
    bar_low: float,
    sl_lvl: float | None,
    tp_lvl: float | None,
) -> tuple[str | None, float | None]:
    """Deterministic worst-case intrabar exit: SL executes BEFORE TP on same-bar touch."""
    is_buy = side.strip().upper() == "BUY"
    if is_buy:
        if sl_lvl is not None and bar_low <= sl_lvl:
            return "SL_HIT", sl_lvl
        if tp_lvl is not None and bar_high >= tp_lvl:
            return "TP_HIT", tp_lvl
    else:
        if sl_lvl is not None and bar_high >= sl_lvl:
            return "SL_HIT", sl_lvl
        if tp_lvl is not None and bar_low <= tp_lvl:
            return "TP_HIT", tp_lvl
    return None, None
