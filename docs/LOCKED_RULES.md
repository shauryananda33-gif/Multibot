# Locked Rules — MULTIBOT2

**Status:** authoritative. These are **not** defaults to be tuned. A rebuild that
changes any of them is not the same product.

Values are asserted against `config.py` by `tests/test_config.py`,
`tests/test_account_limits.py` and `tests/test_rebuild_spec_inventory.py`.

**Rules 3, 4 and 5 are now *defaults*, not constants.** An operator can add
assets and accounts, and change any account's capital, daily limit or risk, from
Tools → Accounts, assets and routing. What stays locked is the *shipped* set:
the 25 built-in assets, the five built-in accounts and their default values are
never overwritten, and every account must still satisfy the bounds in
`config.py` (`ACCOUNT_MIN_*` / `ACCOUNT_MAX_*`) and fund its own daily risk
budget. Reset-to-defaults always returns to the values in `config.py`.

---

## 1. The eleven invariants

| # | Rule | Value | Where enforced |
|---|---|---|---|
| 1 | **Paper trading only** | Never place a real order. No broker API exists in this codebase. | `dashboard.system.mode` is always `"PAPER"` |
| 2 | **Yahoo Finance is the only provider** | `MARKET_DATA_PROVIDER = "yahoo"` | `config.py:21` |
| 3 | **Exactly 25 shipped assets** | `LIVE_ASSETS` / `BUILTIN_SYMBOLS` | `config.py:90,198` |
| 4 | **₹100,000 default account size** | `DEFAULT_ACCOUNT_SIZE_INR = 100_000` | `config.py:223` |
| 5 | **₹2,000 default risk per trade** | `DEFAULT_RISK_PER_TRADE_INR = 2_000` | `config.py:224` |
| 6 | **1.0× leverage — never higher** | `LEVERAGE = 1.0` | `config.py:243` |
| 7 | **Freshness is exactly 1 hour** | `SIGNAL_FRESHNESS_HOURS = 1` | `config.py:16` |
| 8 | **Max 2 sends per signal identity** | `send_count` caps at 2 | `db.py::record_signal_send` |
| 9 | **Supabase Postgres is the durable production database** | Runtime records persist in the private `multibot` schema; SQLite is local development only. Versioned Supabase migrations are authoritative. | `supabase_db.py`, `supabase/migrations/` |
| 10 | **IST everywhere** | `Asia/Kolkata` | `config.py:14` |
| 11 | **Signals on completed candles only** | `schedule = "completed_candle"` | `strategies/*.py::prepare_candles` |

### The two that are easiest to break by accident

**Rule 7 — freshness is exactly one hour, not a window.** A signal is `FRESH`
only while `age ≤ 1h`. It is not "recent enough", and there is no grace period.
The UI reads the server's `freshness` field and must never recompute it.

**Rule 8 — two sends, hard cap.** `record_signal_send` does
`count = min(count + 1, 2)`. The second send also sets `reminder_sent = 1`,
which retires the reminder. A rebuild that raises this cap re-notifies users
about the same signal indefinitely.

---

## 2. Asset universe — 25 assets

Assembled from four groups in `config.py`:

| Group | Source | Notes |
|---|---|---|
| NSE equities & indices | `NIFTY_SYMBOLS` | India, `09:15`–`15:30` |
| Gold | `GOLD_SYMBOL = "GC=F"` | Futures proxy |
| Bitcoin | `BITCOIN_SYMBOL = "BTC-USD"` | 24/7 |
| Forex | `FOREX_SYMBOLS` | — |

Each `AssetConfig` carries `symbol`, `label`, `yahoo_symbol` (the ticker — may
differ from `symbol`), `market`, `asset_type`, `group`, `sweep_timeframe`.

> **`symbol` ≠ `ticker` in general.** Always send `symbol` to the API and let
> the provider resolve the Yahoo ticker. Never construct a Yahoo ticker client-side.

Sweep hours are asset-class-specific, not global:
```python
BTC_SWEEP_HOURS_IST    = (1, 5, 9, 13, 17, 21)
GOLD_SWEEP_HOURS_IST   = (2, 6, 10, 14, 18, 22)
FOREX_SWEEP_HOURS_IST  = GOLD_SWEEP_HOURS_IST
NSE_INDEX_SWEEP_HOURS_IST = (9, 10, 11, 12, 13, 14)
SWEEP_MINUTE_NSE = 15 ; SWEEP_MINUTE_GLOBAL = 30
```

**Adding an asset is a deliberate change.** It moves the live count off 25 and
changes scan timing, so it is done from Tools → Accounts, assets and routing and
recorded in `bot_settings.json`, not by editing `LIVE_ASSETS`. An added asset
must join an **existing** account group — it cannot invent one — and must name
at least one strategy to scan it. Removing one of the 25 shipped assets is
still a code change.

---

## 3. Accounts and risk

```python
DEFAULT_ACCOUNT_SIZE_INR   = 100_000   # starting size for a new account
DEFAULT_RISK_PER_TRADE_INR = 2_000     # risk budget for a new account
LEVERAGE                   = 1.0
```

Five accounts **ship**, each with a daily trade cap and a daily planned-risk
cap. These are the defaults an operator can change, not hardcoded constants:

| Account | Daily trade limit | Default size | Default risk | Owner |
|---|---|---|---|---|
| `macro` | 20 | ₹100,000 | ₹2,000 | `adaptive_trend`, `engulfing_66_sma`, plus 5m BTC outside NY session |
| `nifty` | 5 | ₹100,000 | ₹2,000 | — |
| `nifty_5m` | 20 | ₹100,000 | ₹2,000 | `engulfing_66_sma_5m` on NSE indices only |
| `ny_session` | 3 | ₹100,000 | ₹2,000 | Global strategies during NY session, including 5m BTC |
| `sweep_4h` | 3 | ₹100,000 | ₹2,000 | `sweep_v2` |

An operator may add further accounts with their own size, limit and risk. Every
account is held to the same **fundability rule**, which is the invariant that
actually matters and replaces the old fixed numbers: `risk_per_trade ≤
starting_balance` and `risk_per_trade × daily_trade_limit ≤ starting_balance`.
A book that fails it is refused at save time, because it would size positions it
cannot pay for.

`account_names()` is the authoritative accessor — not the module-level
`ACCOUNT_NAMES`, which is rebound when settings change. The built-in names are
asserted against `config.BUILTIN_ACCOUNT_NAMES` by `tests/test_api_contract.py`.

Position sizing: **risk ÷ distance-to-stop** determines quantity, using **that
account's** risk budget rather than a global. Leverage 1.0 means no borrowing;
the ₹2,000 is a *risk budget*, not a notional cap.

`position_size = account.risk_per_trade / risk_per_unit`, where `risk_per_unit` is
`|entry − stop_loss|`. A trade is rejected when `risk_per_unit ≤ 0` — this is
the `NO_TRADE_PLAN` reason.

---

## 4. Signal identity and lifecycle

**Identity.** `signal_key` is derived from strategy + version + symbol +
direction + candle timestamp. It is the dedupe key across the whole system.

**Lifecycle states.** `signal_events.pipeline_status` moves through:
```
RECORDED → … → DELIVERED
```
Terminal set (`signal_lifecycle.TERMINAL`):
`NON_DIRECTIONAL`, `STALE`, `DUPLICATE_LIMIT`, `ACCOUNT_LIMIT`, `NO_TRADE_PLAN`,
`DELIVERED`, `ERROR`.

**Delivery.** `signal_deliveries` records every attempt:
`channel`, `status`, `attempted_at`, `error`, `message_type`. The dashboard
shows the **latest** attempt per signal.

**Actionability.** A signal is `actionable` only when it has all three trade
levels **and** is `FRESH` **and** is not in
`{STALE, ERROR, NO_TRADE_PLAN, ACCOUNT_LIMIT, DUPLICATE_LIMIT}`. Directional,
fresh and non-actionable are three different states. The UI must read the
server's `actionable` flag.

---

## 5. Persistence

**Supabase Postgres is the durable production database.** Render connects to
the private `multibot` schema through `supabase_db.DatabaseManager` using
`SUPABASE_DB_URL` (the Supabase session pooler, SSL required by default).
Accounts, trades, signal events, delivery history, scan history, scan-error
deduplication, market-data cache, calendar cache, runtime leases and Telegram
poll progress persist across restarts and redeployments.

The authoritative production schema is the ordered, additive migration chain
under `supabase/migrations/`. Apply new migrations to the Supabase project
before deploying code that depends on them. The root `schema.sql` and
`supabase/schema.sql` files are historical public-schema snapshots; do not
apply them to production.

Local development uses SQLite when `SUPABASE_DB_URL` is absent and `PORT`
is not set. A deployed Render process fails closed if the Supabase database
connection is missing; it must never silently fall back to ephemeral local
SQLite. `db.py` retains the SQLite-compatible persistence API and legacy
Turso/libSQL compatibility code, but the production adapter is Supabase
Postgres. Its legacy `turso_enabled` compatibility flag is not a reliable
backend identity; use `supabase_enabled`.

The dashboard reports `SUPABASE_POSTGRES` for production and `LOCAL_SQLITE`
for local development. The persistence adapter connects directly to Postgres;
Supabase REST API keys are not Postgres credentials. Never commit or expose
`SUPABASE_DB_URL` or its password.

## 6. Market data

| Rule | Value |
|---|---|
| Provider | Yahoo Finance only (`yfinance`) |
| Default timeframe | `1h` |
| Duration | `SIGNAL_FRESHNESS_HOURS = 1` |
| Cache | Durable, keyed by `cache_key` in `market_data_cache` |
| Validate hourly | `validate_hourly` flag rejects partial/stale hourly bars |

Strategies declare their own data need via `data_request()` and override what
they receive in `prepare_candles()`. A strategy that emits on an incomplete
candle violates rule 11.

`prepare_candles()` is the **single** ownership point for completion:
`StrategyEngine.evaluate` and `Strategy.backtest_signal` both enter through it
before `generate_signal`, and the base-class default drops a trailing candle
that is not provably complete for the manifest timeframe — so a strategy that
does not override it still cannot signal from an incomplete candle.

Transport failures surface as the reason `MARKET_DATA_ERROR` — never as an
exception that kills a scan. One bad asset must not fail the cycle.

---

## 7. Strategy plug-in rules

1. A strategy lives in `strategies/<id>/strategy.py` with a `__init__.py`.
2. It subclasses `Strategy` and declares a `StrategyManifest`.
3. `discover_strategies()` finds it automatically. **There is no manual
   registration list and no `build_default_registry`.**
4. It returns `Signal` objects. It does **not** place trades, send messages,
   or touch the database.
5. Risk, lifecycle and delivery stay owned by the core bot.
6. Adding a strategy must not require editing any core module. If it does, the
   architecture has regressed.

### The registered three
| Strategy | id | Timeframes | Assets | Account |
|---|---|---|---|---|
| Trend Pulse 1.0.0 | `adaptive_trend` | `1d` | 2 | `macro` |
| Engulf 66 SMA 1.0.2 | `engulfing_66_sma` | `1h` | 25 | `macro` |
| Sweep 4H 2.1.0 | `sweep_v2` | `1h`, `4h` | 25 | `sweep_4h` |

The count (3) and each name/version are asserted against the live registry by
`tests/test_version_consistency.py` and `tests/test_rebuild_spec_inventory.py`.

---

## 8. Notification rules

- Telegram is **optional**. With no `TELEGRAM_BOT_TOKEN` the bot runs fully and
  logs `TELEGRAM_FAILED`. Those log lines are expected, not errors.
- Max 2 sends per `signal_key`, then a single reminder, then silence.
- News pause (`/newspause`) gates delivery without disabling scanning.
- Failed deliveries are surfaced as `health.telegram_failed_deliveries`.

---

## 9. Operational rules

| Rule | Value |
|---|---|
| Bind | `0.0.0.0:$PORT`, default `10000` |
| Health path | `/ping` |
| Active worker owner | Atomic Supabase Postgres `runtime_leases` row; 60s lease, 15s heartbeat |
| Standby behavior | Dashboard may serve; scanner, monitor, reminders and Telegram polling remain stopped |
| Deployment database | `SUPABASE_DB_URL` session pooler required; deployed local-SQLite fallback is refused |
| Startup order | `main.py` only; `startup.py` is a compatibility wrapper |
| Auth | Operator login at `/login` (scrypt password hashes, server-side revocable sessions in `data/multibot_auth.db`, CLI `python -m multibot_auth`). Dashboard, diagnostics, backtest, settings, notifications and builder APIs require an operator session or a machine token (`ADMIN_API_TOKEN` and/or `DASHBOARD_API_TOKEN`, `X-Admin-Token` or `Bearer`). Two roles: the owner (`is_admin`) and the accounts the owner creates. Both read every data API; only the owner may manage accounts (`/api/admin/users`), notification recipients (`POST /api/notifications`) or a password. A created account gets **403** `ADMIN_ONLY`; a machine token gets **401**. There is no signup and no self-service reset, and the last active admin can never be demoted, disabled or deleted. `/api/calendar` and `/api/news` remain public market feeds; `/ping` and `/api/health` expose only liveness/keepalive facts. |
| Keepalive | External cron every 10 min; `/api/health` reports `OK` ≤ 15 min, else `STALE` |
| Python | `>=3.11`; CI uses 3.12 |
| Dependencies | `pandas>=2.2,<3`, `yfinance>=0.2.50,<1`, `requests>=2.31,<3`, `beautifulsoup4>=4.12,<5`, `libsql==0.1.11` (legacy compatibility only; not the production database) |
| Version | `release_notes.APP_VERSION`, mirrored to `pyproject.toml`, `MANIFEST.txt`, `README.md`, `WHATS_NEW.md` |
| Static assets | `dashboard.html`/`login.html` are served `no-store`; JS/CSS are served `no-cache` and referenced as `?v=<APP_VERSION>.<build>`. Bump that token in `static/dashboard.html` whenever an asset changes. |

`main.py` is the sole runtime entrypoint on AIC Cloud and Render. The process must acquire the database-backed primary lease before starting any worker that can scan, monitor or deliver. A standby process must not poll Telegram or run trading jobs. Lease renewal failure is fail-closed: stop workers and release ownership when possible. SIGTERM/SIGINT must set the shared stop event and release the lease. `startup.py` is only a compatibility wrapper and must never send an independent announcement.

`/ping` **must not** start a scan or mutate trading state. It exists purely to
keep the free Render service warm.

---

## 10. What a rebuild must never do

```
❌ Place a real trade, or add a broker API
❌ Change or add a data provider other than Yahoo
❌ Relax leverage above 1.0
❌ Emit a signal from an incomplete candle
❌ Recompute freshness, counts, or actionability in the UI
❌ Send a signal more than twice
❌ Run a deployment without its configured durable Turso database
❌ Add a 4th registered strategy without updating the docs and tests
❌ Change a locked value in config.py without updating this file
❌ Expose TURSO_AUTH_TOKEN to the browser
❌ Rename or remove an API field (see docs/API.md §14)
❌ Introduce a second source of truth for version or schema
```
