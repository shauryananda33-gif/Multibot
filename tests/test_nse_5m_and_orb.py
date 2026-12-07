import pandas as pd

from strategies.orb_ema_fno.strategy import OrbEmaFnoStrategy
from strategy_scheduler import StrategyScheduler


def test_nse_5m_scheduler_market_hours_and_weekends():
    sched = StrategyScheduler()
    st = OrbEmaFnoStrategy()
    assert st.manifest.timeframes == ("5m",)
    assert sched.interval_seconds(st) == 300

    mon_morning = pd.Timestamp("2026-12-07 09:20:00+05:30")
    assert sched.is_due(st, mon_morning) is True
    # 2 minutes later is not a completed 5m bar
    assert sched.is_due(st, pd.Timestamp("2026-12-07 09:22:00+05:30")) is False
    # 09:25 completed bar is due
    assert sched.is_due(st, pd.Timestamp("2026-12-07 09:25:00+05:30")) is True
    # Advance to Friday close, then verify Saturday is never due
    assert sched.is_due(st, pd.Timestamp("2026-12-11 15:30:00+05:30")) is True
    assert sched.is_due(st, pd.Timestamp("2026-12-12 10:00:00+05:30")) is False


def test_orb_ema_fno_opening_range_breakout_signal():
    st = OrbEmaFnoStrategy()
    idx = pd.date_range("2026-12-07 09:15:00+05:30", periods=30, freq="5min")
    closes = [24000.0] * 3 + [24005.0 + i * 2.0 for i in range(26)] + [24120.0]
    df = pd.DataFrame({
        "Open": closes,
        "High": [c + 8.0 for c in closes],
        "Low": [c - 8.0 for c in closes],
        "Close": closes,
        "Volume": [1000] * 30,
    }, index=idx)
    sig = st.generate_signal("^NSEI", df, now=idx[-1])
    assert sig.direction == "BUY"
    assert sig.entry == 24120.0
    assert sig.stop_loss < sig.entry < sig.take_profit
