import pandas as pd
import pytest

from config import parse_nse_holidays
from strategies.orb_ema_fno.strategy import OrbEmaFnoStrategy
from strategy_scheduler import StrategyScheduler


def test_nse_5m_scheduler_holidays_sessions_and_tz(monkeypatch):
    monkeypatch.setenv("NSE_MARKET_HOLIDAYS", "2026-12-08")
    assert parse_nse_holidays() == frozenset({"2026-12-08"})

    sched = StrategyScheduler()
    st = OrbEmaFnoStrategy()
    assert st.manifest.timeframes == ("5m",)
    assert sched.interval_seconds(st) == 300

    # First candle close at 09:20 IST (passed in UTC 03:50Z)
    first_utc = pd.Timestamp("2026-12-07 03:50:00+00:00")
    assert sched.is_due(st, first_utc) is True
    assert sched.is_due(st, pd.Timestamp("2026-12-07 09:22:00+05:30")) is False

    # Last candle close at 15:30 IST on Monday
    assert sched.is_due(st, pd.Timestamp("2026-12-07 15:30:00+05:30")) is True

    # Tuesday 2026-12-08 is configured NSE holiday -> skipped completely; next due is Wed 09:20 IST
    assert sched.is_due(st, pd.Timestamp("2026-12-08 10:00:00+05:30")) is False
    secs_to_wed = sched.seconds_until_next_due(st, pd.Timestamp("2026-12-08 09:00:00+05:30"))
    # From Tue 09:00 to Wed 09:20 is 24h 20m = 87600s
    assert secs_to_wed == pytest.approx(87600.0)

    # Weekend check after Friday 15:30 close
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
