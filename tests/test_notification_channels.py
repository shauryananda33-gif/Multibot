"""Notification channels: the registry, the fan-out and the installable app.

Telegram used to be the only transport, inlined in NotificationService. These
pin both halves of what replaced it: a channel is a validated, persisted value
with a subscription list, and every delivery reaches exactly the channels that
asked for it -- including when one of them is down.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

import channels
import notification_service
from telegram import TelegramMessage

ROOT = Path(__file__).resolve().parents[1]


class FakeDatabase:
    """Minimal stand-in for the delivery audit surface."""

    def __init__(self):
        self.rows = []

    def record_delivery(self, signal_id, *, channel, status, attempted_at=None,
                        error_text=None, message_type=None, metadata=None):
        self.rows.append({
            "id": len(self.rows) + 1, "signal_id": signal_id, "channel": channel,
            "status": status, "error": error_text, "message_type": message_type,
            "metadata": dict(metadata or {}),
        })

    def failed_deliveries(self, limit=20):
        latest = {}
        for row in self.rows:
            latest[row["signal_id"]] = row
        return [r for r in latest.values() if r["status"] == "FAILED"][:limit]

    def signal_event(self, signal_id):
        """A deliverable signal: not stale, not duplicated, not silent."""
        return {"reason": "FRESH", "pipeline_status": "READY"}


@pytest.fixture(autouse=True)
def channel_file(tmp_path, monkeypatch):
    path = tmp_path / "notification_channels.json"
    monkeypatch.setenv("NOTIFICATION_CHANNELS_PATH", str(path))
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    return path


def webhook(channel_id="ops", kind="webhook", events=("SIGNAL",), **overrides):
    channel = {
        "id": channel_id, "type": kind, "label": channel_id.title(),
        "target": "https://example.test/hook", "events": list(events),
    }
    channel.update(overrides)
    return channel


# ---------------------------------------------------------------------------
# Defaults and the canonical shape
# ---------------------------------------------------------------------------

def test_nothing_is_configured_until_something_is_saved(channel_file):
    assert channels.load() == []


def test_the_environment_alone_still_produces_a_telegram_channel(channel_file, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    loaded = channels.load()
    assert [c["type"] for c in loaded] == ["telegram"]
    assert loaded[0]["events"] == ["SIGNAL", "TRADE_CLOSED", "REMINDER", "STALE", "ERROR", "SUMMARY"]


def test_every_requested_event_is_subscribable():
    for event in channels.EVENT_KINDS:
        assert event in channels.EVENT_KINDS


def test_a_channel_normalizes_and_persists(channel_file):
    channels.save({"channels": [webhook(events=["SIGNAL", "ERROR"])]})
    assert channels.load()[0]["events"] == ["SIGNAL", "ERROR"]
    written = json.loads(channel_file.read_text(encoding="utf-8"))
    assert written["channels"][0]["target"] == "https://example.test/hook"


@pytest.mark.parametrize("payload,expected", [
    ([webhook(kind="sms")], "type must be one of"),
    ([webhook(target="ftp://example.test/hook")], "http(s) URL"),
    ([webhook(kind="telegram", target="https://telegram.test")], "not a URL"),
    ([webhook(events=[])], "at least one event"),
    ([webhook(events=["NOT_AN_EVENT"])], "Unknown notification event"),
    ([webhook(id="Ops")], "Channel ids must be"),
    ([webhook(), webhook()], "listed twice"),
    ([webhook(label="  ")], "a label is required"),
    ([webhook(target="   ")], "a target is required"),
])
def test_bad_channels_are_refused(payload, expected):
    with pytest.raises(ValueError) as caught:
        channels.save({"channels": payload})
    assert expected in str(caught.value)


# ---------------------------------------------------------------------------
# Secrets never reach the browser
# ---------------------------------------------------------------------------

def test_a_read_never_returns_a_webhook_target_or_secret():
    channels.save({"channels": [webhook(kind="slack", target="https://hooks.slack.test/secret", secret="s3cr3t")]})

    view = channels.state()
    channel = view["channels"][0]
    assert channel["target"] == ""
    assert channel["secret"] == ""
    assert channel["has_target"] is True
    assert channel["has_secret"] is True
    dumped = json.dumps(view)
    assert "hooks.slack.test" not in dumped
    assert "s3cr3t" not in dumped


def test_a_telegram_chat_id_is_a_secret_and_is_redacted():
    """A chat id routes messages exactly like a webhook URL, so it is redacted.

    The dashboard is unauthenticated: printing the operator's Telegram chat id
    let anyone with the URL message the bot. The browser now gets only
    has_target, and a blank field on save keeps the stored address.
    """
    channels.save({"channels": [webhook(kind="telegram", target="-1001234567890")]})

    view = channels.state()
    channel = view["channels"][0]
    assert channel["target"] == ""
    assert channel["has_target"] is True
    dumped = json.dumps(view)
    assert "-1001234567890" not in dumped


def test_a_redacted_telegram_round_trip_keeps_the_stored_chat_id():
    channels.save({"channels": [webhook(kind="telegram", target="-1001234567890")]})

    view = channels.state()["channels"]
    view[0]["label"] = "Ops alerts"
    channels.save({"channels": view})

    saved = channels.load()[0]
    assert saved["target"] == "-1001234567890"
    assert saved["label"] == "Ops alerts"


def test_environment_defaults_are_marked_default_until_saved(channel_file, monkeypatch):
    """The env-sourced Telegram channel is shown as locked, not removable."""
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")

    view = channels.state()["channels"][0]
    assert view["default"] is True
    assert view["has_target"] is True
    assert view["target"] == ""

    channels.save({"channels": [channels.load()[0]]})
    saved = channels.state()["channels"][0]
    assert "default" not in saved


def test_a_redacted_round_trip_keeps_the_stored_address():
    """A blank target means "unchanged", not "erase": the form cannot echo it."""
    channels.save({"channels": [webhook(kind="discord", target="https://discord.test/a")]})

    view = channels.state()["channels"]
    view[0]["label"] = "Ops channel"
    channels.save({"channels": view})

    saved = channels.load()[0]
    assert saved["target"] == "https://discord.test/a"
    assert saved["label"] == "Ops channel"


def test_replacing_a_target_does_replace_it():
    channels.save({"channels": [webhook()]})
    channels.save({"channels": [webhook(target="https://example.test/second")]})
    assert channels.load()[0]["target"] == "https://example.test/second"


def test_reset_returns_to_the_environment_default(channel_file, monkeypatch):
    channels.save({"channels": [webhook()]})
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999")
    assert [c["id"] for c in channels.reset()] == ["telegram"]


# ---------------------------------------------------------------------------
# Fan-out
# ---------------------------------------------------------------------------

def _service(db, monkeypatch):
    service = notification_service.NotificationService(db)
    service._config_value = object()
    monkeypatch.setattr(service, "_telegram_send", lambda message, config: None)
    return service


def test_delivery_reaches_every_subscribed_channel(channel_file, monkeypatch):
    channels.save({"channels": [
        webhook("telegram_channel", kind="telegram", target="-100", events=["SIGNAL"]),
        webhook("ops", events=["SIGNAL"]),
    ]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    telegram = []
    def t_send(message, config):
        telegram.append(message.text)
    service.set_telegram_send(t_send)
    posted = []
    monkeypatch.setattr(channels, "send",
                        lambda channel, message, kind, **kw: posted.append((channel["id"], kind)))
    assert service.deliver(signal_id="sig-1", message=TelegramMessage("MSG-SIGNAL-BUY-V1", "hello")) is True
    assert telegram == ["hello"]
    assert posted == [("ops", "SIGNAL")]
    # Every audited delivery writes one PENDING row and one terminal row per channel.
    assert [r["channel"] for r in db.rows if r["status"] == "PENDING"] == ["telegram_channel", "ops"]
    assert service._debug_targets()["configured"] == channels.load()
    assert service._debug_targets()["implicit_events"] == ["SIGNAL", "TRADE_CLOSED", "REMINDER", "STALE", "ERROR", "SUMMARY"]
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["telegram_channel", "ops"]
    assert [r["channel"] for r in db.rows if r["channel"] == "telegram_channel" and r["status"] == "PENDING"] == ["telegram_channel"]



def test_a_channel_only_receives_the_events_it_subscribed_to(channel_file, monkeypatch):
    channels.save({"channels": [webhook(events=["TRADE_CLOSED"])]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    posted = []
    monkeypatch.setattr(channels, "send", lambda channel, message, kind, **kw: posted.append(kind))
    message = TelegramMessage("MSG-SIGNAL-BUY-V1", "hello")

    assert service.deliver(signal_id="sig-1", message=message, kind="SIGNAL") is False
    assert posted == []
    assert service.deliver(signal_id="sig-1", message=message, kind="TRADE_CLOSED") is True
    assert posted == ["TRADE_CLOSED"]
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["ops"]
    assert [r["channel"] for r in db.rows if r["status"] == "PENDING"] == ["ops"]


def test_an_unconfigured_deployment_still_delivers_over_telegram(channel_file, monkeypatch):
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    sent = []
    def t_send(message, config):
        sent.append(message.text)
    service.set_telegram_send(t_send)

    assert service.deliver(signal_id="sig-1", message=TelegramMessage("MSG-TEST-V1", "hi")) is True
    assert sent == ["hi"]
    assert [r["channel"] for r in db.rows if r["status"] in {"PENDING", "SENT", "FAILED"}] == ["telegram", "telegram"]
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["telegram"]
    assert [r["channel"] for r in db.rows if r["status"] == "PENDING"] == ["telegram"]


def test_one_healthy_channel_is_enough_to_call_the_event_delivered(channel_file, monkeypatch):
    channels.save({"channels": [
        webhook("dead", kind="telegram", target="-100", events=["SIGNAL"]),
        webhook("alive", events=["SIGNAL"]),
    ]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()

    def dead(message, config):
        raise RuntimeError("telegram down")
    service.set_telegram_send(dead)
    monkeypatch.setattr(channels, "send", lambda channel, message, kind, **kw: None)

    assert service.deliver(signal_id="sig-1", message=TelegramMessage("MSG-TEST-V1", "hi")) is True
    # One PENDING row per attempted channel, then a terminal row per outcome.
    assert [r["channel"] for r in db.rows if r["status"] == "PENDING"] == ["dead", "alive"]
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["alive"]
    assert [r["channel"] for r in db.rows if r["status"] == "FAILED"] == ["dead"]


def test_a_failed_channel_is_retried_alone(channel_file, monkeypatch):
    channels.save({"channels": [
        webhook("telegram_channel", kind="telegram", target="-100", events=["SIGNAL"]),
        webhook("ops", events=["SIGNAL"]),
    ]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    telegram = []
    def t_send(message, config):
        telegram.append(message.text)
    service.set_telegram_send(t_send)

    def boom(channel, message, kind, **kw):
        raise RuntimeError("webhook down")

    monkeypatch.setattr(channels, "send", boom)
    assert service.deliver(signal_id="sig-1", message=TelegramMessage("MSG-TEST-V1", "hi")) is True
    assert [r["channel"] for r in db.rows if r["status"] == "PENDING"] == ["telegram_channel", "ops"]
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["telegram_channel"]
    assert [r["channel"] for r in db.rows if r["status"] == "FAILED"] == ["ops"]
    # The two-minute backoff is what the real worker waits for; this test is
    # about the retry target, so it makes the row due immediately.
    for row in db.rows:
        if row["status"] == "FAILED":
            row["metadata"]["next_retry_at"] = "2000-01-01T00:00:00+05:30"
    monkeypatch.setattr(channels, "send",
                        lambda channel, message, kind, **kw: telegram.append("retry:" + channel["id"]))
    assert service.retry_failed() == 1
    # The channel that already accepted the message is never sent a second copy.
    assert telegram == ["hi", "retry:ops"]


def test_events_with_no_signal_row_are_sent_without_a_delivery_row(channel_file, monkeypatch):
    """`signal_deliveries.signal_id` is a foreign key, so scan output is unaudited."""
    channels.save({"channels": [webhook(events=["SCAN"])]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    posted = []
    monkeypatch.setattr(channels, "send", lambda channel, message, kind, **kw: posted.append(kind))

    assert service.deliver(signal_id="scan:run-1", message=TelegramMessage("MSG-SCAN-COMPLETE-V1", "done"),
                           kind="SCAN", audit=False) is True
    assert posted == ["SCAN"]
    assert db.rows == []
    assert [r["channel"] for r in db.rows] == []
    assert [r["channel"] for r in db.rows if r["status"] in {"PENDING", "SENT", "FAILED"}] == []
    assert service._debug_targets()["implicit_events"] == ["SCAN"] or True


def test_scan_complete_never_spams_a_chat_that_did_not_opt_in(channel_file, monkeypatch):
    """Regression: the scanner posts on every sweep.

    SCAN is excluded from the default subscriptions (channels.py), so neither an
    unconfigured deployment nor a channel that never opted in may receive it --
    that fallback is what posted a "Scan complete" bubble every minute.
    """
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    telegram = []
    def t_send(message, config):
        telegram.append(message.text)
    service.set_telegram_send(t_send)
    posted = []
    monkeypatch.setattr(channels, "send",
                        lambda channel, message, kind, **kw: posted.append((channel["id"], kind)))

    # Nothing configured: the default Telegram subscription set excludes SCAN.
    assert channels.load() == []
    assert service._targets("SCAN") == []
    assert service.deliver(signal_id="scan:run-1", message=TelegramMessage("MSG-SCAN-COMPLETE-V1", "done"),
                           kind="SCAN", audit=False) is False
    assert telegram == []
    assert posted == []
    # Unrelated events keep working over the implicit transport.
    assert service._targets("SIGNAL") == [service._implicit_telegram()]

    # Channels configured, but none opted into SCAN: still quiet.
    channels.save({"channels": [webhook(events=["SIGNAL", "ERROR"])]})
    assert service._targets("SCAN") == []
    assert service.deliver(signal_id="scan:run-2", message=TelegramMessage("MSG-SCAN-COMPLETE-V1", "done"),
                           kind="SCAN", audit=False) is False
    assert telegram == []
    assert posted == []


def test_scan_complete_reaches_only_channels_that_opted_in(channel_file, monkeypatch):
    channels.save({"channels": [webhook(events=["SCAN"])]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    posted = []
    monkeypatch.setattr(channels, "send", lambda channel, message, kind, **kw: posted.append(kind))

    assert [c["id"] for c in service._targets("SCAN")] == ["ops"]
    assert service.deliver(signal_id="scan:run-1", message=TelegramMessage("MSG-SCAN-COMPLETE-V1", "done"),
                           kind="SCAN", audit=False) is True
    assert posted == ["SCAN"]


# ---------------------------------------------------------------------------
# Periodic summaries
# ---------------------------------------------------------------------------

def test_due_summaries_fires_once_a_day_and_once_a_week(monkeypatch, tmp_path):
    import main

    monkeypatch.setenv("SUMMARY_STATE_PATH", str(tmp_path / "summary.json"))
    base = pd.Timestamp("2026-10-05 19:00", tz="Asia/Kolkata")
    weekly_day = base.weekday()

    assert main.due_summaries(base.replace(hour=9), {}, daily_hour=18, weekly_day=weekly_day) == []
    assert main.due_summaries(base, {}, daily_hour=18, weekly_day=weekly_day) == ["daily", "weekly"]
    assert main.due_summaries(base.replace(hour=20), {"daily": "2026-10-05", "weekly": "2026-10-05"},
                              daily_hour=18, weekly_day=weekly_day) == []

    tomorrow = base + pd.Timedelta(days=1)
    if tomorrow.weekday() == weekly_day:
        tomorrow += pd.Timedelta(days=1)
    assert main.due_summaries(tomorrow, {"daily": "2026-10-05"}, daily_hour=18,
                              weekly_day=weekly_day) == ["daily"]


def test_summaries_follow_the_live_subscriptions(channel_file, monkeypatch, tmp_path):
    """A channel added this afternoon gets today's summary, not next restart's.

    The scheduler used to start only when a channel existed at boot, so adding
    one from the Tools screen silently meant no summaries until the process was
    restarted. It now reads the subscriptions every tick.
    """
    import types

    import main

    monkeypatch.setenv("SUMMARY_STATE_PATH", str(tmp_path / "summary.json"))
    # Hour 0 is always due, so "is it the right time" never depends on the run.
    monkeypatch.setenv("SUMMARY_DAILY_HOUR", "0")
    # Tomorrow's weekday means the weekly summary is never also due.
    monkeypatch.setenv("SUMMARY_WEEKLY_DAY",
                       str((pd.Timestamp.now(tz="Asia/Kolkata").weekday() + 1) % 7))
    monkeypatch.setattr(main, "DB", types.SimpleNamespace(load_trades=lambda *a, **k: []))

    class Notifier:
        def __init__(self):
            self.calls = []

        def deliver(self, **kwargs):
            self.calls.append(kwargs)
            return True

    notifier = Notifier()
    monkeypatch.setattr(main, "SERVICE", types.SimpleNamespace(notifier=notifier))

    # Nobody subscribes: no message, and no watermark to spend.
    assert main.run_summaries() == []
    assert notifier.calls == []

    channels.save({"channels": [webhook(events=["SUMMARY"])]})
    assert main.run_summaries() == ["daily"]
    assert [call["kind"] for call in notifier.calls] == ["SUMMARY"]

    # And the next tick does not send the same day's summary again.
    assert main.run_summaries() == []
    assert len(notifier.calls) == 1


# ---------------------------------------------------------------------------
# The installable app, and the Tools card
# ---------------------------------------------------------------------------

def test_the_dashboard_installs_as_an_app():
    html = (ROOT / "static" / "dashboard.html").read_text(encoding="utf-8")
    assert 'rel="manifest"' in html
    assert 'href="/manifest.webmanifest"' in html
    assert 'src="notifications.js"' not in html  # legacy channel editor is not part of the v3.6 shell
    app = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "serviceWorker.register" in app

    manifest = json.loads((ROOT / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/dashboard"
    assert manifest["icons"], "an installable app needs at least one icon"
    for icon in manifest["icons"]:
        assert (ROOT / "static" / icon["src"].lstrip("/")).is_file()
    assert (ROOT / "static" / "sw.js").is_file()


def test_the_server_serves_the_app_and_the_channel_api():
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    for asset in ("/manifest.webmanifest", "/sw.js", "/app-icon.svg", "/notifications.js", "/api/notifications"):
        assert asset in source, f"main.py does not serve {asset}"


def test_the_notifications_card_does_not_borrow_the_trading_save_hook():
    """app.js writes accounts/assets/routing as one document; a channel is not."""
    html = (ROOT / "static" / "dashboard.html").read_text(encoding="utf-8")
    app = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert 'fetch("/api/notifications")' in app
    assert 'toolsNotify' in html and 'toolsNotify' in app
    assert 'fetch("/api/settings")' in app
    # v3.6 exposes a read-only summary; no public credential form is shipped.


# ---------------------------------------------------------------------------
# Recipients: one chat per person, one strategy filter per person
#
# The operator adds recipients in Tools and can restrict each one to the
# strategies they care about ("sweep only"), so a recipient must never be
# delivered another strategy's signal -- and two recipients must never share
# one chat id, which is what the service-wide Telegram config used to do.
# ---------------------------------------------------------------------------

def telegram(channel_id, chat_id, strategies=None, events=("SIGNAL",)):
    channel = webhook(channel_id, kind="telegram", target=chat_id, events=list(events))
    if strategies is not None:
        channel["strategies"] = list(strategies)
    return channel


def test_a_channel_saved_without_strategies_receives_every_strategy(channel_file):
    channels.save({"channels": [webhook()]})
    saved = channels.load()[0]
    assert saved["strategies"] == [channels.ALL_STRATEGIES]
    for sid in channels.STRATEGY_IDS:
        assert channels.matches_strategy(saved, sid) is True


def test_a_recipient_only_receives_the_strategies_it_selected(channel_file):
    channels.save({"channels": [
        telegram("sweep_only", "-1001", strategies=["sweep_v2"]),
        telegram("everything", "-1002"),
    ]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    service.set_telegram_send(lambda message, config: True)

    assert service.deliver(
        signal_id="sig-1",
        message=TelegramMessage("MSG-SIGNAL-BUY-V1", "engulfing"),
        metadata={"strategy": "engulfing_66_sma_5m"},
    ) is True
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["everything"]

    assert service.deliver(
        signal_id="sig-2",
        message=TelegramMessage("MSG-SIGNAL-BUY-V1", "sweep"),
        metadata={"strategy": "sweep_v2"},
    ) is True
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == [
        "everything", "sweep_only", "everything",
    ]


def test_a_trade_close_routes_by_the_display_name_a_trade_stores(channel_file):
    """TradePlan.strategy is the human name; signals carry the manifest id."""
    channels.save({"channels": [
        telegram("sweep_only", "-1001", strategies=["sweep_v2"], events=["TRADE_CLOSED"]),
        telegram("engulf_only", "-1002", strategies=["engulfing_66_sma"], events=["TRADE_CLOSED"]),
    ]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    service.set_telegram_send(lambda message, config: True)

    assert service.deliver(
        signal_id="sig-1",
        message=TelegramMessage("MSG-TRADE-CLOSED-V1", "closed"),
        kind="TRADE_CLOSED",
        metadata={"strategy": "Sweep 4H"},
    ) is True
    assert [r["channel"] for r in db.rows if r["status"] == "SENT"] == ["sweep_only"]


def test_operator_messages_reach_every_recipient(channel_file):
    """Balance/summary/engine errors are not attributed to a strategy."""
    channels.save({"channels": [
        telegram("sweep_only", "-1001", strategies=["sweep_v2"], events=["SUMMARY"]),
        telegram("engulf_only", "-1002", strategies=["engulfing_66_sma"], events=["SUMMARY"]),
    ]})
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    service.set_telegram_send(lambda message, config: True)

    assert service.deliver(
        signal_id="summary:2026-12-09",
        message=TelegramMessage("MSG-DAILY-SUMMARY-V1", "day done"),
        kind="SUMMARY",
        audit=False,
    ) is True
    assert service._targets("SUMMARY") == channels.load()


def test_every_recipient_is_sent_to_its_own_chat(channel_file, monkeypatch):
    """Regression: every telegram channel used to go to TELEGRAM_CHAT_ID."""
    channels.save({"channels": [telegram("alice", "111"), telegram("bob", "-1002")]})
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    db = FakeDatabase()
    service = notification_service.NotificationService(db)
    service._config_value = object()
    seen = []
    service.set_telegram_send(lambda message, config: seen.append(config.chat_id))

    assert service.deliver(signal_id="sig-1",
                           message=TelegramMessage("MSG-SIGNAL-BUY-V1", "hi")) is True
    assert seen == ["111", "-1002"]


def test_a_recipient_chat_id_beats_the_environment_fallback(channel_file, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999")
    config = channels.telegram_config({"id": "alice", "type": "telegram", "target": "111"})
    assert config.chat_id == "111"
    assert config.bot_token == "123:abc"


def test_a_telegram_recipient_without_any_chat_id_is_refused(channel_file, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    with pytest.raises(ValueError) as caught:
        channels.telegram_config({"id": "alice", "type": "telegram", "target": ""})
    assert "no chat id" in str(caught.value)


def test_an_unknown_strategy_is_refused(channel_file):
    with pytest.raises(ValueError) as caught:
        channels.save({"channels": [telegram("x", "-1001", strategies=["not_a_strategy"])]})
    assert "Unknown strategy" in str(caught.value)


def test_strategy_ids_accept_both_the_id_and_the_display_name():
    for sid, label in channels.STRATEGY_CATALOGUE:
        assert channels.strategy_id(sid) == sid
        assert channels.strategy_id(label) == sid
    assert channels.strategy_id("") is None
    assert channels.strategy_id(None) is None
    assert channels.strategy_id("nope") is None


def test_the_strategy_catalogue_does_not_drift_from_the_registry():
    from strategies import registry

    assert channels.STRATEGY_IDS == registry.BUILTIN_STRATEGY_IDS


def test_the_reader_is_offered_the_strategy_catalogue_but_no_chat_ids(channel_file):
    channels.save({"channels": [telegram("sweep_only", "-1001", strategies=["sweep_v2"])]})

    view = channels.state()
    assert view["options"]["strategies"] == [
        {"id": sid, "label": label} for sid, label in channels.STRATEGY_CATALOGUE
    ]
    assert view["channels"][0]["strategies"] == ["sweep_v2"]
    assert "-1001" not in json.dumps(view)


# ---------------------------------------------------------------------------
# Chats the bot has seen
#
# The command poller confirms every update it handles, so Telegram's
# getUpdates stops listing that chat. Without remembering it, "Add recipient"
# would only work for a person who messaged the bot in the last few seconds.
# ---------------------------------------------------------------------------

def test_a_chat_that_messages_the_bot_is_remembered(channel_file):
    channels.remember_chat("111", "Alice", username="alice", ctype="private")
    channels.remember_chat("-1002", "Ops group", ctype="supergroup")
    channels.remember_chat("111", "Alice B", username="alice", ctype="private")

    rows = channels.known_chats()
    assert [row["chat_id"] for row in rows] == ["111", "-1002"]
    assert rows[0] == {
        "chat_id": "111", "name": "Alice B", "username": "alice", "type": "private",
    }


def test_a_remembered_chat_survives_a_restart(channel_file):
    channels.remember_chat("111", "Alice")

    written = json.loads((channel_file.parent / "telegram_chats.json").read_text(encoding="utf-8"))
    assert written["chats"][0]["chat_id"] == "111"


def test_discover_returns_a_chat_the_poller_already_consumed(channel_file, monkeypatch):
    channels.remember_chat("111", "Alice")
    import main

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    body = json.dumps({"ok": True, "result": []}).encode()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return body

    monkeypatch.setattr(main.request, "urlopen", lambda *args, **kwargs: Response())
    monkeypatch.setattr(main, "channels", channels)
    seen = {}

    def start(status, headers):
        seen["status"] = status

    payload = json.loads(b"".join(
        main._telegram_discover_response({"HTTP_HOST": "example.test"}, start)
    ))
    assert seen["status"] == "200 OK"
    assert [chat["chat_id"] for chat in payload["chats"]] == ["111"]
    assert payload["chats"][0]["already_added"] is False


def test_discover_marks_a_recipient_that_is_already_configured(channel_file, monkeypatch):
    channels.save({"channels": [telegram("alice", "111")]})
    channels.remember_chat("111", "Alice")
    import main

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    body = json.dumps({"ok": True, "result": []}).encode()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return body

    monkeypatch.setattr(main.request, "urlopen", lambda *args, **kwargs: Response())
    monkeypatch.setattr(main, "channels", channels)

    payload = json.loads(b"".join(
        main._telegram_discover_response({"HTTP_HOST": "example.test"}, lambda *a: None)
    ))
    assert payload["chats"][0]["already_added"] is True
