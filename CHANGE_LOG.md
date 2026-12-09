## 2026-12-09 (Session 10) — Chart tab rebuilt on the full OpenAlgo chart engine, all stored assets

- Vendored `openalgo-charts@2.7.5` (Apache-2.0, unmodified classic-script builds) under
  `static/vendor/openalgo-charts/` with its `LICENSE` and `NOTICE`, served by an
  allowlisted `/vendor/openalgo-charts/<file>` route. The Chart tab now runs the same
  engine OpenAlgo's own terminal runs: 13 chart types, 113 built-in indicators, 90
  drawing tools, panes, settings, alerts, layouts, symbol search, export and
  `ReplayController` bar replay.
- New `nse_data/chart_feed.py`: one bar contract for **every stored asset** — the 25
  CSV candle symbols (NSE equities, forex, crypto, commodities, Yahoo indices, 5m/30m/1h/1d)
  and the three 1-minute Parquet indices with their option expiries. Bars are
  deduplicated with `KEEP_HIGHEST_VOLUME_THEN_OI_THEN_CLOSE`, session-filtered to
  `09:15-15:29 IST` for NSE/IDX/NFO, and bucketed to `1m`..`1w`. A finer interval than the
  stored file, an unknown interval, an unknown asset or a missing expiry fails explicitly
  (400/404) instead of being filled from another source.
- New routes: `/api/chart/assets`, `/api/chart/bars`, `/api/chart/search`,
  `/api/chart/strikes`. All authenticated and same-origin; anonymous calls are 401.
- Chart tab: instrument bar (grouped asset picker, option expiry/strike/CE-PE), replay
  transport, and a Python-strategy panel that plots the run's trades as buy/sell markers
  with P&L, metrics, an equity sparkline and the trade table. The Python runner stays
  behind `ENABLE_PY_SANDBOX`; when it is off the panel says so instead of failing silently.
- Fixed: daily/weekly CSV bars (stamped 05:30 IST in the stored files) were dropped by the
  intraday session clock filter; the clock filter now applies to intraday intervals only.
- Tests: `tests/test_chart_feed.py` (10 hermetic tests over fixture Parquet/CSV),
  dashboard-UI contract updated for the new tab. Asset token `3.6.0.20261209.4`.

## 2026-12-09 (Session 9) — Chart Tab with Bar Replay on the Stored Parquet Dataset

### Summary
- **New `Chart` tab** (`#page-chart`, nav slot 7) hosting the existing lightweight-charts
  engine at full height, with a symbol selector (NIFTY/BANKNIFTY/SENSEX), timeframe chips
  (`1m`..`1w`), spot/option instrument switch, strike step per index, EMA20/SMA50/BB,
  H-Line drawings, and persistent chart state across tab switches.
- **Date jump and forward paging.** `GET /api/chart/candles` gained `date=YYYY-MM-DD`
  (end the window at a trading day) and `after_ts` (page forward for replay). `before_ts`
  and `after_ts` are mutually exclusive — a request with both is a 400. `query_chart_candles`
  now returns `direction`, `next_cursor_after`, `has_more_after` and `anchor_date`.
- **Bar replay finished.** Play/pause, single step, speed (0.1s/0.25s/0.5s/1s) and Reset;
  replay starts mid-buffer, keeps the last ~90 bars in view, and pages forward from the
  stored dataset when it reaches the end of the loaded buffer instead of silently stopping.
- **Every chart error is explained.** 401 (session expired), 403, 404 (contract not in the
  dataset), 422 (time-contract rejection with `remediation_hint`), 502/503/504 and a failed
  `fetch` all produce a specific notice; a failed load clears the canvas rather than leaving
  stale bars, and a missing chart engine renders a visible message instead of a blank box.
- Charts still read only the stored Parquet dataset — no broker or market-data API, no
  synthetic bars. Asset token bumped to `3.6.0.20261209.3`.

### Verification
- `ruff check .` clean; full suite green on Python 3.12 (ARM64) and 3.11/3.12 in CI.
- `tests/test_chart_api_pagination.py` extended with date-anchor, forward-cursor, last-page,
  mutual-exclusion, missing-contract and malformed-parameter tests (13 total).
- `tests/test_dashboard_ui.py` pins the Chart page, its hosts, replay controls and that the
  charting path contains no live-feed integration.
- Real dataset: `date=2026-04-28` returns the 5m window ending 15:29 IST; forward paging from
  its last bar continues into 2026-04-29; `NIFTY 24000CE 2026-04-28` loads 3 bars.

---

## 2026-12-09 (Session 8) — Owner-Managed Accounts & Per-Recipient Telegram Alerts

### Summary
- **Owner-managed accounts in Tools.** New owner-only `/api/admin/users` (list, create,
  patch `is_active`/`is_admin`, set password, delete) and a `static/admin.js` panel rendered
  only when `/api/auth/me` reports `is_admin`. Created accounts read every dashboard API but
  get **403** `ADMIN_ONLY` from `/api/admin/*`, `POST /api/notifications` and
  `POST /api/auth/password` — hidden in the UI **and** refused at the API. Machine tokens get
  **401** on those routes, so a script cannot mint an account or rewrite recipients.
- **No signup, no self-service password change.** Only the owner sets passwords; the owner
  resets a created account's password from the panel and every target session is revoked.
- **Last-admin guard.** `set_active`, `delete_user` and `set_admin` refuse to remove the last
  active admin, because there is no recovery path once the owner is locked out.
- **Telegram recipients are per-person.** Each channel carries its own chat id; the service
  previously routed every `telegram` channel through the single `TELEGRAM_CHAT_ID`, so all
  recipients shared one chat. `POST /api/telegram/discover` lists the chats the bot can see
  (flagged when already added) — the Bot API cannot resolve a phone number.
- **Chats the bot has seen are remembered.** The command poller confirms every update it
  handles, so `getUpdates` stopped listing a chat seconds after that person messaged the
  bot — "Detect new chats" was empty in practice. `channels.remember_chat()` persists the
  chat on arrival (app config, or `telegram_chats.json`; capped at 50) and
  `/api/telegram/discover` merges that list with the live queue.
- **Per-recipient strategy filtering.** Each recipient stores `strategies`
  (`adaptive_trend`, `engulfing_66_sma`, `engulfing_66_sma_5m`, `orb_ema_fno`, `sweep_v2` or
  `"*"`). `channels.matches_strategy()` is applied in `NotificationService._targets()`, and
  display names resolve to ids so a closed trade (name) and a signal (id) route identically.
  Messages with no strategy (balance, summary, engine error) reach every subscriber.
- **Operator renamed in place.** `admin` → `shaurya` (`account_id` retained, sessions revoked,
  credential file `operator_credentials.txt`); the CLI gained `rename` and `set-admin`.

### Verification
- `ruff check .` clean; full suite **710 passed, 0 failed, 2 skipped** on the Oracle ARM64
  host (Python 3.12). CI green on Python 3.11 and 3.12 (runs `48329319366`, `48329373471`).
- `tests/test_admin_accounts.py` (31) pins create/patch/reset/delete, the last-admin guard,
  and that a created account gets 403 on all six admin routes while a machine token gets 401.
- `tests/test_notification_channels.py` extended to 48: per-recipient chat ids, strategy
  filtering by id and display name, catalogue/registry drift guard, redacted targets, and
  remembered-chat discovery with and without an existing recipient.
- Live: `shaurya` login → `/api/admin/users` 200; a created account (`qa_viewer`) → 403
  `ADMIN_ONLY` on `/api/admin/users`, `POST /api/notifications`, `POST /api/auth/password`
  and `DELETE /api/admin/users/shaurya`, while `GET /api/dashboard` → 200. A machine token →
  401 on both admin routes and 200 on `/api/dashboard`.
- Live F&O job through the dashboard API (NIFTY 9:20 short straddle, 2026-04-01→2026-07-02,
  capital ₹500,000): `COMPLETED` — 49 days, 98 legs, 7 atomic rejections, net −₹18,479.37,
  `reconciles: true`, `settlement_rule=LAST_REGULAR_SESSION_BAR_CLOSE`, `is_proxy: true`.

---

## 2026-12-09 (Session 7) — Operator Login, Builder Margin Default & Asset Cache Correctness

### Summary
- **Real operator login replaced the shared admin token.** `multibot_auth.py` stores users in SQLite (`data/multibot_auth.db`) with `hashlib.scrypt` hashes and issues server-side revocable session cookies (`mb_session`, HttpOnly, SameSite=Lax, `Secure` behind TLS, 12 h / 30 d with `remember`). Endpoints: `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/password`; pages: `/login`. `authenticate()` rate-limits 6 failures per 900 s per `username|ip`. Operator management via `python -m multibot_auth create|set-password|disable|enable|delete|list`.
- **Token name drift fixed.** `main.py` read `ADMIN_API_TOKEN` while `.env` defined `DASHBOARD_API_TOKEN`, so the expected value was empty and every guarded request failed 401. The guard now accepts an operator session or either token name, and machine tokens stay available for OpenAlgo/scripts.
- **Builder backtest no longer rejects silently.** The engine default capital (₹200,000) is below a NIFTY short straddle margin requirement (₹321,218.95), so every session was rejected. The Builder now exposes a Trading Capital field (default ₹500,000) and reports `rejected_structures` with `required_margin` vs `available_capital`.
- **Empty saved strategies rejected.** `save_custom_strategy` refuses a strategy with no legs or a blank name; `delete_custom_strategy` and `purge_empty_strategies` added. 22 previously stored `custom_<epoch>` entries (all legless, created by empty POSTs) were purged.
- **Static assets never serve stale code.** `dashboard.html`/`login.html` are `no-store`; JS/CSS are `no-cache` instead of `max-age=3600`. The asset build token was still `3.6.0.20261129.2` after the login change, so browsers kept the pre-fix `app.js` (no `capital` field in the builder payload) and the backtest fell back to the ₹200,000 engine default. Token bumped to `3.6.0.20261209.1`; `tests/test_main.py` now fails if the token's version prefix does not match `release_notes.APP_VERSION`.

### Verification
- `ruff check .` clean; `pytest` 663 passed, 0 failed, 2 skipped (Python 3.12 on the Oracle ARM64 host); CI on `.github/workflows` for `f9264a4` green on Python 3.11 and 3.12.
- Live matrix: anonymous `/dashboard` → `/login?next=%2Fdashboard`; signed-in `/api/dashboard`, `/api/settings`, `/api/builder/templates`, `/api/backtest/range` → 200; logout revokes the session server-side.
- Builder evidence: `9:20 Short Straddle`, 2026-04-01→2026-07-02, capital ₹500,000 → 49 days, 98 legs, 7 atomic skips (`REJECTED_MISSING_LEG`); at ₹200,000 → 0 days, 56 rejections (`REJECTED_INSUFFICIENT_MARGIN`, need ₹321,218.95).

---

## 2026-12-08 (Session 6) — NSE Backtest Closure: Expiry Settlement, Dedup & Reconciliation

### Summary
- **Expiry settlement corrected.** `get_expiry_settlement_spot()` previously used `ORDER BY ts_utc DESC LIMIT 1`, which selected the flat, zero-volume **after-hours** tick (e.g. `15:59`) instead of the regular-session close. It now selects the last bar with `09:15 <= ts_ist < 15:30` on the expiry `trading_day`, after deduplicating `(trading_day, ts)` rows, rejecting `trading_day`/IST-date mismatches and invalid OHLC. Measured corrections: NIFTY `2026-04-28` 23,995.70 → **24,016.50**; NIFTY `2026-06-30` 23,865.75 → **23,917.75**; BANKNIFTY `2026-06-30` 57,542.90 → **57,690.60**.
- **Settlement is explicitly a proxy.** The dataset stores no official exchange settlement value, so results carry `settlement_rule="LAST_REGULAR_SESSION_BAR_CLOSE"`, `settlement_is_proxy=true`, `settlement_ts`, `settlement_bar_epoch`, `settlement_bar_hm` and `settlement_fallback_used`. Unavailable values fail closed with a typed `reason` (`SPOT_FILE_MISSING`, `DATE_NOT_IN_DATASET`, `TRADING_DAY_MISMATCH`, `NO_VALID_OHLC_ROWS`, `NO_REGULAR_SESSION_BAR`).
- **Unsettled legs are no longer silently dropped.** They are recorded in `unsettled_legs`, surfaced as `SETTLEMENT_VALUE_UNAVAILABLE:<leg>` rejections, and counted in `metrics.settlement_failures` / `coverage_report.unsettled_leg_count`.
- **Reconciliation block added** to every options backtest: `trade_net_pnl`, `settlement_net_pnl`, `combined_net_pnl`, `metrics_net_pnl`, `capital_delta`, `unsettled_legs`, `reconciles`.
- **Metrics conventions separated.** `win_rate`/`expectancy_inr`/`avg_win_inr`/`avg_loss_inr`/`profit_factor` are now per closed record; day-level values are exposed as `day_win_rate_pct`, `expectancy_per_day_inr`, `avg_day_win_inr`, `avg_day_loss_inr`. Previously `win_rate` was day-level while `wins`/`losses` were trade-level.
- **`monthly` expiry selection fixed** — no longer falls back to the arbitrary farthest expiry.
- **`cancel_fno_job` returns the real terminal status** (`cancelled: false`) instead of a hard-coded `CANCELLED`.
- **`/api/builder/templates` now same-origin guarded.**
- **Duplicate raw 1-minute option rows quantified:** 159 of 477 option files contain exact duplicate rows (e.g. `NIFTY/2021-12-02.parquet` = 519,232 rows / 269,080 distinct). For `NIFTY 17500CE 2021-12-01`, raw volume 147,861,904 vs deduplicated 73,930,952 → **exactly 2.0× inflation**. All query paths deduplicate; `get_data_audit_summary()["row_count_semantics"]` now states that manifest counts are raw-row counts.
- Docs updated: `docs/NSE_DATA_TIME_CONTRACT.md`, `docs/API.md`.

### Verification
- `ruff check .` → All checks passed.
- `python -m compileall -q .` → exit 0.
- `python -c 'import main, supabase_db'` → ok.
- `TZ=UTC pytest` → full suite green (see CI run on branch `fix/nse-chart-time-contract`).
- New tests: `tests/test_nse_expiry_settlement_rule.py` (13), `tests/test_nse_duplicate_rows.py` (5), `tests/test_nse_options_metrics.py` (7); extended `tests/test_nse_real_data_acceptance.py` (real-data settlement reconciliation for `2026-04-28` and `2026-06-30`, plus SENSEX out-of-coverage fail-closed).
- Real-data E2E on the stored dataset: 9-day short straddle reconciles exactly (`-18,546.80` = trades = metrics = capital delta); 0DTE settlement `24100CE` OTM worthless + `24100PE` ITM 83.5 → net `+2,061.45`, reconciles; insufficient margin rejects at `311,205.29` vs `200,000`; missing leg rejects atomically; futures raises `DataUnavailableError`; peak RSS 199.8 MB.

---



### Summary
- Merged refined `design-lab/premium-multibot` frontend into `dashboard.html`, `styles.css`, and `app.js` (cache-buster `3.6.0.20261129.2`) without modifying trading logic, strategies, or APIs.
- Preserved all 3 original styles (`Terminal`, `Neo Brutalism`, `Modern`) + added optional 4th `Apple Purple` style, global `Square`/`Rounded` corners option, and accent-reactive palettes.
- Upgraded Home banner (`Mavis Trading Bot` + tagline + top-right emblem), single-line KPI bars, enhanced SVG equity charts (3 Y-axis + 3 X-axis labels, gridlines, hover dots), unified `10x10px` stroke chevron SVGs across all `<select>` and `<details>` controls, 6-pill Backtest summary (`START`, `END`, `RETURN`, `TRADES`, `WIN RATE`, `RATING`) with `30d`–`2y` periods, compact inline trade/signal strips, expandable `Scans` & `Calendar` rows, and right-aligned/centered account tables.

### Verification
- `node --check app.js` exited `0`; Design Lab browser QA verified `0` HTTP errors, `0` console errors, `0` horizontal overflow on `1440x900` and `375x812`.
- `pytest` not run locally (Python unavailable in Windows shell).

---

## 2026-11-29 — LifeOS Intent Engineering Integration (Antigravity)

### Summary
- Integrated Daniel Miessler's LifeOS methodology (MIT) into Antigravity without modifying trading strategies, market data, `main.py`, `backtest.py`, or existing Antigravity configuration.
- Backed up `C:\Users\Vivek\.gemini\config\config.json` and `skills/` inventory to `C:\Users\Vivek\.gemini\config\backups\pre-lifeos-20261129\`.
- Installed global Antigravity skill at `C:\Users\Vivek\.gemini\config\skills\lifeos\SKILL.md`.
- Established Multibot governance artifacts: `MULTIBOT_CONSTITUTION.md`, `MULTIBOT_ISA.md`, `ISAs/TEMPLATE_ISA.md`, `ENGINEERING_STANDARDS.md`, `VERIFICATION_STANDARDS.md`, `GEMINI.md`, `AGENTS.md`, and `.agents/hooks.json` (`SessionStart`, `Stop`).

### Verification
- Verified hook script execution (`node .agents/scripts/lifeos-hook.js SessionStart` / `Stop`), JSON validity of `.agents/hooks.json`, intact `config.json`, and fresh-session rule/skill discovery.
- Unsupported LifeOS features (Claude Code CLI alias, Claude `~/.claude/settings.json` hooks, statusline, spinner verbs, Bun Pulse daemon) were not faked or installed.

---

## 2026-11-29 — 5m Bitcoin Market-Data Resilience

### Summary
- Live `engulfing_66_sma_5m` scans now request a bounded 5-day candle window instead of repeatedly downloading 30 days of 5-minute history. Historical backtests retain their explicitly requested periods, including 30d/60d.
- The live Yahoo provider now persists normalized candle frames in the shared market-data cache. During a Yahoo outage or rate-limit cooldown, the existing 5-minute stale-cache policy can reuse recent verified candles rather than immediately reporting no market data.
- Paper mode and signal-freshness checks remain unchanged; stale candles cannot bypass completed-candle or signal freshness gates.

### Verification
- Added regression coverage for the live 5m scan lookback and preservation of explicit historical periods.
- Full CI and a live BTC scan still need to pass after this branch is pushed; no merge or deployment is included in this change.

---

## 2026-11-28 (Session 5) — Backtest Backend Correctness Repair

### Summary
- Rebuilt the historical simulator around causal execution: a signal confirmed from the previous completed candle fills at the next candle open, and stop/target checks include that entry candle.
- Added gap-aware fills and conservative stop-loss-first handling when OHLC data shows both stop and target touched in one candle.
- Preserved all generated signals while a position is open; overlapping trade execution remains blocked.
- Restricted results to the user-requested date window while retaining strategy-specific warm-up candles, and added a hard failure when the provider/cache returns materially incomplete history.
- Fixed hourly Engulf 66 SMA history selection so a one-year request is no longer silently reduced to 60 days.
- Routed each historical fill to its historical account/session, rather than using the time at which the user starts the backtest. Account daily limits and actual per-trade planned risk are applied per routed book.
- Added strict OHLC/timestamp validation, exit timestamps/reasons, daily mark-to-market Sharpe/Sortino and drawdown inputs, historical JPY-to-INR conversion via USD/JPY, signal-reason/execution-rejection diagnostics, and explicit backend execution assumptions.
- PR #18 merged and deployed after 551 tests, compile/import checks and PostgreSQL migration/adapter integration passed.
- Frontend files were intentionally unchanged.

### Validation
- Regression coverage includes next-candle fills, entry-bar exits, overlapping signals, gap fills, conservative intrabar ordering, historical account routing, warm-up exclusion, duplicate timestamps, malformed OHLC, and one-year hourly history.

---

## 2026-11-28 (Session 6) — Engulf 66 SMA 5min Risk and Backtest Parity

### Findings
- The registered 5-minute strategy is **Engulf 66 SMA 5min**, not EMA. Its indicator is a 66-period simple moving average.
- Strategy-defined levels are ATR-based: default stop distance is `stop_atr × ATR` (1.2 ATR) and default target distance is `target_r × stop distance` (2R).
- The hard-coded `risk_inr: 2000` and `target_inr: 4000` values were signal metadata only. Actual position sizing already comes from the routed account's configured INR risk budget; the hard-coded metadata was misleading and has been removed.
- The backtest did not enforce the strategy's `max_trades_per_asset` daily limit even though live dispatch does. The simulator now enforces the same per-asset daily cap and reports `blocked_asset_daily_limit`.
- Added individual strategy filter diagnostics (engulf direction, body-size bounds, previous-body comparison, SMA proximity/side, slope and cooldown) so a low signal count can be explained by the actual failing conditions.
- No entry filters, ATR multipliers, 2R target, account risk amounts, or frontend files were changed.

### Validation
- Added regression tests for account-configured risk sizing, ATR/2R target metadata, per-filter diagnostics, and parity with the live per-asset daily cap.
- PR validation is pending; do not merge or deploy until full CI passes.

---

## 2026-11-28 (Session 4) — Bitcoin Added to Engulf 66 SMA 5min

### Summary
- Added `BTC-USD` to `engulfing_66_sma_5m`; the strategy now evaluates NIFTY 50, BANK NIFTY and Bitcoin on completed 5-minute candles.
- Kept NIFTY 50 and BANK NIFTY on the dedicated `nifty_5m` account. Routed Bitcoin to the existing `macro` account outside the New York session and `ny_session` during it.
- Reused the existing account routing rules (exactly one rule per account); no new account, account limit, risk value, exchange connection or real-money execution was introduced.
- Updated dashboard strategy details to show exact supported assets and routed books, and synchronized README, AI context/rebuild spec, canonical notes, locked rules and What's New.

### Validation
- Initial CI caught a routing-table invariant regression (duplicate account rule). Fixed by extending the existing `macro` rule and constraining the existing `nifty_5m` rule to NSE Indices.
- Final CI and deployment verification are pending; do not treat this feature as live until both pass.

---

## 2026-11-28 (Session 4) — Dashboard v2 Merge & Release v3.6.0

### Summary
- Merged the redesigned mobile-first **Mavis Dashboard v2** into **[dashboard.html](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/dashboard.html)**, **[styles.css](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/styles.css)**, and **[app.js](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/app.js)** while preserving all `/api/*` endpoints and static routes in `main.py`.
- Added 3 distinct visual styles (**Terminal**, **Neo Brutalism**, **Modern**), Dark/Light themes, 5 accent-reactive palettes, 4 background patterns (`Plain`, `Grid`, `Dots`, `Glow`), compact Home hero banner, 5-equal mobile bottom nav, inline compact trade detail expansion (`View` → `Hide`), color-coded Calendar impact cards, and Backtest **Signals Generated** + **Trades Taken** ledgers with collapsible header and **Clear** button.
- Bumped `APP_VERSION` to **`3.6.0`** in **[release_notes.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/release_notes.py)** and synced **[WHATS_NEW.md](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/WHATS_NEW.md)** and **[README.md](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/README.md)**.

---

## 2026-11-28 (Session 3b) — Live Dashboard & UX/UI Max Audit

### Summary
- Audited live deployment `https://multibot-3hsb.onrender.com/` (desktop `1440×900` + mobile `390×844` + all 3 themes + all Tools settings).
- Saved full report to **[docs/UI_UX_MAX_AUDIT.md](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/docs/UI_UX_MAX_AUDIT.md)**.
- Key bugs found for next fix pass: `dashboard-live-wiring.js` `₹` prefix on Forex Entry, `app.js`/`dashboard.html` missing `nifty_5m` label & `Engulf 66 SMA 5min` in Locked Rules, `notifications.js` missing `.active` class on event chips & `[REDACTED]` prefill, `Engulfing66SMA5m.data_request()` ignoring `period="30d"` in Backtest, and `Save`/`+ New`/`Reset` UX on read-only public dashboard.

---

## 2026-11-28 (Session 3) — `Engulf 66 SMA 5min` + Dedicated `nifty_5m` Account

### Summary
- Added `engulfing_66_sma_5m` (`Engulf 66 SMA 5min`) for `^NSEI` and `^NSEBANK` on `5m` completed candles (`period="5d"`).
- Added dedicated `nifty_5m` account (`₹100,000` capital, `₹2,000` risk, `1:2` target = `₹4,000`, `daily_trade_limit=20`).
- Added editable per-asset daily trade cap (`max_trades_per_asset=10`): all signals still generate and record in `signal_events`, while trades above 10/asset/day return `ASSET_DAILY_LIMIT`.

### Files Changed & Blast Radius
1. **[strategies/engulfing_66_sma/strategy.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/strategies/engulfing_66_sma/strategy.py)**: Parameterized `_timeframe_label` and `_candle_delta` on `Engulfing66SMA` so `5m` subclasses cleanly without duplicating indicator/signal logic.
2. **[strategies/engulfing_66_sma_5m/strategy.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/strategies/engulfing_66_sma_5m/strategy.py)** & **[\_\_init\_\_.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/strategies/engulfing_66_sma_5m/__init__.py)**: New strategy package; `assets=NIFTY_SYMBOLS`, `timeframes=("5m",)`, `account="nifty_5m"`, `max_trades_per_asset=10`.
3. **[strategies/registry.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/strategies/registry.py)**: Added `"engulfing_66_sma_5m"` to `BUILTIN_STRATEGY_IDS`.
4. **[config.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/config.py)**: Added `"nifty_5m": 20` to `DEFAULT_ACCOUNT_TRADE_LIMITS` & `BUILTIN_ACCOUNT_NAMES`, plus `RoutingRule("nifty_5m", ("engulfing_66_sma_5m",))` at the top of `ACCOUNT_ROUTING`.
5. **[bot_settings.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/bot_settings.py)**: Added `_merge_new_builtins()` in `load()` so existing Supabase `bot_settings` rows inherit `nifty_5m` without resetting operator edits.
6. **[yahoo_provider.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/yahoo_provider.py)**: Added `"5m": 45.0` to `YF_TTL_BY_INTERVAL` and `"5m": 1800.0` to `YAHOO_STALE_GRACE_BY_INTERVAL`.
7. **[db.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/db.py)**, **[strategy_service.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/strategy_service.py)**, **[signal_lifecycle.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/signal_lifecycle.py)**: Added `count_trades_today()`, `ASSET_DAILY_LIMIT` gate (records signal, blocks >10 trades/asset/day), and `TERMINAL`/`actionable` handling.
8. **Tests & Docs**: Updated `tests/test_config.py`, `tests/test_account_limits.py`, `tests/test_account_routing.py`, `AI_REBUILD_SPEC.md`, `README.md`; added `strategies/engulfing_66_sma_5m/tests/test_strategy.py`.

---

## 2026-11-28 (Session 2) — Bug Fixes, Docs Sync, Skills & Context Anchor

### Summary
- Installed `caveman` and `ponytail` skills globally in `C:\Users\Vivek\.gemini\config\skills\`.
- Audited core pipeline code line-by-line and fixed 4 bugs.
- Updated `release_notes.py`, `WHATS_NEW.md`, `README.md`, and created `docs/architecture/PIPELINE_AND_ARCHITECTURE.md`.

### Code Changes & Blast Radius
1. **[main.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/main.py) (`_scan_error_entries`)**:
   - **Fix:** Moved `detail = ...` assignment above `if is_market:` (previously raised `UnboundLocalError` before `detail` was defined, silently swallowing all `MARKET_DATA_ERROR` Telegram alerts in `_notify_scan()`).
   - **Affects:** Scan error Telegram notifications (`MSG-SCAN-ERROR-V1`).
   - **Test added:** `tests/test_main.py::test_scan_error_entries_formats_market_data_error`.
2. **[main.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/main.py) (`_handle_command` `/test`)**:
   - **Fix:** Checked `frame is not None and not frame.empty` instead of `is not None` so an empty DataFrame no longer reports Yahoo Finance as healthy.
   - **Affects:** Telegram `/test` command only.
3. **[trade_monitor.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/trade_monitor.py) (`monitor_once`)**:
   - **Fix:** Changed `row.get("opened_at", row.get("signal_ts"))` to `row.get("opened_at") or row.get("signal_ts")` and converted to `Asia/Kolkata` before `.date().isoformat()` (prevents `NaTType` crash when `opened_at` is `None` and prevents UTC/IST date mismatch on `reservation_date`).
   - **Affects:** Paper trade closing & daily risk settlement in `close_trade_and_settle_account()`.
4. **[yahoo_provider.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/yahoo_provider.py) (`fetch`)**:
   - **Fix:** Wrapped split/corporate-action full re-download in `try/except (YahooRequestQueueTimeout, YahooDataError)` with `_stale(key)` fallback.
   - **Affects:** CSV merge path when overlapping bars differ by >0.5%.

### Documentation Changes
- **[docs/architecture/PIPELINE_AND_ARCHITECTURE.md](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/docs/architecture/PIPELINE_AND_ARCHITECTURE.md)**: Created canonical pipeline & architecture reference.
- **[README.md](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/README.md)**: Updated architecture diagram (3 strategies + CSV cache), repository structure, and What's New section.
- **[release_notes.py](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/release_notes.py)** & **[WHATS_NEW.md](file:///C:/Users/Vivek/.gemini/antigravity/scratch/Multibot/WHATS_NEW.md)**: Updated v3.5.0 release highlights (kept `APP_VERSION = "3.5.0"` to preserve `test_version_consistency.py`).

---

## 2026-11-28 (Session 1, Commit `aef8399`) — Silence Bug, CSV Cache & Bandwidth Cuts

### Summary
- Fixed `NotificationService.deliver()` silencing `REMINDER` and `TRADE_CLOSED` alerts (caused 43,294 silent `MSG-REMINDER-V1` rows in `multibot.deliveries` and 13 overdue reminders).
- Added GitHub CSV candle baseline + incremental Yahoo delta fetch (`yahoo_provider.py`, `tools/sync_candle_csvs.py`, `.github/workflows/sync-candles.yml`, `data/candles/.gitkeep`).
- Reduced Render (5 GB/mo) & Supabase free-tier bandwidth: `SNAPSHOT_CACHE_TTL_SECONDS=180`, `SIGNAL_HISTORY_LIMIT=150`, ETag ignoring `generated_at`, gzip `>=512B`, static `max-age=3600`, `persist_cache=False`, `monitor_loop` 120s idle sleep, `ReminderService` 60s interval, lease heartbeat 30s/90s.
- Synced `docs/API.md`, `docs/RENDER_ONLY_DEPLOYMENT.md`, `docs/SUPABASE_DATABASE.md`, `MANIFEST.txt`, `market_data.py`, `supabase_db.py`, `app.js`.

---

## Pending / Operational Notes
- **Render & GitHub:** Push local commits to `origin/main` so Render deploys the Session 2 fixes.
- **Candle CSV Baselines:** Run `python tools/sync_candle_csvs.py` locally (or trigger **Sync Candle CSVs** in GitHub Actions) to populate `data/candles/`.
- **Pytest:** Run `python -m pytest -x -q` in an environment with Python + dependencies installed (`pytest` is not available in the local Windows agent shell).


## 2026-11-30 — Dashboard 24-hour signal visibility

- Root cause: the dashboard's 150-row signal query included `NEUTRAL`/non-directional scan outcomes. Frequent scans could crowd actual BUY/SELL events out of the dashboard response.
- The dashboard history query now returns directional BUY/SELL events plus explicit `ERROR` diagnostic rows, while excluding routine non-directional scan outcomes. This keeps the existing bounded history useful without hiding market-data failure diagnostics.
- Overview signal visibility is now a rolling 24-hour window, independent of the 1-hour freshness rule used for trade eligibility. A signal can remain visible after it becomes stale; it is not made actionable again.
- Updated dashboard labels and added regression coverage for directional-only history and 24-hour visibility.
