import numpy as np
import pandas as pd
import pytest

from backtest import backtest_strategy
from config import ACCOUNT_SIZES
from strategies.adaptive_trend import AdaptiveTrendMomentum
from strategies.base import Signal


def _frame():
    index = pd.date_range("2026-01-01", periods=4, freq="D", tz="Asia/Kolkata")
    return pd.DataFrame(
        {
            "open": [100.0, 101.0, 102.0, 103.0],
            "high": [101.0, 104.0, 111.0, 104.0],
            "low": [99.0, 100.0, 101.0, 102.0],
            "close": [100.0, 102.0, 108.0, 103.0],
        },
        index=index,
    )


def _signals(frame):
    out = [
        Signal("Trend Pulse", "1.0.0", "BTC-USD", "NO_SIGNAL", ts, "1D", "NO_SETUP")
        for ts in frame.index
    ]
    out[1] = Signal(
        "Trend Pulse", "1.0.0", "BTC-USD", "BUY", frame.index[0], "1D",
        "TEST_ENTRY", 100.0, 95.0, 110.0,
    )
    # This second signal occurs while the first trade is still open. It must
    # remain visible as a signal, but must not create an overlapping position.
    out[2] = Signal(
        "Trend Pulse", "1.0.0", "BTC-USD", "SELL", frame.index[1], "1D",
        "TEST_OVERLAP", 102.0, 107.0, 92.0,
    )
    return out


def test_backtest_enters_at_next_candle_open_and_checks_entry_bar(monkeypatch):
    frame = _frame()
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))

    result = backtest_strategy(strategy, "BTC-USD", frame, account="macro")

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.entry == pytest.approx(101.0)  # not the prior close of 100
    assert trade.exit == pytest.approx(110.0)   # target is hit on the next bar
    assert trade.timestamp == frame.index[1]
    assert trade.risk_inr == pytest.approx(2_000.0)
    assert trade.exit_timestamp == frame.index[2]
    assert trade.exit_reason == "TAKE_PROFIT"
    assert len(result.signals) == 3  # overlapping signal is not silently discarded
    assert result.diagnostics["blocked_open_position"] == 1


def test_backtest_uses_historical_account_routing_not_request_time(monkeypatch):
    frame = _frame()
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))
    routes = {
        frame.index[1]: "macro",
        frame.index[2]: "ny_session",
        frame.index[3]: "ny_session",
    }

    result = backtest_strategy(
        strategy, "BTC-USD", frame, account="macro",
        account_resolver=lambda timestamp: routes[timestamp],
    )

    assert result.starting_account == pytest.approx(
        ACCOUNT_SIZES["macro"] + ACCOUNT_SIZES["ny_session"]
    )
    assert result.trades[0].account == "macro"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda frame: frame.assign(high=frame["low"] - 1),
        lambda frame: frame.assign(close=np.nan),
        lambda frame: frame.assign(open=0.0),
    ],
)
def test_backtest_rejects_invalid_ohlc_before_simulation(mutate):
    frame = mutate(_frame())
    with pytest.raises(ValueError, match="Backtest"):
        backtest_strategy(AdaptiveTrendMomentum(), "BTC-USD", frame, account="macro")


def test_backtest_rejects_duplicate_timestamps():
    frame = _frame()
    frame = pd.concat([frame, frame.iloc[[-1]]])
    with pytest.raises(ValueError, match="duplicate timestamps"):
        backtest_strategy(AdaptiveTrendMomentum(), "BTC-USD", frame, account="macro")


def test_warmup_candles_are_not_counted_as_backtest_trades(monkeypatch):
    frame = _frame()
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))

    result = backtest_strategy(
        strategy, "BTC-USD", frame, account="macro", start_at=frame.index[2]
    )

    assert len(result.trades) == 1
    assert result.trades[0].timestamp == frame.index[2]
    assert result.trades[0].direction == "SELL"


def test_same_candle_stop_and_target_uses_conservative_stop_first(monkeypatch):
    frame = _frame()
    frame.loc[frame.index[1], "high"] = 111.0
    frame.loc[frame.index[1], "low"] = 94.0
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))

    result = backtest_strategy(strategy, "BTC-USD", frame, account="macro")

    assert result.trades[0].exit == pytest.approx(95.0)
    assert result.trades[0].exit_reason == "STOP_LOSS"


def test_gap_through_stop_fills_at_the_next_open(monkeypatch):
    frame = _frame()
    frame.loc[frame.index[2], "open"] = 90.0
    frame.loc[frame.index[2], "high"] = 111.0
    frame.loc[frame.index[2], "low"] = 89.0
    frame.loc[frame.index[2], "close"] = 100.0
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))

    result = backtest_strategy(strategy, "BTC-USD", frame, account="macro")

    assert result.trades[0].exit == pytest.approx(90.0)
    assert result.trades[0].exit_reason == "STOP_LOSS_GAP"


def test_jpy_quote_uses_historical_inr_conversion_for_sizing_and_pnl(monkeypatch):
    frame = _frame()
    strategy = AdaptiveTrendMomentum()
    signals = [
        Signal("Trend Pulse", "1.0.0", "USDJPY=X", "NO_SIGNAL", ts, "1D", "NO_SETUP")
        for ts in frame.index
    ]
    signals[1] = Signal(
        "Trend Pulse", "1.0.0", "USDJPY=X", "BUY", frame.index[0], "1D",
        "TEST_ENTRY", 100.0, 95.0, 110.0,
    )
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: signals)
    fx_rates = pd.Series(0.5, index=frame.index)  # INR per JPY

    result = backtest_strategy(
        strategy, "USDJPY=X", frame, account="macro", fx_rate_series=fx_rates
    )

    assert result.trades[0].risk_inr == pytest.approx(2_000.0)
    assert result.trades[0].pnl == pytest.approx(3_000.0)


def test_jpy_quote_refuses_missing_historical_conversion(monkeypatch):
    frame = _frame()
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))

    with pytest.raises(ValueError, match="JPY-quoted"):
        backtest_strategy(strategy, "USDJPY=X", frame, account="macro")


def test_drawdown_includes_unrealised_loss_before_trade_exit(monkeypatch):
    frame = _frame()
    frame.loc[frame.index[1], "close"] = 100.0
    frame.loc[frame.index[1], "low"] = 99.0  # below entry, but above the 95 stop
    strategy = AdaptiveTrendMomentum()
    monkeypatch.setattr(strategy, "backtest_signals", lambda symbol, candles: _signals(candles))

    result = backtest_strategy(strategy, "BTC-USD", frame, account="macro")

    assert result.trades[0].exit_reason == "TAKE_PROFIT"
    assert result.metrics.max_drawdown_pct > 0.1
