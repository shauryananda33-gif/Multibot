# NSE Backtesting — Final Acceptance Report

**Branch:** `fix/nse-chart-time-contract`
**Baseline `main`:** `1c1899c1171def2266db335c1eda8c1d5eb1066a` (unchanged, **not merged**)
**Scope:** NSE/BSE index options backtesting on the stored historical Parquet dataset.
**Status:** Options engine **ACCEPTED for research and paper testing**. Futures engine **NOT IMPLEMENTED**.

---

## 1. Executive summary

| Capability | Verdict |
|---|---|
| NSE index **options** backtesting (CE/PE, strikes, expiries, multi-leg, costs, margin, settlement, ledger) | **ACCEPTED** |
| NSE index **futures** backtesting | **NOT IMPLEMENTED** — fails closed |
| Historical **SPAN** margin | **NOT AVAILABLE** — approximate model only |
| Official exchange **settlement price** | **NOT AVAILABLE** — documented proxy only |
| Commercial operation | **NOT ACCEPTED** — dataset licence and non-current data |

---

## 2. What is implemented and verified

### 2.1 Contract discovery, expiry and strike resolution

- Expiry manifest built from the actual Parquet filenames (`options/{SYMBOL}/{EXPIRY}.parquet`) plus per-file
  min/max `trading_day`, min/max `strike` and row counts.
- `list_option_contracts(symbol)` returns every expiry with its actual coverage window.
- Expiry selection (`_select_expiry`) supports `0dte` (expiry == trade day), `weekly`/nearest (earliest
  eligible expiry) and `monthly` (last expiry of the trade day's month; rolls to the **next month's last**
  expiry when the current month has none remaining — never the arbitrary farthest expiry).
- Strikes are derived from the signal-bar close rounded to the symbol's step
  (`NIFTY 50`, `BANKNIFTY 100`, `SENSEX 100`) plus the leg offset, then resolved against strikes that
  actually exist in the file. A missing strike rejects the whole structure; it is never silently shifted.
- CE/PE is explicit per leg; a leg whose contract series is absent rejects the structure atomically.

**Verified:** real run `2026-04-20 → 2026-04-30` NIFTY resolved expiries `2026-04-21 … 2026-04-28` and
strikes `24350`, `24450`, `24100` etc. from the stored files.

### 2.2 Lot sizes

Effective-dated, circular-referenced lot sizes (`nse_engine/contract_specs.py`):

| Symbol | Rule |
|---|---|
| NIFTY | 50 → 25 (2024-04-26) → 75 (2024-11-20) → 65 (2025-12-30 EOD, `NSE/FAOP/70616`) |
| BANKNIFTY | 25 → 15 (2023-07-01) → 30 (2024-11-20) → 35 (2025-04-25) → 30 (2025-12-30 EOD) |
| SENSEX | 10 → 20 (2024-11-20) → 25 (2026-10-30) |

Resolved per `(symbol, expiry, trade_date)` so long-dated rollovers use the correct size.
**Verified:** every trade record carries `lot_size` and `lot_circular` (e.g. `65`, `NSE/FAOP/70616`).

### 2.3 Entry, exit and multi-leg execution

- **Next-bar fills:** signal evaluated at `entry_time` on the spot series, fill at the **next** bar's open.
- **Synchronised multi-leg entry:** every leg must have an exact bar at the fill minute; otherwise
  `REJECTED_MISSING_LEG:<strike><type>` and **zero** legs are opened.
- **Slippage:** adverse per side, `entry * (1 ± slippage_pct)`, applied to entry and every exit.
- **Intrabar tie-break:** worst case — stop-loss executes before target on the same bar.
- **Per-leg risk:** independent SL/TP/TSL per leg; one leg exiting does **not** force-close the others.
- **Portfolio MTM SL/TP** and `move_sl_cost` supported.
- **EOD exit** at the last available bar ≤ `exit_time`; **expiry settlement** when
  `day == expiry and exit_time >= 15:25`.

**Verified (real data, 2026-04-21):** `24450CE` exited `SL_HIT` at 09:45 (−1,339.82) while `24450PE`
exited `TP_HIT` at 10:04 (+2,030.43) — independent leg exits, both recorded.
**Verified:** `+99000` offset → `REJECTED_MISSING_LEG:123100PE`, 0 trades.

### 2.4 Costs and slippage

Effective-dated statutory schedule (`nse_engine/cost_model.py`), separated from configurable brokerage:

| Regime | Options sell STT | Exercise STT (buyer) | Futures sell STT |
|---|---|---|---|
| `< 2024-10-01` | 0.0625% | 0.125% | 0.0125% |
| `2024-10-01 … 2026-03-31` | 0.10% | 0.125% | 0.02% |
| `>= 2026-04-01` | 0.15% | 0.15% | 0.05% |

Plus exchange transaction charges (NSE / BSE, effective-dated), SEBI fee ₹10/cr, stamp duty, 18% GST on
(brokerage + exchange + SEBI). Exercise STT is charged **only to the option buyer** on ITM exercise.

Every cost record carries `regime`, `exchange`, `exch_fee_verified` and `exch_fee_note`.
**Verified:** `2026-04-20 24350CE` — brokerage 40.00, STT 13.00, exchange 6.85, SEBI 0.02, stamp 0.33,
GST 8.44, total 68.63, `regime=FINANCE_ACT_2026_04`, `exch_fee_verified=true`.

### 2.5 Expiry settlement and proxy disclosure

Settlement uses the underlying **index** value, never the final option candle:

- Rule: `LAST_REGULAR_SESSION_BAR_CLOSE` — last bar with `09:15 ≤ ts_ist < 15:30` on the expiry
  `trading_day`, after deduplicating `(trading_day, ts)` rows and rejecting IST-date mismatches and
  invalid OHLC.
- **Fallback:** if the `15:29` bar is absent, the last available regular-session bar is used and the record
  reports `settlement_bar_hm` (e.g. `15:20`), `settlement_is_session_close_bar=false`,
  `settlement_fallback_used=true`. The fallback is explicit, never silent.
- **Proxy disclosure is mandatory and present on every result:**
  `settlement_disclosure = {settlement_rule, is_proxy: true,
  official_exchange_settlement_available: false, settled_legs, settlement_failures, fallback_legs,
  override_parameter, note, fallback_note}`.
- Every settlement record carries `settlement_rule`, `settlement_is_proxy`, `settlement_ts`,
  `settlement_bar_epoch`, `settlement_bar_hm`, `settlement_is_session_close_bar`,
  `settlement_fallback_used`.
- Unavailable values fail closed as `SETTLEMENT_VALUE_UNAVAILABLE` with a typed `reason`
  (`SPOT_FILE_MISSING`, `DATE_NOT_IN_DATASET`, `TRADING_DAY_MISMATCH`, `NO_VALID_OHLC_ROWS`,
  `NO_REGULAR_SESSION_BAR`). No nearby candle is substituted.
- `underlying_settle_override` is the supported path for a real official settlement value; it reports
  `settlement_rule="EXPLICIT_OVERRIDE"`, `settlement_is_proxy=false`.

**Measured correction vs the previous implementation** (which read the after-hours `15:59` tick):

| Symbol | Expiry | Before | After (15:29) | Δ |
|---|---|---|---|---|
| NIFTY | 2026-04-28 | 23,995.70 @15:59 | 24,016.50 | +20.80 |
| NIFTY | 2026-06-30 | 23,865.75 @15:59 | 23,917.75 | +52.00 |
| NIFTY | 2026-04-21 | 24,576.60 @15:59 | 24,580.60 | +4.00 |
| BANKNIFTY | 2026-06-30 | 57,542.90 @15:59 | 57,690.60 | +147.70 |

### 2.6 Margin checks

- `estimate_portfolio_margin()` computes approximate SPAN + exposure + net debit, with short-option
  hedging recognition (same-type long wings), and 100%/50% straddle recognition across CE/PE.
- Checked **once per structure at entry** against realised equity; failure records
  `REJECTED_INSUFFICIENT_MARGIN` with `required_margin` and `available_capital`, and opens nothing.
- `margin_summary` reports `starting_capital`, `ending_available_capital`, `peak_margin_used`,
  `margin_rejections`, `settlement_failures`, `is_approximation: true`,
  `margin_model: APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA`, the disclaimer, and
  `margin_release_semantics`.

**Verified:** `2026-04-28` 0DTE straddle rejected at capital ₹2,00,000
(`required 311,205.29` vs `available 200,000.00`); the same structure passes at ₹5,00,000 with
`peak_margin_used 311,205.29`.

**This is not historical SPAN.** See `docs/NSE_REMAINING_LIMITATIONS.md` §2.

### 2.7 Trade ledger, P&L and reconciliation

- One ledger record per closed leg (entry/exit price, time, reason, qty, lot size, gross, cost breakdown,
  net, margin, estimated IV/delta, liquidity state).
- One ledger record per settled leg (`EXPIRY_SETTLEMENT`), including `underlying_settle_px`,
  `intrinsic_value`, `exercised`, gross, costs, net and the full settlement disclosure fields.
- **Unsettled legs are never dropped:** recorded in `unsettled_legs`, surfaced as
  `SETTLEMENT_VALUE_UNAVAILABLE:<leg>` in `rejected_structures`, and counted in
  `metrics.settlement_failures` and `coverage_report.unsettled_leg_count`.
- `reconciliation` block on every run: `trade_net_pnl`, `settlement_net_pnl`, `combined_net_pnl`,
  `metrics_net_pnl`, `capital_delta`, `unsettled_legs`, `reconciles`.
- Metrics report **trade-level** (`wins`, `losses`, `win_rate`, `expectancy_inr`, `avg_win_inr`,
  `avg_loss_inr`, `profit_factor`) and **day-level** (`day_win_rate_pct`, `expectancy_per_day_inr`,
  `avg_day_win_inr`, `avg_day_loss_inr`) conventions separately, so `win_rate == wins/(wins+losses)`.

**Verified (reconciliation identity holds exactly):**

| Run | trade net | settlement net | combined | metrics net | capital delta | reconciles |
|---|---|---|---|---|---|---|
| 9-day straddle `2026-04-20→30` | −18,546.80 | 0.00 | −18,546.80 | −18,546.80 | −18,546.80 | `true` |
| 0DTE `2026-04-28` (no SL) | 0.00 | +2,061.45 | +2,061.45 | +2,061.45 | +2,061.45 | `true` |

0DTE detail: `24100CE` SELL expired OTM worthless (+3,600.95); `24100PE` SELL settled ITM
(intrinsic 83.50, −1,539.50); net +2,061.45, costs 87.72, `settlement_failures: 0`.

### 2.8 Duplicate-record handling (consistent across all paths)

159 of 477 option files contain **exact duplicate 1-minute rows** (e.g. `NIFTY/2021-12-02.parquet`
= 519,232 rows / 269,080 distinct). Deduplication is applied **before** any aggregation or use in:

| Path | Dedup key | Tie-break |
|---|---|---|
| `query_chart_candles` | `symbol, expiry, strike, option_type, trading_day, ts_utc` | volume ↓, OI ↓, close ↓, high ↓, low ↑, open ↓ |
| `load_spot_bars` | `symbol, trading_day, ts_utc` | close ↓, high ↓, low ↑, open ↓ |
| `load_day_option_bars` | `symbol, expiry, strike, option_type, trading_day, ts_utc` | volume ↓, OI ↓, close ↓ |
| `get_expiry_settlement_spot` | `trading_day, ts_utc` | close ↓ |

Volume is therefore never double-counted. Measured on `NIFTY 17500CE 2021-12-01`:
raw 752 rows / 147,861,904 volume vs deduplicated 376 / 73,930,952 → **2.00× inflation removed**.
Conflicting-OHLC duplicates are detected and logged (`dedup_audit.conflicting_ohlc_duplicates`) and
resolved deterministically; they are never silently merged.

### 2.9 Explicit failure on missing or unsupported data

| Condition | Behaviour |
|---|---|
| Dated futures requested | `DataUnavailableError` — spot-proxy substitution disabled |
| Option expiry file absent | `FileNotFoundError` → HTTP 404 |
| Strike/leg series absent at fill minute | `REJECTED_MISSING_LEG:<leg>`, 0 legs opened |
| Option price ≤ ₹0.50 | `REJECTED_ILLIQUID_PRICE:<leg>` |
| No spot data in range | `ValueError("No spot data …")` |
| Settlement value unavailable | `SETTLEMENT_VALUE_UNAVAILABLE` + typed `reason` |
| Naive Parquet timestamp | `TemporalContractError(AMBIGUOUS_NAIVE_TIMESTAMP)` → HTTP 422, fail closed |
| Unsupported timestamp type | `TemporalContractError(UNSUPPORTED_TIMESTAMP_TYPE)` → HTTP 422 |
| Invalid OHLC row | quarantined at catalog build and excluded from charts/bars/settlement |

### 2.10 Authentication and account isolation

`/api/chart/candles`, `/api/fno/data-audit`, `/api/fno/contracts`, `/api/fno/jobs*` and
`/api/builder/templates` all require a token (`ADMIN_API_TOKEN` or a per-account token from
`MULTIBOT_API_TOKENS`) and pass the same-origin guard. Jobs are owned by `owner_account_id`; cross-account
read/cancel returns `403 FORBIDDEN`. State-mutating routes use the constant-time admin guard.

**Verified:** unauthenticated → 401; invalid token → 401; cross-origin → 403 `CROSS_ORIGIN`;
customer B on customer A's job → 403 `FORBIDDEN`; admin → 200.

---

## 3. What is NOT implemented

| Item | Status | Behaviour |
|---|---|---|
| **NSE/BSE dated futures backtesting** | **NOT IMPLEMENTED** | `data/fno/futures/` does not exist (0 files). `run_futures_backtest()` always raises `DataUnavailableError`. No spot or options substitution is performed. |
| **Historical SPAN margin** | **NOT AVAILABLE** | No historical SPAN parameter files in the dataset. Approximate model only, always labelled. |
| **Official exchange settlement price** | **NOT AVAILABLE** | Dataset has 1-minute index OHLC only. Settlement is an explicit proxy. |
| **Intraday re-margin / partial-leg margin release** | **NOT IMPLEMENTED** | Margin is evaluated once at entry; released on full position close. |
| **Assignment / delivery physical settlement** | **NOT APPLICABLE** | Index options are cash-settled European. |
| **Multi-account portfolio netting of margin** | **NOT IMPLEMENTED** | Each structure is margined independently. |

---

## 4. Known limitations

Full detail: `docs/NSE_REMAINING_LIMITATIONS.md`. Summary:

1. Settlement is a **proxy**, not an official exchange settlement price.
2. Margin is **approximate**; no historical SPAN.
3. Dataset is **non-current** and **CC-BY-NC-4.0** (`NON_COMMERCIAL_RESTRICTED`).
4. SENSEX spot coverage ends **2026-07-02**; later SENSEX expiries cannot be settled (fail closed).
5. Pre-Oct-2024 BSE option exchange fee is an **unverified slab approximation**.
6. Option coverage is partial — illiquid/far strikes are sparse or absent, causing atomic rejections.
7. Estimated IV/delta are **model estimates**, not exchange-observed Greeks.
8. No slippage/liquidity impact model beyond a fixed percentage.

---

## 5. Test and CI evidence

### 5.1 Local (Oracle ARM64, `TZ=UTC`)

```
ruff check .                          -> All checks passed!
python -m compileall -q .             -> exit 0
python -c 'import main, supabase_db'  -> imports ok
node --check static/app.js            -> exit 0 (node v26.14.0)
pytest (3.12)                         -> 635 collected, 0 failed, 0 errors, 2 skipped
```

JUnit: `tests="635" failures="0" errors="0" skipped="2"` (67.998 s).

### 5.2 CI

GitHub Actions on the final commit, both interpreters, including gitleaks, ruff, pip-audit, compileall,
import checks, full pytest and the PostgreSQL migration/adapter suite. See §7 for the exact run.

### 5.3 Deterministic NSE test coverage

| File | Tests | Covers |
|---|---|---|
| `tests/test_nse_expiry_settlement_rule.py` | 15 | closing bar, after-hours ignored, fallback + flag, session-close-bar-not-fallback, no-session-bar, invalid OHLC, trading-day mismatch, absent date, missing file, ledger propagation, typed unavailable reason, override, symbol-agnostic |
| `tests/test_nse_duplicate_rows.py` | 5 | exact duplicates, conflicting duplicates, strike/CE/PE separation, pagination stability, `load_day_option_bars` |
| `tests/test_nse_options_metrics.py` | 6 | metric conventions, monthly selection, reconciliation identity, unsettled-leg surfacing, disclosure block |
| `tests/test_nse_time_contract.py` | 6 | tz-aware/naive contract, session bounds, weekly anchoring, host-TZ independence |
| `tests/test_nse_real_data_acceptance.py` | 4 | real spot/option time contract, real settlement reconciliation (2 expiries), SENSEX out-of-coverage fail-closed |
| `tests/test_nse_margin.py`, `test_nse_execution_atomicity.py`, `test_nse_settlement.py`, `test_nse_cost_model.py`, `test_nse_contract_specs.py`, `test_chart_api_pagination.py` | — | margin gate, atomic multi-leg, settlement maths, cost regimes, lot sizes, chart pagination/auth |

### 5.4 Real-data acceptance (stored dataset only)

| Test | Result |
|---|---|
| 9-day multi-leg straddle `2026-04-20→30` | 18 trades, net −18,546.80, reconciles, peak margin 332,918.19, 0.93 s |
| 0DTE settlement `2026-04-28` | 2 settlements, net +2,061.45, reconciles, `settlement_failures 0` |
| Insufficient margin | rejected at 311,205.29 vs 200,000 |
| Missing leg | `REJECTED_MISSING_LEG:123100PE`, 0 trades |
| Futures request | `DataUnavailableError` |
| Duplicate volume | 2.00× inflation removed |
| Peak RSS | 199.8 MB |

---

## 6. Acceptance decisions

| Question | Answer |
|---|---|
| **Is the NSE options engine accepted?** | **YES** — for research and paper testing on this dataset, with the proxy-settlement and approximate-margin disclosures treated as binding. |
| **Is the NSE futures engine accepted?** | **NO** — not implemented. No dated futures data exists and no futures execution engine exists. It fails closed by design. |
| **Is the system suitable for research?** | **YES** — with the limitations in §4 read as part of the result interpretation. |
| **Is the system suitable for paper testing?** | **YES** — options only. Paper results inherit the proxy settlement and approximate margin. |
| **Is the system suitable for commercial operation?** | **NO** — the dataset is CC-BY-NC-4.0 (`NON_COMMERCIAL_RESTRICTED`), non-current, has no official settlement values and no historical SPAN parameters. Commercial use requires a licensed data feed and an official SPAN/settlement source. |

---

## 7. Final commit and CI

| Item | Value |
|---|---|
| Branch | `fix/nse-chart-time-contract` |
| Final implementation commit (code + docs) | `6b21dd4e3e4e51fe4676e55866a2f34857f0b136` |
| Parent | `673aed5e5f6c4f2f74dd27f9791fe4c87f600f95` |
| `origin/main` | `1c1899c1171def2266db335c1eda8c1d5eb1066a` — **not merged** |
| CI run | `48098400952` — **success** |
| CI jobs | `test (3.11)` success · `test (3.12)` success |
| CI URL | https://github.com/shauryananda33-gif/Multibot/actions/runs/48098400952 |

> [!NOTE]
> §7 was completed in a **docs-only follow-up commit** made after CI for `6b21dd4` passed. That
> follow-up changes no code, no test and no configuration; it only fills in this table. The
> code-bearing commit for this delivery is `6b21dd4e3e4e51fe4676e55866a2f34857f0b136`.

---

## 8. Operational statement

No merge to `main`. No deployment to Oracle. No production service restart. No production configuration or
credential change. No raw historical data modified. No market-data API added. No test weakened or deleted.
