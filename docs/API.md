# API Contract — MULTIBOT2

**Status:** authoritative. Derived from `main.py`, `dashboard.py`, `signal_lifecycle.py`
and `db.py` at **v3.6.0**. Guarded by `tests/test_api_contract.py`.

**Why this file exists.** The server is a hand-rolled `wsgiref` application with
routing written inline in `main.py::web_server().app()`. There is no OpenAPI
document, no route table and no response-schema test. The dashboard is the only
consumer, and the only thing that knows the exact payload shape is the minified
rendering code in `app.js`. That makes a UI-only rebuild guesswork.

This document is the seam. A new front end may be written against this file alone.

---

## 1. Transport rules

| Rule | Value |
|---|---|
| Server | `wsgiref.simple_server`, `0.0.0.0:$PORT` |
| Port | `PORT` env var, default `10000` |
| JSON content type | `application/json; charset=utf-8` |
| JSON cache header | `Cache-Control: no-store` |
| Static HTML cache header | `Cache-Control: no-store` |
| Static JS/CSS cache header | `Cache-Control: public, max-age=3600` (build-versioned URLs) |
| Other static assets | `Cache-Control: public, max-age=3600` |
| Serialization | `json.dumps(payload, default=str)` — **non-serializable values are stringified, never dropped** |
| Auth | The dashboard is operator-only. `GET /login`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` and `POST /api/auth/password` manage a server-side session cookie (`mb_session`, HttpOnly, SameSite=Lax, Secure behind TLS, 12 h default or 30 d with "keep me signed in"). Every data API (`/api/dashboard`, `/api/diagnostics/sweep`, `/api/calendar`, `/api/news`, `/api/settings`, `/api/notifications`, `/api/builder/*`, `/api/chart/candles`, `/api/chart/assets`, `/api/chart/bars`, `/api/chart/search`, `/api/chart/strikes`, `/api/fno/*`, `/api/backtest*`, `/api/pylab/*`) requires that session and returns **401** `UNAUTHORIZED` to anonymous callers. Cross-origin requests receive **403** `CROSS_ORIGIN`. There are two roles: the **owner** (`is_admin`) and the accounts the owner creates in Tools. Both read every dashboard API; only the owner manages accounts, recipients and passwords — a created account gets **403** `ADMIN_ONLY` from `/api/admin/*`, `POST /api/notifications` and `POST /api/auth/password`. There is no signup and no self-service password reset. Headless callers may present `X-Admin-Token` or `Authorization: Bearer` with `ADMIN_API_TOKEN` or `DASHBOARD_API_TOKEN`, or a per-account `MULTIBOT_API_TOKENS` value. `POST /api/settings` is disabled on the dashboard (**403 Forbidden**). `POST /api/notifications` is owner-only: a created account gets **403** `ADMIN_ONLY` and a machine token gets **401**, so a script can never rewrite recipients. Public `/ping` and `/api/health` expose liveness/keepalive facts only. |
| CORS | None. Same-origin only; the configuration endpoints enforce it server-side. |

Because of `default=str`, a `pandas.Timestamp`, `Decimal` or `numpy.float64`
that leaks into a payload arrives as its `str()` form. Consumers must parse
defensively rather than assume a type.

### Time and number conventions
- All timestamps are **ISO-8601 strings**. Those with an offset are IST
  (`Asia/Kolkata`); naive ones are read as IST by the backend.
- Money is **unformatted numbers** (float), not strings. The UI formats to `₹`
  using `en-IN` grouping. See `app.js::inr`.
- Percentages are **numbers already in percent units** (`12.5` means 12.5%).
- **Null is meaningful.** `null` means "not set", which is distinct from `0`.
  `app.js` renders `null` as an em-dash `—`, never as `0`.

---

## 2. Route table

| Method | Path | Query params | Success | Failure |
|---|---|---|---|---|
| GET | `/` | — | 200 `text/html` | 404 |
| GET | `/dashboard` | — | 200 `text/html` | 404 |
| GET | `/login` | — | 200 `text/html` (sign-in page; redirects already-authenticated users to `/dashboard`) | 404 |
| GET | `/ping` | — | 200 `text/plain` → `pong` | — |
| GET | `/api/health` | — | 200 JSON | **503** JSON |
| GET | `/api/dashboard` | — | 200 JSON | **500** JSON |
| GET | `/api/diagnostics/sweep` | `period` (default `30d`) | 200 JSON | **500** JSON |
| GET | `/api/calendar` | `date`, `impact`, `refresh` | 200 JSON | **400** JSON |
| GET | `/api/news` | identical — **alias of `/api/calendar`** | 200 JSON | **400** JSON |
| GET | `/api/backtest` | `strategy`, `symbol`, `period` | 200 JSON | **400** JSON |
| GET | `/api/settings` | — | 200 JSON | **403** JSON (cross-origin) |
| POST | `/api/settings` | disabled on public dashboard | — | **403** JSON (disabled / cross-origin) |
| GET | `/api/notifications` | — | 200 JSON | **403** JSON (cross-origin) |
| POST | `/api/notifications` | disabled on public dashboard | — | **403** JSON (disabled / cross-origin) |
| GET | `/architecture` | — | 200 `text/html` | 404 |

### Static assets (`main.py::web_server`, the `files` dict)

| Path | File | Content type |
|---|---|---|
| `/` | `dashboard.html` | `text/html; charset=utf-8` |
| `/dashboard` | `dashboard.html` | `text/html; charset=utf-8` |
| `/login` | `login.html` | `text/html; charset=utf-8` |
| `/app.js` | `app.js` | `application/javascript` |
| `/styles.css` | `styles.css` | `text/css` |
| `/foundation.css` | `foundation.css` | `text/css` |
| `/appearance-overrides.css` | `appearance-overrides.css` | `text/css` |
| `/appearance.js` | `appearance.js` | `application/javascript` |
| `/dashboard-live-wiring.js` | `dashboard-live-wiring.js` | `application/javascript` |
| `/notifications.js` | `notifications.js` | `application/javascript` |
| `/admin.js` | `admin.js` | `application/javascript` |
| `/chart_pro.js` | `chart_pro.js` | `application/javascript` |
| `/vendor/openalgo-charts/<file>` | `static/vendor/openalgo-charts/*` | `application/javascript` (allowlisted filenames) |
| `/manifest.webmanifest` | `manifest.webmanifest` | `application/manifest+json` |
| `/sw.js` | `sw.js` | `application/javascript` |
| `/app-icon.svg` | `app-icon.svg` | `image/svg+xml` |

`manifest.webmanifest` + `sw.js` + `/app-icon.svg` make the dashboard installable
as a standalone phone app. The service worker caches **nothing**: the dashboard
is live paper-trading state and a cached shell would show stale signals.

> **Adding a UI asset means adding a route.** There is no directory listing and no
> catch-all static handler. A new file that is not in the `files` dict returns 404.
> A new UI therefore touches `main.py`. That is the one server change a UI
> rebuild is allowed to make.

**CSS load order is a contract** (as declared in `dashboard.html`, not the server):
`styles.css` → `foundation.css` → `appearance-overrides.css`. Later sheets win
at equal specificity. `styles.css` is the only sheet that declares contrast
tokens.

---

## 3. Error envelope

Three different shapes exist. Handle all of them.

```jsonc
// /api/health and /api/dashboard
{"ok": false, "status": "DEGRADED", "error": "<message>", "timestamp": "<iso>"}

// /api/diagnostics/sweep  — the only endpoint with error_type
{"ok": false, "error_type": "<ExceptionClass>", "error": "<message>"}

// /api/calendar, /api/news, /api/backtest
{"ok": false, "error": "<message>"}
```

`ok: true` is present on every success response. **A rebuild should branch on
`ok`, not on HTTP status alone** — `api/health` deliberately returns `503` with
a well-formed body so a monitor can read the reason.

---

## 4. `GET /ping`

The lightweight health endpoint. Render or an external uptime monitor can use it for liveness checks.

- **200** `text/plain`, body `pong`, `Cache-Control: no-store`.
- **Side effect:** updates the module-level `LAST_PING_AT`.
- **Explicitly does NOT** start a scan, touch the database, or mutate trading
  state. This endpoint remains read-only and lightweight.
- `/api/health` computes `keepalive` from this value: `OK` when the ping is
  ≤ 15 minutes old, `STALE` beyond that, `UNKNOWN` if never pinged.

---

## 5. `GET /api/health`

Liveness and keepalive facts only. It does not verify Supabase readiness or runtime leadership; it is cheap and safe to poll.

```jsonc
{
  "ok": true,
  "status": "ONLINE",              // or "DEGRADED" on 503
  "timestamp": "2026-10-01T09:30:00+05:30",
  "keepalive": "OK",               // "OK" | "STALE" | "UNKNOWN"
  "last_ping_at": "2026-10-01T09:20:00+05:30",  // null if never
  "keepalive_age_minutes": 10.0    // null if never
}
```

---


## 5a. Authentication endpoints

Accounts live in `data/multibot_auth.db` (SQLite). Passwords are hashed with scrypt
(`n=16384, r=8, p=1`) using a 16-byte per-user salt; the plaintext is never stored.
Sessions are 32-byte random tokens stored as SHA-256 digests with an expiry and a
revocation flag, so a stolen cookie can be killed server-side.

| Method | Path | Body | Success | Failure |
|---|---|---|---|---|
| POST | `/api/auth/login` | `{"username","password","remember"?}` | `200 {"ok":true,"user":{...}}` + `Set-Cookie: mb_session=…` | `401 INVALID_CREDENTIALS`, `403 CROSS_ORIGIN` |
| POST | `/api/auth/logout` | — | `200 {"ok":true}` + cookie cleared | — |
| GET | `/api/auth/me` | — | `200 {"ok":true,"user":{...}}` | `401 UNAUTHORIZED` |
| POST | `/api/auth/password` | `{"current_password","new_password"}` | `200 {"ok":true}` + new cookie | `401`, `403 INVALID_CREDENTIALS`, `400` |

Failed logins are rate limited to 6 attempts per 15 minutes per username+IP.
Changing a password revokes every other session for that account.
`POST /api/auth/password` is **owner-only**: a created account receives
`403 ADMIN_ONLY` before the body is read. There is no signup endpoint and no
self-service reset — the owner sets every password.

The owner also manages accounts from the Tools screen (`static/admin.js`).
Every route below is owner-only: a created account gets `403 ADMIN_ONLY`, and a
machine token (`X-Admin-Token` / `Bearer`) gets `401 UNAUTHORIZED`, so an
automated script can never mint an account. The last active admin can be neither
demoted, disabled nor deleted: with no signup and no email reset, that would lock
the operator out permanently. No response ever contains a password hash.

| Method | Path | Body | Success | Failure |
|---|---|---|---|---|
| GET | `/api/admin/users` | — | `200 {"ok":true,"users":[{"username","is_admin","is_active",…}]}` | `403 ADMIN_ONLY` |
| POST | `/api/admin/users` | `{"username","password","is_admin"?}` | `201` + the created user (`is_admin` defaults to `false`) | `400` invalid, `409 USERNAME_TAKEN` |
| PATCH | `/api/admin/users/<username>` | `{"is_active"?, "is_admin"?}` | `200` + the user | `400 LAST_ADMIN`, `404 NOT_FOUND` |
| DELETE | `/api/admin/users/<username>` | — | `200 {"ok":true}` | `400 SELF_DELETE` / `LAST_ADMIN`, `404` |
| POST | `/api/admin/users/<username>/password` | `{"password"}` | `200 {"ok":true}`, target sessions revoked | `400` short password, `404` |

The same administration is available from the command line:

```bash
python -m multibot_auth create <user> [--password ...] [--no-admin]
python -m multibot_auth set-password <user> [--password ...]
python -m multibot_auth list | disable <user> | enable <user> | delete <user>
python -m multibot_auth set-admin <user> true|false | rename <old> <new>
```

Setting `MULTIBOT_OWNER_USER` and `MULTIBOT_OWNER_PASSWORD` creates the first operator
automatically on boot **only when no account exists**.

## 6. `GET /api/dashboard`

**The entire UI.** One request drives all five pages. The client polls this
every `CONFIG.refreshMs` (30 000 ms) using `ETag` / `If-None-Match` conditional
requests (the server returns `304 Not Modified` with an empty body when unchanged,
backed by a 35s server-side snapshot cache).

Built by `dashboard.py::build_dashboard_snapshot()`.

```jsonc
{
  "ok": true,
  "version": "3.5.0",
  "generated_at": "2026-10-01T09:30:00+05:30",
  "whats_new": ["…"],                       // config.WHAT_IS_NEW → release_notes

  // ── Locked operating rules, echoed so the UI never hardcodes them ──────
  "system": {
    "status": "ONLINE",
    "mode": "PAPER",                       // always "PAPER"
    "timezone": "Asia/Kolkata",
    "provider": "YAHOO",
    "freshness_hours": 1,
    "leverage": 1.0
  },
  "rules": {
    "account_size_inr": 100000,
    "risk_per_trade_inr": 2000,
    "account_trade_limits": { "<account>": <int> }
  },

  // ── Asset universe ─────────────────────────────────────────────────────
  "universe": {
    "count": 25,
    "symbols": ["RELIANCE.NS", "…"],
    "asset_metadata": [{
      "symbol": "RELIANCE.NS",
      "label": "Reliance Industries",
      "ticker": "RELIANCE.NS",             // Yahoo ticker — may differ from symbol
      "market": "NSE",
      "asset_type": "EQUITY",
      "group": "…",
      "sweep_timeframe": "15"               // minutes; null where not swept
    }]
  },

  // ── Backtestable assets (different, smaller set than the universe) ─────
  "backtest_assets": [
    {"key": "RELIANCE.NS", "ticker": "…", "label": "…", "group": "…"}
  ],

  // ── Registered strategies, straight from the live registry ─────────────
  "strategies": [{
    "id": "adaptive_trend",
    "name": "Trend Pulse",
    "version": "1.0.0",
    "description": "…",
    "assets": ["…"],
    "timeframes": ["1d"],
    "schedule": "completed_candle",
    "account": "macro",
    "capabilities": ["signal", "fixed_sl", "fixed_tp", "backtest"],
    "parameters": { "<key>": {"type": "…", "default": …, "min": …, "max": …,
                              "options": [...], "editable": …} }
  }],

  "accounts": {
    "count": 5,
    "names": ["macro", "nifty", "nifty_5m", "ny_session", "sweep_4h"],
    "data": [{
      "name": "macro",
      "starting_balance": 100000.0,
      "balance": 100000.0,
      "planned_risk_used": 0.0,
      "daily_trade_limit": 20,
      "max_daily_planned_risk": 40000.0,
      "trades_today": 0,
      "remaining_trades": 20,
      "remaining_planned_risk": 40000.0
    }]
  },

  "signals": [ /* see §7 */ ],
  "trades":   [ /* see §8 */ ],

  // ── Live scan state ────────────────────────────────────────────────────
  "scan": {
    "status": "OK",              // "NOT_RUN" | "OK" | "PARTIAL" | "ERROR" | …
    "at": "2026-10-01T09:29:00+05:30",
    "checked": 25,
    "directional": 4,
    "sent": 1,
    "errors": 0,
    "strategies": { "<strategy_id>": { /* per-strategy row */ } },
    // Open scan-error incidents (durable alert dedup; {} when healthy).
    // Keys are strategy ids; rows carry no secrets.
    "error_alerts": {
      "sweep_v2": {
        "fingerprint": "MARKET_DATA_ERROR@BTC-USD",
        "first_sent_at": "2026-10-01T22:37:01+05:30",
        "last_sent_at": "2026-10-01T23:37:01+05:30",
        "suppressed": 12,          // repeats silenced since the last send
        "updated_at": "2026-10-01T23:37:01+05:30"
      }
    }
  },

  // ── Durable scan history (History → Scan History) ──────────────────────
  "scan_history": [{
    "id": "…", "strategy_id": "…",
    "started_at": "…", "finished_at": "…",
    "status": "OK",
    "payload": {"checked": 25, "directional": 4, "sent": 1, "errors": 0}
  }],

  "health": {
    "database": "SUPABASE_POSTGRES", // or "LOCAL_SQLITE" in local dev
    "provider": "YAHOO",
    "telegram": "CONFIGURED",
    "telegram_failed_deliveries": 0,
    "open_trades": 0,
    "signal_lifecycle": "ENABLED",
    "degraded_sections": []
  },

  // ── Precomputed counts — use these, do not recount client-side ─────────
  "counts": {
    "signals": 12, "directional_signals": 4,
    "fresh_directional": 3, "stale_directional": 1,
    "trades": 2, "open_trades": 1, "closed_trades": 1
  },
  "signal_summary": {
    "total_directional": 4,
    "fresh": 3,
    "stale": 1,
    "delivery": {"SENT": 1, "NOT_SENT": 3},   // counts keyed by delivery status
    "latest": { /* the newest directional signal, or null */ }
  }
}
```

### Limits the client must respect
- `signals` is capped at **150** rows (`DB.load_signal_history(150)`).
- `scan_history` is capped at **30** rows (`DB.load_scan_runs(30)`).
- `trades` is **uncapped**.

### Derived-by-backend, not by the client
`directional` = `signal`/`direction` ∈ `{BUY, SELL}`.
`fresh_directional` = directional **and** `freshness == "FRESH"`.
`stale_directional` = directional **and** `freshness == "STALE"`.
The server does this so every page agrees. Recomputing it client-side is a bug.

---

## 7. Signal object

Produced by `signal_lifecycle.dashboard_signal()`. It is the **stored event row
plus eleven computed fields**. Stored fields are passed through unchanged.

### Stored fields (from `signal_events`)
`signal_id`, `signal_key`, `strategy`, `strategy_version`, `version`, `symbol`,
`direction`, `signal`, `timestamp`, `timeframe`, `reason`, `pipeline_status`,
`metadata`, `created_at`, `updated_at`.

> `signal` is an **alias of `direction`**. `strategy_version` is an alias of
> `version`. Both exist for backward compatibility; read either.

### Computed fields — the contract
| Field | Type | Meaning |
|---|---|---|
| `entry` | number \| null | Promoted from `metadata.entry` if the column is null |
| `stop_loss` | number \| null | same promotion from `metadata.stop_loss` |
| `take_profit` | number \| null | same promotion from `metadata.take_profit` |
| `freshness` | `"FRESH"` \| `"STALE"` \| … | From `signal_gate.signal_status` |
| `age_minutes` | int | `max(0, age_hours * 60)` |
| `send_count` | int | **0, 1 or 2. 2 is the hard cap.** |
| `first_sent_at` | string \| null | |
| `last_sent_at` | string \| null | |
| `delivery` | object \| null | Latest delivery row, or null if never attempted |
| `has_trade_levels` | bool | `entry`, `stop_loss`, `take_profit` **all** non-null |
| `actionable` | bool | See below |

```jsonc
// delivery, when present
{"status": "SENT", "attempted_at": "…", "error": null, "message_type": "…"}
```

### `actionable` — the single most important derived flag
```python
has_trade_levels and freshness == "FRESH"
and pipeline_status not in {STALE, ERROR, NO_TRADE_PLAN, ACCOUNT_LIMIT, DUPLICATE_LIMIT}
```
A signal can be directional and fresh and still not be actionable. The UI must
read `actionable`, never infer it.

### Degradation rule (deliberate)
A malformed historical row **never** fails the endpoint. It degrades to
`freshness: "STALE"`, `age_minutes: 0` and logs a warning. The dashboard must
tolerate individual bad rows.

---

## 8. Trade object

```jsonc
{
  "id": "…",
  "status": "OPEN",                    // "OPEN" | "CLOSED"
  "symbol": "…", "label": "…",
  "market": "NSE", "asset_type": "EQUITY", "group": "…",
  "account": "macro",
  "strategy": "…", "strategy_version": "…",
  "type": "BUY",                       // the plan side
  "entry": 0.0, "sl": 0.0, "tp": 0.0, "qty": 0.0,
  "planned_risk": 2000.0,
  "signal_ts": "…", "opened_at": "…",
  "exit_price": null, "exit_timestamp": null, "closed_at": null,
  "pnl": null,                         // null while OPEN
  "result": null, "exit_reason": null,
  "plan": {                            // nested, denormalised plan
    "strategy": "…", "strategy_version": "…", "side": "BUY",
    "signal_timestamp": "…", "timeframe": "1h",
    "entry": 0.0, "stop_loss": 0.0, "take_profit": 0.0,
    "risk_per_unit": 0.0, "trailing_policy": "…"
  }
}
```

`type` and `plan.side` are the same value. `pnl`, `result` and `exit_price` are
`null` until the trade closes — **this is how the UI distinguishes open from
closed without relying on `status` alone.**

---

## 9. `GET /api/calendar` (and `/api/news`)

| Param | Format | Default |
|---|---|---|
| `date` | `YYYY-MM-DD` | today (IST) |
| `impact` | comma-separated, title-case: `All`, `High`, `Medium`, `Low`, `Holiday` | `All` |
| `refresh` | `1` forces a re-fetch; anything else uses cache | off |

Returns `NEWS.get(target_date=…, impacts=…, force=…)` — parsed Forex Factory
calendar events. `impacts` containing `All` collapses to `{"All"}`.

Verified top-level shape (v3.3.0, live):
```jsonc
{
  "cache_policy": { … },     // freshness/cache metadata
  "calendar_url": "https://www.forexfactory.com/calendar",
  "counts": { … },           // impact tallies used by the summary tiles
  "date": "2026-10-01",
  "days": [ … ],             // per-date groups, each expandable in the UI
  "fetched_at": "…"
}
```
The dashboard's four impact tiles (`impactCountall` / `high` / `medium` / `other`)
read `counts`; the date list reads `days`. Keep that mapping — the ids are part
of the client contract even though the shape is upstream-defined.

> **Upstream dependency.** This endpoint scrapes an external site with
> BeautifulSoup. Its shape can change without notice and it can fail. The UI
> must render an error state here, not a blank page. It is the one endpoint
> that is allowed to be unavailable while the bot is healthy.

---

## 10. `GET /api/backtest`

| Param | Default | Notes |
|---|---|---|
| `strategy` | first registered strategy id | must exist in the registry |
| `symbol` | first of `LIVE_SYMBOLS` | must be in that strategy's `manifest.assets`, else **400** |
| `period` | `30d` | Yahoo range string |

```jsonc
{
  "ok": true,
  "strategy": "Engulf 66 SMA",
  "strategy_id": "engulfing_66_sma",
  "strategy_version": "1.0.2",
  "symbol": "RELIANCE.NS",
  "asset": {"ticker": "…", "label": "…", "group": "…"},
  "period": "30d",                   // provider lookback; may include warm-up history
  "requested_period": "30d",
  "data_interval": "1h",
  "data_start": "…", "data_end": "…",
  "backtest_start": "…",              // first eligible execution candle; warm-up excluded
  "warmup_candles": 78,
  "execution_assumptions": {
    "entry": "next_candle_open",
    "gap_fills": "next_available_open",
    "same_candle_stop_target": "stop_loss_first",
    "fees_included": false,
    "slippage_included": false,
    "open_positions_at_end": "marked_to_last_close",
    "fx_conversion": "HISTORICAL_USDJPY_TO_INR"
  },
  "parameters": { … },
  "candle_count": 480,
  "buy_signals": 9, "sell_signals": 6,
  "trades_taken": 4,
  "planned_risk": 8000.0,             // sum of actual per-trade risk in INR
  "signals_evaluated": 480,
  "signal_reason_counts": {"NO_APPROVED_SETUP": 450, "BULLISH_ENGULFING_AT_66_SMA": 9, "…": 21},
  "strategy_filter_diagnostics": {
    "bullish_engulf": {"passed": 40, "failed": 440},
    "near_ma": {"passed": 90, "failed": 390},
    "up_trend": {"passed": 200, "failed": 280},
    "min_body_ok": {"passed": 100, "failed": 380}
  },
  "execution_diagnostics": {
    "blocked_open_position": 3,
    "blocked_daily_limit": 0,
    "blocked_asset_daily_limit": 0,
    "invalid_signal_levels": 0,
    "entry_gap_skips": 1,
    "sizing_rejections": 0,
    "max_trades_per_asset_per_day": 10
  },
  "equity_curve": [{"timestamp": "…", "equity": 100000.0}, …], // realised at exits
  "metrics": {
    "return_pct": 0.0, "max_drawdown_pct": 0.0,
    "sharpe": 0.0, "sortino": 0.0,
    "win_rate_pct": 0.0, "profit_factor": 0.0,
    "number_of_trades": 0, "average_trade": 0.0,
    "max_losing_streak": 0, "exposure_pct": 0.0,
    "risk_adjusted_performance": 0.0,
    "rating": 0, "rating_label": "…", "breakdown": { … }
  },
  "daily": [{"date": "2026-09-01", "buy": 1, "sell": 0, "total": 1}],
  "signals": [ /* directional only, last 200 */ ],
  "trades":  [ /* last 200: timestamp (entry), exit_timestamp, exit_reason, direction,
                    entry, exit, pnl, bars_held, account, risk_inr */ ],
  "generated_at": "…"
}
```

The equity curve is **always at least one point** (the starting portfolio
capital), even when zero trades occur. It begins at `backtest_start` and
adds realised P&L at each exit timestamp. Extra provider candles used to warm up
indicators are not included in the trade window. A missing or materially short
requested history returns **400** rather than silently reporting a partial
backtest.

Execution is causal: the signal uses the previous completed candle and enters
at the next candle open. A stop/target gap is filled at the next available open;
if both intrabar levels are touched and OHLC cannot establish order, the stop
is assumed first. Fees and slippage are not modelled and are explicitly marked
as excluded. Sharpe and Sortino use daily mark-to-market portfolio returns
(365 observations per year for crypto, 252 for other asset classes), not
per-trade returns. Maximum drawdown also includes unrealised P&L at candle
closes while positions remain open. JPY-quoted instruments use a historical
USD/JPY series to convert JPY P&L into INR; USD-quoted instruments continue to
use the configured USD/INR conversion.
Account routing and daily trade caps are resolved at each historical execution
timestamp, so repeated runs do not depend on the wall-clock time of the request.
The reason-count and execution-diagnostic maps distinguish a strategy that rarely emits signals from one whose signals are rejected by overlapping positions, daily limits, invalid levels, or entry gaps. Use these backend fields to diagnose a low trade count rather than assuming the strategy generated only that many opportunities.

`rating`, `rating_label` and `breakdown` are display-only; the UI shows
`rating_label` and omits the other two from the metrics grid.

---

## 11. `GET /api/diagnostics/sweep`

Runs the real Sweep V2 path (fetch → `prepare_candles` → signal) **without
dispatching or sending**.

| Param | Default |
|---|---|
| `period` | `30d` |

```jsonc
{
  "ok": true,
  "strategy": {"id": "sweep_v2", "name": "…", "version": "…"},
  "generated_at": "…",
  "period": "30d",
  "totals": {"assets": 25, "ok": 0, "errors": 0, "directional": 0,
             "reasons": {"MARKET_DATA_ERROR": 1}},
  "assets": [{
    "symbol": "…", "label": "…", "market": "…", "timeframe": "…",
    "raw_candles": 480, "prepared_candles": 60,
    "direction": null,                 // null when non-directional
    "reason": "MARKET_DATA_ERROR",     // gate reason when it did not signal
    // Present only when the provider sent invalid OHLC rows: they were
    // quarantined (dropped, never repaired) while building sweep candles.
    "quarantined": {
      "symbol": "BTC-USD", "raw_rows": 480, "valid_rows": 479,
      "dropped_rows": 1, "invalid_cells": 1,
      "issues": [{"field": "close", "candle": "2026-10-06 19:30:00+05:30",
                  "raw_value": "nan", "kind": "nan"}],
      "updated_at": "…"
    },
    // Present only on status=ERROR: the full internal capture
    // (strategy, asset, Yahoo symbol, interval, period, failing field/timestamp,
    //  raw value, fresh-vs-cache + age, scan timestamp). Never any secret.
    "diagnostics": { "strategy": "sweep_v2", "symbol": "BTC-USD",
                     "failing_field": "close", "value_kind": "nan",
                     "data_source": "fresh", "cache_age_seconds": 0,
                     "scan_timestamp": "…", "error": "…" }
  }]
}
```

`reason` values include `MARKET_DATA_ERROR` and the `signal_gate` reasons.
A `status: "ERROR"` row also carries `error_type`, `error` and `diagnostics`.

---

## 11a. `/api/settings` — accounts, assets and routing

These values decide which account takes a trade and on how much capital.

**Protection** (shared with `/api/notifications`, see the Auth row in §1):
cross-origin requests are rejected with **403** `{"code":"CROSS_ORIGIN"}`;
all non-GET requests are currently rejected with **403 Forbidden**
(`"Settings editing is disabled on this public dashboard."`).

`GET` returns the live document plus the compiled-in defaults:

```jsonc
{
  "ok": true,
  "settings": {
    "accounts": [{"name": "macro", "starting_balance": 100000,
                  "daily_trade_limit": 20, "risk_per_trade": 2000}],
    "assets":   [{"symbol": "TATAMOTORS", "label": "Tata Motors",
                  "yahoo_symbol": "TATAMOTORS.NS", "market": "NSE",
                  "asset_type": "equity", "group": "NSE Stocks", "currency": "INR",
                  "sweep_timeframe": "4H", "strategies": ["engulfing_66_sma"]}],
    "session":  {"timezone": "America/New_York", "start_hour": 8, "end_hour": 17},
    "rules":    [{"account": "macro", "strategies": ["adaptive_trend", "engulfing_66_sma"],
                  "asset_groups": ["Global Markets"], "in_ny_session": false}],
    "options":  {"account_groups": ["NSE Stocks", "NSE Indices", "Global Markets"],
                 "strategies": ["adaptive_trend", "engulfing_66_sma", "engulfing_66_sma_5m", "sweep_v2"],
                 "strategy_names": {"sweep_v2": "Sweep 4H"},
                 "asset_types": ["equity", "index", "commodity", "crypto", "forex"],
                 "currencies": ["INR", "USD"],
                 "limits": {"min_size": 1000, "max_size": 100000000,
                            "min_trade_limit": 1, "max_trade_limit": 500,
                            "min_risk": 100, "max_risk": 500000}}
  },
  "defaults": { /* same shape */ }
}
```

`POST` takes `{"settings": { /* same shape, minus `options` */ }}`, or
`{"settings": {"action": "reset"}}` to go back to `config.py`.

```jsonc
// 200 OK
{"ok": true, "settings": { /* applied */ }, "message": "Settings saved and applied to the running bot."}

// 400 Bad Request — nothing was applied
{"ok": false, "error": "Session start hour must be earlier than the end hour",
 "settings": { /* the configuration still in force */ }}
```

**What an operator may change.** The five built-in accounts (`macro`, `nifty`, `nifty_5m`,
`ny_session`, `sweep_4h`) and the 25 shipped assets are the shipped contract:
they keep their values and cannot be deleted. Everything else is free — add an
account with its own capital, daily limit and risk; add an asset to an
*existing* account group; retime the New York window; reorder routing.

**Refusals** are written to be shown verbatim in the UI. They cover: an unknown
account, strategy or asset group; duplicate names; an empty selection; a start
hour not earlier than the end hour; not exactly one rule per account; an
uncovered asset group; an account no signal could ever reach; and an account
whose daily risk budget does not fit inside its own starting balance.

Sweep timeframe and currency are **derived from the asset's group**, not taken
from the client, because the sweep engine needs a closed candle at that
resolution.

`GET /api/dashboard` echoes the same table under `rules.account_routing`,
`rules.new_york_session` and `rules.accounts`.

---

## 11b. `/api/notifications` — delivery channels

Cross-origin requests get **403** `CROSS_ORIGIN`. `GET` requires any signed-in
account; `POST` is owner-only (`403 ADMIN_ONLY` for a created account, **401** for a
machine token). Each channel is one recipient with its own chat id — the service no
longer sends every Telegram channel to `TELEGRAM_CHAT_ID`.

Telegram used to be the only transport, inlined in `notification_service.py`.
It is now one of four channel types in `channels.py`, each with a target and an
event subscription. See `docs/NOTIFICATIONS.md` for the operator guide.

`GET` returns the saved channels with every webhook address and auth secret
**redacted** — the dashboard is unauthenticated and a Discord/Slack webhook URL
is itself a credential:

```jsonc
{
  "ok": true,
  "channels": [
    {"id": "telegram", "type": "telegram", "label": "Telegram",
     "target": "-1001234567890", "enabled": true,
     "events": ["SIGNAL", "TRADE_CLOSED", "STALE", "SCAN", "ERROR", "SUMMARY"],
     "strategies": ["*"],
     "secret": "", "has_secret": false},
    {"id": "ops", "type": "webhook", "label": "Ops",
     "target": "", "enabled": true, "events": ["ERROR"],
     "strategies": ["sweep_v2", "engulfing_66_sma"],
     "secret": "", "has_secret": false, "has_target": true}
  ],
  "options": {
    "types": ["telegram", "discord", "slack", "webhook"],
    "events": ["SIGNAL", "TRADE_CLOSED", "REMINDER", "STALE", "SCAN", "ERROR", "SUMMARY"],
    "strategies": [{"id": "adaptive_trend", "label": "Adaptive Trend"}, …],
    "telegram_configured": true
  }
}
```

| Type | Target | Body sent |
|---|---|---|
| `telegram` | chat id (bot token comes from `TELEGRAM_BOT_TOKEN`) | `sendMessage`, Markdown |
| `discord` | webhook URL | `{"content": text}` |
| `slack` | webhook URL | `{"text": text}` |
| `webhook` | http(s) URL | `{"title", "event", "message_type", "text"}` |

`POST` takes `{"channels": [ /* same shape */ ]}`, or `{"action": "reset"}` to
go back to the environment default (a Telegram channel if `TELEGRAM_CHAT_ID` is
set, otherwise none).

```jsonc
// 200 OK
{"ok": true, "message": "Notification channels saved.", "channels": [...], "options": {...}}

// 400 Bad Request — nothing was written
{"ok": false, "error": "Channel ops: a webhook target must be an http(s) URL",
 "channels": [ /* the channels still in force */ ], "options": {...}}
```

Recipients are filtered by **strategy** as well as by event. `strategies` accepts the
ids in `channels.STRATEGY_IDS` (`adaptive_trend`, `engulfing_66_sma`,
`engulfing_66_sma_5m`, `orb_ema_fno`, `sweep_v2`); an omitted field, an empty list or
`"*"` means every strategy, so one recipient can be limited to Sweep + Engulfing 66
while another receives everything. Display names resolve to the same id, because a
closed trade carries the strategy's name while a signal carries its id. A message
with no strategy (balance, daily summary, engine error) reaches every recipient
subscribed to that event.

**Telegram recipients are added by chat id**, or discovered by having the person
message the bot and then calling `POST /api/telegram/discover
{"action":"getUpdates"}` (owner-only), which returns the chats seen by the bot and
flags the ones already added. Chats are remembered the first time they speak to the
bot (the command poller consumes each update, so getUpdates alone would stop listing
them), and the list survives a restart in `telegram_chats.json`. The Bot API cannot
resolve a phone number, so there is no "add by mobile number" option.

**A blank target or secret means "keep what is stored"**, because the read path
cannot return one. Removing a channel is the only way to erase an address;
typing a new one is the only way to change it.

**Delivery.** `NotificationService.deliver()` records a `PENDING` row, sends, and
records `SENT`/`FAILED` per channel, then retries a `FAILED` channel on its own
exponential backoff — a fan-out never re-sends the copy a healthy channel already
accepted. `deliver()` returns True when *any* channel accepted the message, so one
transport being down never hides a copy the operator did receive.

Events with no `signal_events` row — `SCAN`, `ERROR` and `SUMMARY` — are sent with
`audit=False`, because `signal_deliveries.signal_id` is a foreign key into that
table in the same database.

---

## 12. Client contract

From `app.js` / `dashboard-live-wiring.js`. A rebuild must preserve these.

```js
const CONFIG = {
  apiUrl: window.DASHBOARD_API_URL || "/api/dashboard",  // overridable
  timezone: "Asia/Kolkata",
  refreshMs: 30000
};
```

### Rendering helpers that carry contract, not taste
| Helper | Contract |
|---|---|
| `escapeHtml(v)` | Escapes `& < > " '`. **Every** interpolated value must pass through it. |
| `inr(v)` | `₹` + `en-IN`, 0–2 fraction digits. Non-finite → `—`. |
| `number(v, d)` | `en-IN`, fixed decimals. Non-finite → `—`. |
| `timestamp(v)` | IST, `en-IN`, `hour12: false`. Invalid → `—`. |
| `dateKey(v)` | `YYYY-MM-DD` in IST via `en-CA` (used for grouping). |
| `dateLabel(v)` | Parses `${key}T00:00:00` as **local**, not IST — deliberate, so the day label never shifts. |

**The `—` em-dash convention is load-bearing.** `null`, `undefined` and
non-finite all render `—`, never `0`, `NaN` or an empty cell. An empty state
must have real explanatory copy, not a blank.

### Five pages
`#page-overview` · `#page-signals` · `#page-history` · `#page-calendar` ·
`#page-tools`. Exactly one is displayed at a time; hidden pages are
`display:none`, so **exactly one `<h1>` is in the accessibility tree**.

### Data attributes the wiring depends on
`data-page`, `data-page-link`, `data-expand` (signal card body),
`data-signal-date`, `data-history-date` + `data-history-kind`
(`"open"` | `"scan"`), `data-calendar-date-group`, `data-tool-key`,
`data-trade-index`, and the appearance hooks `data-style-choice`,
`data-theme-choice`, `data-accent-choice`, plus `data-style`, `data-theme`,
`data-accent` on `<html>`. See `THEME_SYSTEM.md`.

---

## 13. Versioning rule

`version` appears in `/api/health` and `/api/dashboard` and always equals
`release_notes.APP_VERSION`. **The UI must render the value it receives**, never
a hardcoded or build-time version — `tests/test_version_consistency.py` and
`tools/check_release_docs.py` enforce that one string across 5 files.

## 14. Compatibility rule for a rebuild

Adding a field is safe. Removing or renaming one, changing a unit, flipping a
`null` into a default, or changing a status string is a **breaking** change.

Because the dashboard is the only consumer and the payloads are produced by
`default=str`, a rebuild should treat every value as "possibly stringified,
possibly null" and re-verify against a live instance before shipping.

## 15. Runtime ownership and data-fetch boundaries

Only the process holding the Supabase runtime lease may run scanner, monitor,
Telegram polling, or endpoints that can fetch upstream market/calendar data.
Standby processes return **503** from upstream-fetch routes when they are not
the active leader.

The dashboard database field is `SUPABASE_POSTGRES` in production and
`LOCAL_SQLITE` in local development. `/api/health` is intentionally a
liveness/keepalive endpoint, not a database-readiness probe.

- `/lightweight-charts.js`: Local bundled TradingView Lightweight Charts v4.2.0 static script.
- `static/dashboard.html`
- `static/login.html`
- `static/app.js`
- `static/lightweight-charts.js`
- `static/styles.css`
- `static/appearance.js`
- `static/dashboard-live-wiring.js`
- `static/appearance-overrides.css`
- `static/foundation.css`
- `static/notifications.js`
- `static/manifest.webmanifest`
- `static/sw.js`
- `static/app-icon.svg`
- `/chart_terminal.js`: NSE spot & option contract chart workstation with cursor pagination, replay, and local drawings.
- `static/chart_terminal.js`
- `GET /api/chart/candles`: Same-origin read-only NSE `09:15-15:29 IST`-aligned spot & option
  contract candles. Parameters: `symbol` (NIFTY/BANKNIFTY/SENSEX), `instrument_type`
  (`spot`|`option`), `tf` (`1m`..`1w`), `limit <= 1000`, and exactly one optional cursor —
  `before_ts` (older bars, the default view), `after_ts` (newer bars, used by bar replay) or
  `date=YYYY-MM-DD` (end the window at that trading day, for "jump to date"). Sending
  `before_ts` and `after_ts` together is a **400**, not a merge. The response carries
  `direction`, `next_cursor`, `next_cursor_after`, `has_more`, `has_more_after`,
  `anchor_date`, `dedup_audit` and `provenance`. Option charts also require `expiry`,
  `strike` and `option_type`; a contract that is not in the dataset raises **404**.
  The legacy Builder/Backtest panels (`static/chart_terminal.js`) still read this endpoint.
  No broker, market-data API or web socket is involved.
- `GET /api/chart/assets`: Same-origin read-only catalogue of **every stored asset** —
  the CSV candle store (`data/candles/<SYMBOL>__<tf>.csv`: NSE equities, forex, crypto,
  commodities, Yahoo indices) and the 1-minute Parquet index store
  (`data/fno/index/<SYMBOL>.parquet`), plus each index's stored option expiries. Each
  asset reports the intervals it can serve (`1m`..`1w`), its source (`csv`/`parquet`) and
  its native timeframe. The response repeats the dataset provenance
  (`CC-BY-NC-4.0`, `NON_COMMERCIAL_RESTRICTED`).
- `GET /api/chart/bars`: Same-origin read-only bars for one stored asset.
  Parameters: `symbol`, `exchange` (`NSE`|`IDX`|`FX`|`CRYPTO`|`COMMODITY`|`YF`|`NFO`),
  `interval` (`1m`,`3m`,`5m`,`15m`,`30m`,`1h`,`4h`,`1d`,`1w` or the engine codes `D`/`W`),
  optional `from`/`to` (UTC seconds) and `countback`. Bars are returned **ascending** as
  `{time, open, high, low, close, volume, oi?}`. Every bar goes through the same
  `KEEP_HIGHEST_VOLUME_THEN_OI_THEN_CLOSE` dedupe that the NSE engine uses, then is
  bucketed to the requested interval; intraday bars for `NSE`/`IDX`/`NFO` are restricted
  to `09:15-15:29 IST`. An interval finer than the stored file, an unknown interval or a
  malformed cursor is **400** `BAD_CHART_REQUEST`; an asset or contract that is not in the
  dataset is **404** `CHART_ASSET_NOT_FOUND`; a Parquet/CSV read failure is **500**
  `CHART_DATA_ERROR`. Nothing is synthesised: a request the dataset cannot answer fails.
- `GET /api/chart/search?q=`: Symbol lookup over every stored asset plus option contracts
  for the three nearest stored expiries, as `{symbol, exchange, name, kind}`.
- `GET /api/chart/strikes?symbol=&expiry=`: Strikes physically present in one stored
  option expiry file.
- `GET /vendor/openalgo-charts/<file>`: The vendored **openalgo-charts 2.7.5** engine
  (Apache-2.0, unmodified `dist/*.standalone.js`, `LICENSE` and `NOTICE` kept beside it).
  Filenames are allowlisted, so the route cannot walk outside
  `static/vendor/openalgo-charts/`; unknown names return **404**.
- The **Chart** tab (`/dashboard#chart`, `static/chart_pro.js`) boots that engine with a
  `DataFeed` that calls `/api/chart/bars` and `/api/chart/search` only. It ships the
  engine's own toolbar, 113 built-in indicators, 90 drawing tools, chart types,
  settings, layouts, alerts, symbol search, export and `ReplayController` bar replay, and
  adds an instrument bar for options plus a Python-strategy overlay (`POST /api/pylab/run`
  → trade markers, metrics and a trade table on the same chart). No broker, market-data
  API or web socket is involved.
- `GET /api/fno/data-audit`: Same-origin read-only DuckDB/Parquet dataset provenance (`CC-BY-NC-4.0`, `NON_COMMERCIAL_RESTRICTED`), coverage, and quality audit.
- `GET /api/fno/contracts`: Same-origin read-only expiry manifest lookup by symbol.
- `POST /api/fno/jobs`, `GET /api/fno/jobs/<id>` & `DELETE /api/fno/jobs/<id>`: Authenticated (`ADMIN_API_TOKEN` **or** a per-account token from `MULTIBOT_API_TOKENS`), bounded background F&O backtest job submission, status polling and cancellation. Jobs are owned by the submitting account (`owner_account_id`); cross-account reads and cancellations return `403 FORBIDDEN`, unknown jobs return `404`. `DELETE` on a terminal job returns its actual status with `cancelled: false`.
- `GET /api/builder/templates`: Same-origin read-only strategy-builder metadata (prebuilt + saved strategies, dataset coverage).
- `POST /api/builder/run` & `POST /api/builder/save`: Admin-guarded (`ADMIN_API_TOKEN`). Futures requests fail closed with `422 DATA_UNAVAILABLE` because no dated futures dataset is present.
- NSE backtest results include:
  - `reconciliation` — `trade_net_pnl`, `settlement_net_pnl`, `combined_net_pnl`, `metrics_net_pnl`, `capital_delta`, `unsettled_legs`, `reconciles`.
  - `unsettled_legs` — legs whose settlement could not be resolved (never silently dropped).
  - `settlement_disclosure` — `settlement_rule` (`LAST_REGULAR_SESSION_BAR_CLOSE`), `is_proxy: true`, `official_exchange_settlement_available: false`, `settled_legs`, `settlement_failures`, `fallback_legs`, `override_parameter`, `note`, `fallback_note`.
  - Per-settlement records — `settlement_rule`, `settlement_is_proxy`, `settlement_ts`, `settlement_bar_epoch`, `settlement_bar_hm`, `settlement_is_session_close_bar`, `settlement_fallback_used`, `settlement_duplicate_rows_removed`.
  - `metrics` — trade-level (`wins`, `losses`, `win_rate`, `expectancy_inr`, `avg_win_inr`, `avg_loss_inr`, `profit_factor`) and day-level (`day_win_rate_pct`, `expectancy_per_day_inr`, `avg_day_win_inr`, `avg_day_loss_inr`) conventions reported separately, plus `settled_legs` and `settlement_failures`.
- `docs/NSE_DATA_TIME_CONTRACT.md`: Authoritative NSE Parquet timestamp normalization (`TZ_AWARE` -> UTC epoch internally, `Asia/Kolkata` display, `09:15-15:29 IST` regular session, `422` on ambiguous/invalid timestamps).
