import pandas as pd

from db import DatabaseManager


def test_signal_send_limit_survives_restart(tmp_path):
    path=tmp_path/"state.db";db=DatabaseManager(str(path));key="adaptive_trend|BTC-USD|BUY|2026-08-31T10:15:00+05:30";db.record_signal_send(key,"2026-08-31T10:20:00+05:30","2026-08-31T11:20:00+05:30","message",{"x":1});assert db.signal_count(key)==1
    reopened=DatabaseManager(str(path));assert reopened.signal_count(key)==1;assert len(reopened.due_reminders("2026-08-31T11:20:00+05:30"))==1
    reopened.mark_reminder_sent(key,"2026-08-31T11:21:00+05:30");assert reopened.signal_count(key)==2;assert reopened.due_reminders("2026-08-31T12:00:00+05:30")==[]

def test_account_daily_reset(tmp_path):
    db=DatabaseManager(str(tmp_path/"state.db"));rows=db.load_accounts(("nifty",),100000,"2026-08-31");assert rows["nifty"]["trades_today"]==0
    db.save_account("nifty",balance=98000,trades_today=2,planned_risk_used=4000,reset_date="2026-08-31")
    rows=db.load_accounts(("nifty",),100000,"2026-09-01");assert rows["nifty"]["trades_today"]==0 and rows["nifty"]["planned_risk_used"]==0

def test_load_signal_history_batches_delivery_and_send_state(tmp_path):
    from types import SimpleNamespace

    db = DatabaseManager(str(tmp_path / "history.db"))
    signal = SimpleNamespace(
        strategy="sweep_v2",
        version="2.0.0",
        symbol="BTC-USD",
        direction="BUY",
        timestamp=pd.Timestamp("2026-11-22T10:00:00+05:30"),
        timeframe="4h",
        reason="test signal",
        metadata={"entry": 100.0, "stop_loss": 95.0, "take_profit": 110.0},
    )
    signal_id = db.record_signal_event(
        "signal-1", "sweep_v2|BTC-USD|BUY|2026-11-22", signal,
        pipeline_status="READY",
    )
    db.record_delivery(signal_id, channel="telegram", status="FAILED", attempted_at="2026-11-22T10:01:00+05:30", error_text="temporary")
    db.record_delivery(signal_id, channel="telegram", status="SENT", attempted_at="2026-11-22T10:02:00+05:30")
    db.record_signal_send("sweep_v2|BTC-USD|BUY|2026-11-22", "2026-11-22T10:02:00+05:30")

    non_directional = SimpleNamespace(
        strategy="sweep_v2", version="2.0.0", symbol="AUDUSD=X", direction="NEUTRAL",
        timestamp=pd.Timestamp("2026-11-22T10:05:00+05:30"), timeframe="4h",
        reason="no sweep", metadata={},
    )
    db.record_signal_event(
        "signal-neutral", "sweep_v2|AUDUSD=X|NEUTRAL|2026-11-22T10:05",
        non_directional, pipeline_status="NON_DIRECTIONAL",
    )

    market_error = SimpleNamespace(
        strategy="sweep_v2", version="2.0.0", symbol="EURUSD=X", direction="NO_SIGNAL",
        timestamp=pd.Timestamp("2026-11-22T10:06:00+05:30"), timeframe="4h",
        reason="MARKET_DATA_ERROR", metadata={"diagnostics": {"failing_field": "close"}},
    )
    db.record_signal_event(
        "signal-error", "sweep_v2|EURUSD=X|NO_SIGNAL|2026-11-22T10:06",
        market_error, pipeline_status="ERROR",
    )

    original_connect = db._connect
    connection_count = 0

    def counted_connect():
        nonlocal connection_count
        connection_count += 1
        return original_connect()

    db._connect = counted_connect
    rows = db.load_signal_history(500)

    assert connection_count == 1
    assert len(rows) == 2
    assert rows[0]["pipeline_status"] == "ERROR"
    assert rows[0]["metadata"]["diagnostics"]["failing_field"] == "close"
    assert rows[1]["direction"] == "BUY"
    assert all(row["direction"] in {"BUY", "SELL"} or row["pipeline_status"] == "ERROR" for row in rows)
    buy_row = next(row for row in rows if row["direction"] == "BUY")
    assert buy_row["delivery"] == {
        "status": "SENT",
        "attempted_at": "2026-11-22T10:02:00+05:30",
        "error": None,
        "message_type": None,
    }
    assert buy_row["send_state"] == {
        "send_count": 1,
        "first_sent_at": "2026-11-22T10:02:00+05:30",
        "last_sent_at": "2026-11-22T10:02:00+05:30",
    }


def test_identical_market_cache_payload_does_not_rewrite_timestamp(tmp_path):
    db = DatabaseManager(str(tmp_path / "cache.db"))
    db.save_market_data_cache(
        "RELIANCE.NS|5d|1h|1", "RELIANCE.NS", "5d", "1h", True,
        '{"close":[100]}', "2026-11-25T10:00:00+00:00",
    )
    first = db.load_market_data_cache("RELIANCE.NS|5d|1h|1")
    db.save_market_data_cache(
        "RELIANCE.NS|5d|1h|1", "RELIANCE.NS", "5d", "1h", True,
        '{"close":[100]}', "2026-11-25T10:05:00+00:00",
    )
    second = db.load_market_data_cache("RELIANCE.NS|5d|1h|1")

    assert first["updated_at"] == second["updated_at"]
    assert second["payload"] == '{"close":[100]}'
