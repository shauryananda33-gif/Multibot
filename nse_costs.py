"""NSE / BSE F&O Lot Sizes and Effective-Dated Transaction Cost Shim."""
from __future__ import annotations

from nse_engine.contract_specs import get_contract_lot_size
from nse_engine.cost_model import calculate_futures_costs, calculate_options_costs

# Reference latest lot sizes (2026 series); use get_lot_size(symbol, expiry_date, trade_date) for historical runs.
NSE_LOT_SIZE: dict[str, int] = {
    "NIFTY": 65,
    "BANKNIFTY": 30,
    "SENSEX": 20,
    "FINNIFTY": 60,
    "MIDCPNIFTY": 120,
    "NIFTYNXT50": 25,
}


def get_lot_size(symbol: str, expiry_date: str | None = None, trade_date: str | None = None) -> int:
    sym = symbol.strip().upper()
    if sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        lot, _ = get_contract_lot_size(sym, expiry_date=expiry_date, trade_date=trade_date)
        return lot
    return NSE_LOT_SIZE.get(sym, 1)


def nse_futures_cost(
    turnover_buy: float,
    turnover_sell: float,
    *,
    trade_date: str = "2026-01-01",
    symbol: str = "NIFTY",
) -> float:
    return float(calculate_futures_costs(turnover_buy, turnover_sell, trade_date=trade_date, symbol=symbol)["total_cost"])


def nse_options_cost(
    turnover_buy: float,
    turnover_sell: float,
    *,
    trade_date: str = "2026-01-01",
    symbol: str = "NIFTY",
) -> float:
    return float(calculate_options_costs(turnover_buy, turnover_sell, trade_date=trade_date, symbol=symbol)["total_cost"])
