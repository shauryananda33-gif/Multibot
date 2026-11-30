# 🤖 MULTIBOT2

> ### 🧠 A modular, plug-and-play algorithmic **paper-trading engine**
>
> **Yahoo Finance · Multi-Strategy · Risk Controlled · Telegram · Supabase Postgres · Dashboard · Strategy Lab**

[![Version](https://img.shields.io/badge/version-3.6.0-111827?style=for-the-badge)](.)
[![Mode](https://img.shields.io/badge/mode-PAPER-16a34a?style=for-the-badge)](.)
[![Provider](https://img.shields.io/badge/data-Yahoo%20Finance-7c3aed?style=for-the-badge)](.)
[![Python](https://img.shields.io/badge/python-3.11%2B-2563eb?style=for-the-badge)](.)

---

## 🌟 What is MULTIBOT2?

MULTIBOT2 is a **paper-trading research and signal engine** designed around one idea:

> 🧩 **Strategies should be replaceable. Core trading safety should not be.**

The system scans a locked 25-asset universe using Yahoo Finance, evaluates independently discoverable strategy plug-ins, validates signals, applies freshness and duplicate controls, sizes trades using the locked risk model, persists state, sends Telegram notifications, and exposes operational data to the dashboard.

It is deliberately **paper only**. It does not place live broker orders.

---

## 🆕 What's New — v3.6.0

**Single source of truth:** `release_notes.py`

- 🎨 Redesigned Mavis Dashboard v2: 3 distinct visual styles (Terminal, Neo Brutalism, Modern glassmorphism), Dark/Light modes, 5 accent-reactive palettes, and 4 background patterns (Plain, Grid, Dots, Glow).
- 📱 Mobile-first workspace: compact Home product banner, split-pane overview, 5-equal mobile bottom nav, inline compact trade detail expansion, and color-coded Economic Calendar impact cards (High/Medium/Low).
- 🧪 Backtest Signals & Trades ledger: displays all directional signals generated (Entry/SL/TP + reason) and all completed trades (Entry/Exit/bars + P/L), with collapsible Backtest and Clear controls.
- ₿ Bitcoin added to Engulf 66 SMA 5min: BTC-USD joins NIFTY 50 and BANK NIFTY for completed 5m signals and paper trades; it routes to Macro outside the New York session and NY Session during it, while NSE indices remain on nifty_5m.
- 🔇 Per-sweep scan noise is gone: Scan complete Telegram alerts stay opt-in per channel, while reminders and trade-close notifications remain active.
- ⚡ Render & Supabase bandwidth cuts: 180s snapshot cache with stable ETags (304), gzip compression (>=512B), 150-signal history cap, and redacted Telegram channel secrets.
- 🛡️ 5m Bitcoin scan resilience: live 5m scans fetch a bounded 5-day window and Yahoo candles are persisted in the shared cache for stale-data fallback during provider throttling.
- 🧭 Dashboard signal visibility: directional BUY/SELL events are shown for 24 hours independently of the 1-hour trade freshness rule; non-directional scan outcomes no longer crowd valid signals out, while market-data ERROR diagnostics remain in dashboard history.

### 🎨 Interface styles

MULTIBOT2 v2 provides three distinct presentation styles on the same 5-page SPA (Home, Signals, History, Calendar, Tools), plus Dark/Light themes, 5 accent-reactive palettes (Emerald, Indigo, Amber, Rose, Cyan), and 4 background textures (Plain, Grid, Dots, Glow):

- **Terminal** — Kite × Linear hairline workspace with zero floating cards and dense tabular alignment.
- **Neo Brutalism** — Space Grotesk typography, `2px` ink borders, `4px` hard offset shadows (paper light / matte charcoal + neon accent shadow dark).
- **Modern** — Frosted glassmorphism (`backdrop-filter: blur`), `12px` rounded surfaces, and soft ambient elevation.

## 🧭 Architecture at a glance

```text
                    ┌──────────────────────┐
                    │      Dashboard       │
                    │ Strategy Manager/Lab │
                    └──────────┬───────────┘
                               │
                        configuration
                               │
                               ▼
                    ┌──────────────────────┐
                    │  Strategy Registry   │
                    │  automatic discovery │
                    └──────────┬───────────┘
                               │
          ┌────────────────────┼────────────────────┐
          ▼                    ▼                    ▼
     Trend Pulse            Sweep 4H          Engulf 66 SMA
          │                    │                    │
          └────────────────────┼────────────────────┘
                               ▼
                    CSV Baseline + Yahoo Delta
                    (data/candles + /tmp cache)
                               ▼
                         Canonical Signal
                               ▼
                    ┌──────────────────────┐
                    │   Generic Pipeline   │
                    ├──────────────────────┤
                    │ market session gate  │
                    │ news gate (optional) │
                    │ completion           │
                    │ freshness (<= 1h)    │
                    │ duplicate gate (<=2) │
                    │ account/risk         │
                    │ trade plan           │
                    │ persistence          │
                    │ NotificationService  │
                    │ dashboard (ETag/gzip)│
                    └──────────┬───────────┘
                               ▼
                     🗄️ Supabase Postgres / SQLite
```

---

## 🧩 Plug-and-play: add a new strategy

Create a folder:

```text
strategies/my_strategy/
├── __init__.py
├── strategy.py
└── tests/
```

Implement the stable `Strategy` contract in Python and expose `create_strategy()`. The registry reads the `StrategyManifest` object in the plug-in; it does not load `manifest.yaml`.

The loader automatically discovers strategy packages at startup.

### The goal

Adding Strategy #3 should **not** require changing:

- ❌ `main.py`
- ❌ Telegram transport
- ❌ Dashboard data layer
- ❌ Database layer
- ❌ duplicate gate
- ❌ freshness rules
- ❌ core risk engine
- ❌ scheduler core

The new strategy declares its own:

- assets
- timeframes
- data requirements
- schedule
- parameters
- capabilities
- account
- signal logic
- initial exit policy
- backtest support

Trailing-stop execution is not currently implemented by the live monitor or backtester. Trend Pulse still declares trailing-stop metadata; it must not be interpreted as an active feature.

See `STRATEGY_DEVELOPER_GUIDE.md` for the exact workflow.

---

## 📦 Built-in strategies

| Strategy | Assets | Timeframe | Main job |
|---|---|---|---|
| 🧠 Trend Pulse | BTC-USD, GC=F | 1D | Trend + momentum + breakout |
| 🔎 Sweep 4H | 25-asset universe | Asset/schedule-defined | Liquidity sweep classification |
| 🕯️ Engulf 66 SMA | Live asset universe | 1H | Engulfing entries around the 66 SMA |
| ⚡ Engulf 66 SMA 5min | NIFTY 50, BANK NIFTY, BTC-USD | 5M | 5-minute engulfing around 66 SMA; NSE indices → nifty_5m, Bitcoin → macro / ny_session by New York session |

Strategies are identified by stable IDs such as `adaptive_trend` and `sweep_v2`, while human-readable names and versions are carried separately.

---

## 🛡️ Locked trading rules

| Rule | Value |
|---|---:|
| 💰 Starting account | ₹100,000 |
| 🎯 Base risk / trade | ₹2,000 |
| ⚙️ Leverage | 1× |
| 📡 Provider | Yahoo Finance only |
| 🧪 Trading mode | Paper only |
| ⏳ Signal freshness | exactly 1 hour |
| 🔁 Maximum sends / identity | 2 |
| 🌏 Timezone | Asia/Kolkata |
| 🗄️ Durable primary | Supabase Postgres |
| 💻 Local development | SQLite (one-time legacy import supported) |

### Account limits

```text
macro       20  (also receives BTC-USD 5m signals outside NY session)
nifty        5
nifty_5m    20  (max 10 per asset: ^NSEI, ^NSEBANK)
ny_session   3  (also receives BTC-USD 5m signals during NY session)
sweep_4h     3
```

The 5m strategy routes BTC-USD paper trades to `macro` outside the New York session and `ny_session` during it. These are **core safety rules**. Strategy configuration cannot bypass them.

---

## 🔁 Signal lifecycle

Every strategy follows the same safety path:

```text
📡 Yahoo data
      ↓
✅ validation
      ↓
🕯️ canonical candles
      ↓
🧠 strategy plug-in
      ↓
📨 canonical Signal
      ↓
⏱️ completion check
      ↓
⏳ freshness ≤ 1h
      ↓
🔁 duplicate identity check
      ↓
🛡️ account + risk validation
      ↓
📐 TradePlan
      ↓
💾 Supabase Postgres / SQLite
      ↓
💬 Telegram
      ↓
📊 Dashboard
```

No directional signal means **no trade and no Telegram signal dispatch**.

---

## 🔐 Signal identity

A signal identity is:

```text
strategy + symbol + direction + candle timestamp
```

Maximum Telegram sends for one identity:

```text
1️⃣ Initial
2️⃣ One reminder
🚫 Third send blocked
```

Scanning alone does not consume the send allowance.

---

## 📊 Strategy Lab & rating

Every supported backtest should expose the same analytical vocabulary.

### Metrics

- 💰 Return
- 📉 Maximum Drawdown
- 📈 Sharpe
- 🛡️ Sortino
- 🎯 Win Rate
- 💎 Profit Factor
- 🔢 Number of Trades
- 💵 Average Trade
- 🔥 Maximum Losing Streak
- 📡 Exposure
- ⚖️ Risk-Adjusted Performance

### ⭐ Rating

The Strategy Rating is a **0–100 decision-support score**, not a prediction.

```text
90–100  🟢 Exceptional
80–89   🟢 Strong
70–79   🟡 Good
60–69   🟠 Moderate
50–59   🟠 Weak
<50     🔴 Poor
```

The rating is broken into:

```text
Performance  25%
Risk         25%
Consistency  20%
Efficiency   15%
Robustness   15%
```

The robustness component also considers sample size and losing-streak behavior so a tiny number of lucky trades does not automatically dominate a larger sample.

---

## 🧪 Reproducible research

Backtests retain the identity of the experiment:

```text
strategy ID
strategy version
symbol
timeframe
parameter snapshot
start/end period
capital/risk assumptions
metrics
rating + breakdown
```

This lets you answer:

> “Which exact strategy version and parameters produced this result?”

---

## 🌐 Live universe

Exactly **25 live assets** are configured:

### 🇮🇳 NSE stocks

`RELIANCE · BHARTIARTL · HDFCBANK · ICICIBANK · SBIN · TCS · BAJFINANCE · LT · LICI · SUNPHARMA · HINDUNILVR · INFY · TITAN · MARUTI · KOTAKBANK`

### 📊 Indices

`^NSEI · ^NSEBANK`

### 🌍 Global

`GC=F · BTC-USD`

### 💱 Forex

`EURUSD=X · GBPUSD=X · AUDUSD=X · USDJPY=X · NZDUSD=X · EURJPY=X`

All six Forex pairs are 4H Sweep assets and use the canonical global 4H schedule: **02:30 · 06:30 · 10:30 · 14:30 · 18:30 · 22:30 IST**.

The universe is intentionally locked to this 25-asset list.

---

## 🔎 Sweep 4H

Sweep 4H remains a separate plug-in, but it uses the same core lifecycle.

### Rules

- two-sided sweep required
- final-close classification
- BUY / SELL / NEUTRAL
- market entry
- sweep extreme stop
- 1:2 reward/risk target
- no pending-sweep persistence/workflow

### Canonical schedules

**Bitcoin:** 01:30 · 05:30 · 09:30 · 13:30 · 17:30 · 21:30 IST

**Gold:** 02:30 · 06:30 · 10:30 · 14:30 · 18:30 · 22:30 IST

**Forex:** 02:30 · 06:30 · 10:30 · 14:30 · 18:30 · 22:30 IST

**NIFTY / BANK NIFTY:** 09:15 · 10:15 · 11:15 · 12:15 · 13:15 · 14:15 IST

**NSE stocks:** 09:15–13:15 and 13:15–15:15 session segments

---

## 💬 Telegram

Telegram is an output/command adapter, not a strategy engine.

Messages receive their strategy name, version, symbol, timeframe, entry, SL, TP, risk and status from the canonical signal/trade model.

The bot also provides operational commands such as `/start`, `/check`, `/balance`, `/summary`, `/risk`, `/stats`, `/weekly`, `/backtest`, `/test`, `/newspause` and `/refreshnews`.

---

## 🗄️ Persistence

MULTIBOT2 uses:

```text
Supabase Postgres → durable runtime primary (all deployed reads and writes)
SQLite            → local development and tests
```

Signal send history is persisted so duplicate protection can survive process restarts.

---

## 🏗️ Repository structure

```text
MULTIBOT2/
├── main.py                    # runtime orchestration, leader lease & HTTP/WSGI server
├── config.py                  # locked system configuration & 25-asset universe
├── strategy_engine.py         # strategy data/evaluation boundary
├── strategy_scheduler.py      # event-aligned strategy wakeup scheduler
├── strategy_service.py        # shared signal lifecycle (evaluate -> persist -> notify -> trade)
├── backtest.py                # registry-driven research engine
├── trading.py                 # account/risk/trade primitives
├── trade_monitor.py           # SL/TP monitoring & atomic trade settlement
├── signal_gate.py             # freshness (1h) + duplicate identity controls
├── signal_lifecycle.py        # canonical signal status & dashboard projection
├── market_data.py             # canonical market data helpers & OHLC quarantine
├── market_sessions.py         # NSE / COMEX Gold / Forex / Crypto session hours
├── candles.py                 # candle normalization/building
├── yahoo_provider.py          # Yahoo-only provider with CSV baseline + delta fetch
├── notification_service.py    # multi-channel delivery, kind-gated silence & retries
├── reminders.py               # persistent 1h reminder worker
├── news_gate.py               # optional high-impact news pause gate
├── db.py                      # local SQLite persistence primitives
├── supabase_db.py             # Supabase Postgres production adapter
├── telegram.py                # Telegram adapter
├── dashboard.py               # dashboard backend payloads
├── sweep_engine.py            # Sweep 4H candle builder & classifier
├── release_notes.py           # canonical version & What's New source
├── CHANGE_LOG.md              # session-to-session change log & context anchor
│
├── data/candles/              # GitHub-tracked historical CSV baselines (1d/1h/30m)
├── tools/sync_candle_csvs.py  # CLI script to seed/update candle CSVs
├── .github/workflows/         # weekday CSV sync & CI workflows
│
├── strategies/
│   ├── base.py                # stable plug-in contract
│   ├── registry.py            # automatic discovery
│   ├── _template/             # new-strategy starter
│   ├── adaptive_trend/        # Trend Pulse
│   ├── engulfing_66_sma/      # Engulf 66 SMA (1H)
│   ├── engulfing_66_sma_5m/   # Engulf 66 SMA 5min (NIFTY/BANKNIFTY/BTC)
│   └── sweep_v2/              # Sweep 4H plug-in
│
├── tests/                     # canonical test suite
│
├── docs/architecture/         # pipeline & architecture specs
├── README.md                  # human-facing documentation
├── AI_REBUILD_SPEC.md         # complete AI reconstruction contract
├── STRATEGY_DEVELOPER_GUIDE.md # how to create a plug-in
├── FINALIZATION_RULEBOOK.md   # release/regression rules
└── MULTIBOT2_CANONICAL_NOTES.md # compact canonical facts
```

---

## 🚀 Run

Every deployment uses one canonical entrypoint: `main.py`. The runtime acquires a Supabase Postgres-backed leader lease before starting scanners, trade monitoring, summaries, reminders or Telegram polling. Overlapping deployment instances can serve the dashboard, but only the lease holder runs trading workers.

```bash
pip install -e ".[test]"
./.venv/bin/python main.py
```

Render executes the canonical entrypoint:

```text
./.venv/bin/python main.py
```

`startup.py` remains only as a backward-compatible launcher and delegates to `main.py`; it never sends a separate startup message or starts a second runtime.

Health endpoint:

```text
/ping
```

Dashboard:

```text
https://multibot-3hsb.onrender.com/dashboard
```

---

## 🧪 Validate before release

```bash
python -m compileall -q .
pytest
```

The CI pipeline also installs the package, compiles all Python modules, imports runtime modules, and runs the complete test suite.

---

## 🤖 Want another AI to understand the entire project?

Give it **`AI_CONTEXT.md` first**, then `AI_REBUILD_SPEC.md` for deeper reconstruction details.

That document is intentionally much more detailed than this README and is the canonical reconstruction guide.

For strategy-only work, give it:

> `AI_CONTEXT.md` + `AI_REBUILD_SPEC.md` + `STRATEGY_DEVELOPER_GUIDE.md`

---

## 🧭 Project philosophy

```text
🧩 Modular strategies
🛡️ Immutable core safety rules
📊 Evidence before optimization
🔁 Reproducible experiments
💾 Durable state
💬 Clear notifications
🎨 Presentation separated from trading logic
```

**MULTIBOT2 v3.6.0 — modular paper trading with Mavis Dashboard v2, canonical market data, and a single release source.** 🚀


## Supabase database deployment

See docs/SUPABASE_DATABASE.md for SUPABASE_DB_URL, session-pooler setup, the private schema migration, and the local development workflow.
