"""NSE F&O lot sizes, slippage, and statutory cost calculations."""
from __future__ import annotations

NSE_LOT_SIZE: dict[str, int] = {
    "^NSEI": 75,
    "NIFTY": 75,
    "^NSEBANK": 30,
    "BANKNIFTY": 30,
    "^BSESN": 20,
    "SENSEX": 20,
}


def get_lot_size(symbol: str) -> int:
    return NSE_LOT_SIZE.get(symbol.upper(), 1)


def nse_futures_cost(turnover_buy: float, turnover_sell: float) -> float:
    """Brokerage (Rs 20/order), STT (0.02% sell), Exch, SEBI, Stamp, 18% GST."""
    brok = 40.0
    stt = turnover_sell * 0.0002
    exch = (turnover_buy + turnover_sell) * 0.0000188
    sebi = (turnover_buy + turnover_sell) * 0.000001
    stamp = turnover_buy * 0.00002
    gst = (brok + exch + sebi) * 0.18
    return brok + stt + exch + sebi + stamp + gst


def nse_options_cost(turnover_buy: float, turnover_sell: float) -> float:
    """Brokerage (Rs 20/order), STT (0.1% sell), Exch, SEBI, Stamp, 18% GST."""
    brok = 40.0
    stt = turnover_sell * 0.001
    exch = (turnover_buy + turnover_sell) * 0.0003503
    sebi = (turnover_buy + turnover_sell) * 0.000001
    stamp = turnover_buy * 0.00003
    gst = (brok + exch + sebi) * 0.18
    return brok + stt + exch + sebi + stamp + gst
