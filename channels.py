"""Operator-editable notification channels.

Telegram was the only transport, hard-wired into `NotificationService`. This
module makes the transport a value: a small registry of channels, each with an
id, a type, a target and the events it subscribes to. Every channel receives the
same rendered message the Telegram builders already produce, so adding Discord,
Slack or a generic webhook never touches a strategy, the trade monitor or the
scan loop -- they all still call `NotificationService.deliver()` and fan-out
happens here.

Targets are secrets: a Discord/Slack webhook URL *is* the credential. The
dashboard is unauthenticated, so `state()` never returns a webhook target or an
auth secret -- it returns whether one is stored, and a replacement is only ever
written from the Tools screen. `POST` with an empty target keeps the stored one.
"""
from __future__ import annotations

import json
import logging
import os
import re
from urllib import error, request

from telegram import TelegramConfig, TelegramMessage

logger = logging.getLogger("multibot2.channels")

#: The events an operator can subscribe a channel to. The first three already
#: fire from the existing delivery call sites; the rest are wired in main.py.
EVENT_KINDS: tuple[str, ...] = ("SIGNAL", "TRADE_CLOSED", "REMINDER", "STALE", "SCAN", "ERROR", "SUMMARY")

#: The events a freshly-bootstrapped bot should send to chat by default.
#: `SCAN` is deliberately excluded: the scanner posts a "Scan complete" bubble
#: every sweep, which is noisy on frequent schedules; operators who want it can
#: add it back in Tools.
DEFAULT_EVENT_SUBSCRIPTIONS: list[str] = ["SIGNAL", "TRADE_CLOSED", "REMINDER", "STALE", "ERROR", "SUMMARY"]

#: Every strategy a recipient can subscribe to. Duplicated as data rather than
#: imported from `strategies.registry` so this module stays free of the strategy
#: runtime; `tests/test_notification_channels.py` asserts the two lists agree.
STRATEGY_CATALOGUE: tuple[tuple[str, str], ...] = (
    ("adaptive_trend", "Adaptive Trend"),
    ("engulfing_66_sma", "Engulfing 66 SMA"),
    ("engulfing_66_sma_5m", "Engulfing 66 SMA (5m)"),
    ("orb_ema_fno", "15m ORB + EMA20"),
    ("sweep_v2", "Sweep 4H"),
)

STRATEGY_IDS: tuple[str, ...] = tuple(sid for sid, _ in STRATEGY_CATALOGUE)

#: Trades store the strategy's display name (`TradePlan.strategy`), signals carry
#: the manifest id. Both must route identically, so either form resolves to the id.
_STRATEGY_ALIASES: dict[str, str] = {sid: sid for sid in STRATEGY_IDS}
_STRATEGY_ALIASES.update({label: sid for sid, label in STRATEGY_CATALOGUE})


def strategy_id(value) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return _STRATEGY_ALIASES.get(text) or (text if text in STRATEGY_IDS else None)

#: "all strategies" sentinel. Stored explicitly so an empty list can never be
#: mistaken for "matches nothing" (a recipient that receives no alerts is a
#: configuration bug, not a feature).
ALL_STRATEGIES = "*"

#: Transports that need nothing but the standard library. `telegram` is sent by
#: NotificationService (it owns the bot token); the others are plain JSON POSTs.
CHANNEL_TYPES: tuple[str, ...] = ("telegram", "discord", "slack", "webhook")

_WEBHOOK_TYPES = frozenset({"discord", "slack", "webhook"})

_DATABASE = None
_CONFIG_KEY = "notification_channels"


def configure_database(database) -> None:
    """Use the shared durable database for notification destinations/secrets."""
    global _DATABASE
    _DATABASE = database


CHANNEL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

DEFAULT_CHANNELS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notification_channels.json")


def channels_path() -> str:
    return os.getenv("NOTIFICATION_CHANNELS_PATH") or DEFAULT_CHANNELS_PATH


# ---------------------------------------------------------------------------
# Canonical shape
# ---------------------------------------------------------------------------

def default_channels() -> list[dict]:
    """The shipped default: Telegram, if the environment configures it.

    Read from the environment rather than persisted, so a checkout that already
    had a working Telegram token keeps delivering without anyone visiting Tools.
    """
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not chat_id:
        return []
    return [{
        "id": "telegram",
        "type": "telegram",
        "label": "Telegram",
        "target": chat_id,
        "enabled": True,
        "events": list(DEFAULT_EVENT_SUBSCRIPTIONS),
        "strategies": [ALL_STRATEGIES],
        "secret": "",
    }]


def _clean_id(value, taken: set[str]) -> str:
    if not isinstance(value, str) or not CHANNEL_ID_PATTERN.match(value):
        raise ValueError("Channel ids must be lower case letters, digits, dashes or underscores (2-32 characters)")
    if value in taken:
        raise ValueError(f"Channel {value} is listed twice")
    return value


def _clean_events(value) -> list[str]:
    if value is None:
        return list(EVENT_KINDS)
    if not isinstance(value, list) or not value:
        raise ValueError("A channel must subscribe to at least one event")
    out: list[str] = []
    for item in value:
        if item not in EVENT_KINDS:
            raise ValueError(f"Unknown notification event: {item}")
        if item not in out:
            out.append(item)
    return out


def _clean_strategies(value) -> list[str]:
    if value is None or value == [] or value == ALL_STRATEGIES:
        return [ALL_STRATEGIES]
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ValueError("A channel's strategies must be a list")
    out: list[str] = []
    for item in value:
        sid = str(item or "").strip()
        if sid == ALL_STRATEGIES:
            return [ALL_STRATEGIES]
        if sid not in STRATEGY_IDS:
            raise ValueError(f"Unknown strategy: {sid}. Valid: {', '.join(STRATEGY_IDS)}")
        if sid not in out:
            out.append(sid)
    if not out:
        return [ALL_STRATEGIES]
    return out


def matches_strategy(channel: dict, strategy: str | None) -> bool:
    """True when this channel wants alerts for `strategy`.

    A missing strategy on the message (balance, scan summary, errors raised
    outside a strategy) reaches every channel that subscribed to the event:
    those are operator messages, not strategy signals.
    """
    wanted = channel.get("strategies") or [ALL_STRATEGIES]
    if ALL_STRATEGIES in wanted or not strategy:
        return True
    resolved = strategy_id(strategy) or str(strategy)
    return resolved in wanted


# ---------------------------------------------------------------------------
# Chats that have spoken to the bot
#
# A bot cannot look up a phone number, and the command poller confirms (and so
# consumes) every update it handles -- after which getUpdates no longer lists
# the chat. Remembering each chat as its message arrives is what lets the owner
# add a second recipient a day later, instead of having to catch /start live.
# ---------------------------------------------------------------------------

_CHATS_KEY = "telegram_known_chats"
_MAX_KNOWN_CHATS = 50


def _known_chats_path() -> str:
    head, _ = os.path.split(channels_path())
    return os.path.join(head or ".", "telegram_chats.json")


def known_chats() -> list[dict]:
    """Every chat id this deployment has seen, newest first."""
    rows = None
    if _DATABASE is not None:
        stored = _DATABASE.load_app_config(_CHATS_KEY)
        if isinstance(stored, dict):
            rows = stored.get("chats")
    else:
        try:
            with open(_known_chats_path(), encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                rows = loaded.get("chats")
        except (OSError, ValueError):
            rows = None
    out = []
    for row in rows or []:
        if not isinstance(row, dict) or not str(row.get("chat_id") or "").strip():
            continue
        chat_id = str(row["chat_id"]).strip()
        out.append({
            "chat_id": chat_id,
            "name": str(row.get("name") or chat_id),
            "username": str(row.get("username") or ""),
            "type": str(row.get("type") or ""),
        })
    return out[:_MAX_KNOWN_CHATS]


def remember_chat(chat_id, name="", *, username="", ctype="") -> list[dict]:
    """Record a chat that spoke to the bot. Never raises on a write failure."""
    text = str(chat_id or "").strip()
    if not text:
        return known_chats()
    rows = [row for row in known_chats() if row["chat_id"] != text]
    rows.insert(0, {
        "chat_id": text,
        "name": str(name or username or text),
        "username": str(username or ""),
        "type": str(ctype or ""),
    })
    rows = rows[:_MAX_KNOWN_CHATS]
    payload = {"chats": rows}
    try:
        if _DATABASE is not None:
            _DATABASE.save_app_config(_CHATS_KEY, payload)
        else:
            _write(_known_chats_path(), payload)
    except Exception as exc:  # a full disk must not break command handling
        logger.warning("Could not record telegram chat %s: %s", text, exc)
    return rows


def normalize(payload) -> list[dict]:
    """Validate an incoming document and return it in canonical shape."""
    raw = payload.get("channels") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        raise ValueError("Channels must be a list")
    out: list[dict] = []
    taken: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Channel {index + 1} must be an object")
        cid = _clean_id(item.get("id"), taken)
        taken.add(cid)
        kind = item.get("type")
        if kind not in CHANNEL_TYPES:
            raise ValueError(f"Channel {cid}: type must be one of {', '.join(CHANNEL_TYPES)}")
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"Channel {cid}: a label is required")
        target = item.get("target")
        if target is not None and not isinstance(target, str):
            raise ValueError(f"Channel {cid}: target must be text")
        target = (target or "").strip()
        if not target:
            raise ValueError(f"Channel {cid}: a target is required")
        if kind in _WEBHOOK_TYPES and not target.startswith(("http://", "https://")):
            raise ValueError(f"Channel {cid}: a webhook target must be an http(s) URL")
        if kind == "telegram" and target.startswith(("http://", "https://")):
            raise ValueError(f"Channel {cid}: a Telegram target is a chat id, not a URL")
        secret = item.get("secret") or ""
        if not isinstance(secret, str):
            raise ValueError(f"Channel {cid}: secret must be text")
        out.append({
            "id": cid,
            "type": kind,
            "label": label.strip(),
            "target": target,
            "enabled": bool(item.get("enabled", True)),
            "events": _clean_events(item.get("events")),
            "strategies": _clean_strategies(item.get("strategies")),
            "secret": secret.strip(),
        })
    return out


def _merge_stored(incoming, stored: list[dict]) -> list:
    """Keep a stored target/secret when the dashboard sends a redacted blank.

    The read path strips secrets, so the round-trip sends them back empty. A
    blank means "unchanged", not "erase" -- the only way to remove an address is
    to delete the channel, and the only way to change one is to type a new one.
    Runs before validation because the redacted document would otherwise fail
    the "a target is required" check.
    """
    if not isinstance(incoming, list):
        return incoming
    by_id = {c["id"]: c for c in stored}
    out = []
    for item in incoming:
        if isinstance(item, dict):
            item = dict(item)
            previous = by_id.get(item.get("id"))
            if previous and previous.get("type") == item.get("type"):
                if not str(item.get("target") or "").strip():
                    item["target"] = previous.get("target", "")
                if not str(item.get("secret") or "").strip():
                    item["secret"] = previous.get("secret", "")
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _write(path: str, payload: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def load() -> list[dict]:
    """Load durable channels, importing the legacy JSON file on first use."""
    if _DATABASE is not None:
        stored = _DATABASE.load_app_config(_CONFIG_KEY)
        if stored is not None:
            try:
                return normalize(stored)
            except ValueError as exc:
                logger.error("Stored notification channels invalid; using environment defaults | error=%s", exc)
                defaults = default_channels()
                _DATABASE.save_app_config(_CONFIG_KEY, {"channels": defaults})
                return defaults

    path = channels_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        result = normalize(raw)
    except FileNotFoundError:
        return default_channels()
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Notification channels unreadable; using defaults | path=%s error=%s", path, exc)
        return default_channels()

    if _DATABASE is not None:
        # Import once, retaining webhook URLs, Telegram chat IDs and secrets.
        _DATABASE.save_app_config(_CONFIG_KEY, {"channels": result})
    return result


def save(payload) -> list[dict]:
    """Validate and persist channels, keeping redacted secrets unchanged."""
    raw = payload.get("channels") if isinstance(payload, dict) else payload
    result = normalize(_merge_stored(raw, load()))
    if _DATABASE is not None:
        _DATABASE.save_app_config(_CONFIG_KEY, {"channels": result})
    else:
        path = channels_path()
        try:
            _write(path, {"channels": result})
        except OSError as exc:
            raise ValueError(f"Could not write {path}: {exc}") from exc
    logger.info("Notification channels updated | channels=%d enabled=%d",
                len(result), sum(c["enabled"] for c in result))
    return result


def reset() -> list[dict]:
    """Restore environment defaults as a durable channel configuration."""
    result = default_channels()
    if _DATABASE is not None:
        _DATABASE.save_app_config(_CONFIG_KEY, {"channels": result})
        return result
    try:
        os.remove(channels_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ValueError(f"Could not remove {channels_path()}: {exc}") from exc
    return load()


def state() -> dict:
    """The live channels for the dashboard, with every secret redacted.

    A Telegram chat id routes messages exactly like a webhook URL does -- it is
    the address messages are delivered to -- so it is redacted the same way:
    the browser never sees it, a blank field means "keep the stored one", and
    `_merge_stored` restores it on save. Channels that come from the
    environment rather than a saved file are additionally marked `default` so
    the Tools card can show them as locked instead of removable.
    """
    stored = (_DATABASE.load_app_config(_CONFIG_KEY) is not None) if _DATABASE is not None else os.path.exists(channels_path())
    channels = []
    for channel in load():
        public = dict(channel)
        public["has_target"] = bool(channel["target"])
        public["target"] = ""
        public["has_secret"] = bool(channel["secret"])
        public["secret"] = ""
        if not stored:
            public["default"] = True
        channels.append(public)
    return {
        "channels": channels,
        "options": {
            "types": list(CHANNEL_TYPES),
            "events": list(EVENT_KINDS),
            "strategies": [{"id": sid, "label": label} for sid, label in STRATEGY_CATALOGUE],
            "telegram_configured": bool(os.getenv("TELEGRAM_BOT_TOKEN")),
        },
    }


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------

def find(channel_id: str) -> dict | None:
    for channel in load():
        if channel["id"] == channel_id:
            return channel
    return None


def payload_for(channel: dict, message: TelegramMessage, kind: str) -> dict:
    """The JSON body for a webhook-style transport.

    Slack and Discord both ignore unknown keys, and a generic receiver gets the
    structured event alongside the rendered text, so one body serves all three.
    """
    body = {
        "title": f"MULTIBOT2 · {kind}",
        "event": kind,
        "message_type": message.message_type,
        "text": message.text,
    }
    if channel["type"] == "discord":
        return {"content": message.text}
    if channel["type"] == "slack":
        return {"text": message.text}
    return body


def telegram_config(channel: dict):
    """A TelegramConfig for *this* recipient.

    The bot token is shared (one bot, many chats); the destination comes from
    the channel, falling back to the environment only for the implicit default
    channel that carries no target of its own.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not configured")
    chat_id = str(channel.get("target") or os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not chat_id:
        raise ValueError(f"Channel {channel.get('id') or 'telegram'} has no chat id")
    return TelegramConfig(bot_token=token, chat_id=chat_id)


def send(channel: dict, message: TelegramMessage, kind: str, *, timeout: int = 15) -> None:
    """POST one message to a webhook-style channel. Raises on failure."""
    if not message.text.strip():
        raise ValueError("Cannot send an empty notification")
    if channel["type"] == "telegram":
        raise ValueError("Telegram channels are delivered by NotificationService")
    data = json.dumps(payload_for(channel, message, kind)).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if channel["secret"]:
        headers["Authorization"] = f"Bearer {channel['secret']}"
    req = request.Request(channel["target"], data=data, headers=headers, method="POST")
    try:
        with request.urlopen(req, timeout=timeout) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"{channel['type']} webhook failed: HTTP {response.status}")
    except error.HTTPError as exc:
        raise RuntimeError(f"{channel['type']} webhook failed: HTTP {exc.code} {exc.reason}") from exc


__all__ = [
    "EVENT_KINDS", "CHANNEL_TYPES", "STRATEGY_CATALOGUE", "STRATEGY_IDS",
    "ALL_STRATEGIES", "strategy_id", "matches_strategy", "telegram_config",
    "known_chats", "remember_chat",
    "default_channels", "normalize", "load", "save", "reset", "state", "find",
    "send", "payload_for",
]
