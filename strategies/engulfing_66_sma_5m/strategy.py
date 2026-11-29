"""Engulf 66 SMA 5min strategy for NIFTY, BANKNIFTY and Bitcoin."""
from __future__ import annotations

import pandas as pd

from config import BITCOIN_SYMBOL, NIFTY_SYMBOLS
from strategies.base import StrategyManifest
from strategies.engulfing_66_sma.strategy import Engulfing66SMA


class Engulfing66SMA5m(Engulfing66SMA):
    """Closed-candle 5m engulfing entries around a 66-period SMA on NSE indices and Bitcoin."""

    _timeframe_label = "5M"
    _candle_delta = pd.Timedelta(minutes=5)

    manifest = StrategyManifest(
        id="engulfing_66_sma_5m",
        name="Engulf 66 SMA 5min",
        version="1.0.0",
        description=(
            "5-minute bullish/bearish engulfing entries near a 66 SMA on "
            "NIFTY 50, BANK NIFTY and Bitcoin with ATR body, slope, confirmation and cooldown filters."
        ),
        assets=(*NIFTY_SYMBOLS, BITCOIN_SYMBOL),
        timeframes=("5m",),
        schedule="completed_candle",
        account="nifty_5m",
        capabilities=("signal", "fixed_sl", "fixed_tp", "backtest"),
        parameters={
            **Engulfing66SMA.manifest.parameters,
            "timeframe": {
                "type": "select",
                "options": ["5m"],
                "default": "5m",
                "editable": False,
            },
            "max_trades_per_asset": {"type": "integer", "min": 1, "max": 100, "default": 10},
        },
    )

    def data_request(self, symbol: str, *, period: str = "5d") -> tuple[str, str]:
        supported = {"5d", "1mo", "30d", "60d"}
        requested = str(period or "5d").strip().lower()
        if requested not in supported:
            raise ValueError(
                "5-minute Yahoo backtests support 5d, 1mo, 30d, or 60d only; "
                "Yahoo does not provide a reliable 1-year 5-minute history."
            )
        warmup_map = {"5d": "30d", "1mo": "60d", "30d": "60d", "60d": "60d"}
        return "5m", warmup_map[requested]


def create_strategy() -> Engulfing66SMA5m:
    return Engulfing66SMA5m()
