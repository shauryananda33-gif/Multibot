# NSE Backtesting — Remaining Limitations

This document lists every limitation that remains in the delivered NSE backtesting system.
Nothing here is worked around, hidden or estimated away at runtime: each limitation is either
surfaced as an explicit field on the API result, or the operation fails closed with a typed error.

Baseline: branch `fix/nse-chart-time-contract`, parent `1c1899c1171def2266db335c1eda8c1d5eb1066a`.

---

## 1. Expiry settlement is a proxy, not an official exchange settlement price

**Status:** accepted limitation, explicitly disclosed on every result.

The stored dataset contains **1-minute index OHLC bars only**. It contains **no official exchange
settlement price, no closing index value and no final-settlement tick**. Therefore the expiry
settlement value used by the options engine is *derived*, and it is always labelled as derived.

| Field | Value | Meaning |
|---|---|---|
| `settlement_rule` | `LAST_REGULAR_SESSION_BAR_CLOSE` | close of the last regular-session bar on expiry day |
| `settlement_is_proxy` | `true` | the value is not an official exchange settlement price |
| `official_exchange_settlement_available` | `false` | the dataset cannot supply an official value |
| `settlement_bar_hm` | e.g. `15:29`, `15:20` | IST clock time (`HH:MM`) of the bar actually used |
| `settlement_is_session_close_bar` | `true`/`false` | whether the used bar is the `15:29` session-close bar |
| `settlement_fallback_used` | `true`/`false` | `true` when the `15:29` bar was absent |

### Fallback behaviour when the 15:29 bar is missing

If the `15:29` IST bar is absent for the expiry date (truncated or partially recorded session), the
resolver uses the **last available regular-session bar** and reports it honestly:

- `settlement_bar_hm` reports the bar actually used (for example `15:20`).
- `settlement_is_session_close_bar` is `false`.
- `settlement_fallback_used` is `true`.
- `settlement_fallback_note` carries the human-readable explanation.

The fallback is **never silent**. A caller can reject any fallback-settled leg by testing
`settlement_fallback_used`.

### Session filtering

Only bars with `09:15:00 <= ts_ist < 15:30:00` on `expiry_date` are eligible. Post-close ticks
(`15:30`–`15:59`, which exist on 1,257/1,262 NIFTY days) are excluded. Each resolution reports
`post_session_rows` so the exclusion is auditable.

### Fail-closed behaviour

When no eligible bar exists the resolver returns `available=false` with a typed `reason` and
settlement fails as `SETTLEMENT_VALUE_UNAVAILABLE`. No price is invented and no nearby candle from
another date is substituted. Typed reasons:

`SPOT_FILE_MISSING`, `DATE_NOT_IN_DATASET`, `TRADING_DAY_MISMATCH`, `NO_VALID_OHLC_ROWS`,
`NO_REGULAR_SESSION_BAR`.

### Supported override

`underlying_settle_override` remains the supported path for a real official settlement value. When
supplied, the result reports `settlement_rule="EXPLICIT_OVERRIDE"` and `settlement_is_proxy=false`.

### Dataset-level warning

`data/fno/README.md` states the dataset is for **educational use only** and must be verified against
official exchange data before relying on it. That warning applies directly to this proxy.

---

## 2. Margin is approximate — never historical SPAN

**Status:** accepted limitation, explicitly disclosed.

`nse_engine/margin.py` computes margin from a documented approximation:

```
base_rate = max(0.05 * spot, (span_pct + 0.02) * spot - 0.5 * OTM_amount)
```

with `span_pct` per index and spread-wing hedging credit. Every margin result carries:

```
margin_model = "APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA"
```

Consequences, all of which are real limitations:

- **No historical SPAN parameter files exist in the dataset.** The system therefore cannot and does
  not claim SPAN accuracy. The disclaimer string is returned with the margin figures.
- Margin is checked **once at entry** for the whole basket. There is **no intraday re-margin**, no
  mark-to-market margin call and no volatility-based SPAN recalculation during the session.
- Margin is released **only when the entire position is closed**. Closing one leg of a multi-leg
  spread does **not** release margin for that leg.
- There is **no multi-account margin netting** and no cross-product (options + futures) netting.
- Insufficient margin causes an **atomic rejection** of the whole basket
  (`REJECTED_INSUFFICIENT_MARGIN`) with `margin_required` and `available_capital` reported; no
  partial basket is executed.

---

## 3. NSE / BSE dated futures — NOT IMPLEMENTED

**Status:** NOT IMPLEMENTED. Reported as such; never simulated.

- `data/fno/futures/` **does not exist** in the dataset (0 files).
- `nse_engine/futures.py::run_futures_backtest()` always raises `DataUnavailableError`. It never
  substitutes index spot candles or option prices for futures P&L, because that would produce
  financially false results ("Spot-proxy substitution is disabled to preserve financial accuracy").
- Even if dated futures files were present, the runner still raises: a contract-master roll mapping
  is required and is not part of this delivery.
- Therefore: **the futures engine is not accepted for any purpose.**

---

## 4. Dataset licence restricts commercial use

**Status:** accepted limitation, machine-readable on the catalog.

| Field | Value |
|---|---|
| `licence` | `CC-BY-NC-4.0` |
| `usage_tier` | `NONCOMMERCIAL_RESTRICTED` |
| `commercial_clearance_required` | `true` |
| `attribution` | `thetrademarkk/india-index-options-1m (CC-BY-NC-4.0)` |
| `is_current_dataset` | `false` |

The dataset is **non-commercial (NC)** and **not current** (index spot ends 2026-07-02; option
expiries reach 2026-08-04). Commercial operation requires a separate licence and a current data
feed. See `docs/NSE_DATA_COVERAGE_AND_PROVENANCE.md`.

---

## 5. Coverage gaps and sparse contracts

**Status:** accepted limitation, fails closed.

- **SENSEX spot ends 2026-07-02** while SENSEX option expiries reach **2026-07-30**. Any SENSEX
  expiry after the last spot date fails closed with `DATE_NOT_IN_DATASET`; it is not extrapolated.
- **Option coverage is partial.** Illiquid and far strikes are sparse or absent on some days. A
  requested leg whose contract has no bar on the entry day causes an **atomic rejection**
  (`REJECTED_MISSING_LEG:<contract>`) of the whole basket; the engine never fills a leg from a
  nearby strike, a nearby date or a synthetic price.
- **SENSEX option history starts 2023-08-11**, NIFTY/BANKNIFTY 2021-05-27. Requests before those
  dates fail closed.

---

## 6. BSE option exchange fee before Oct 2024 is an unverified approximation

**Status:** accepted limitation, flagged on every cost breakdown.

For SENSEX options dated **before October 2024**, the BSE exchange transaction charge used a
monthly broker turnover slab structure (₹500–₹4,950 per crore) that cannot be reconstructed from
the available data. The cost model therefore returns:

```
exch_fee_verified = false
exch_fee_note     = "UNVERIFIED_SLAB_APPROXIMATION: pre-Oct 2024 BSE used broker monthly turnover slabs"
```

Post-Oct-2024 BSE (`VERIFIED_BSE_TRUE_TO_LABEL_FLAT_3250_PER_CR`) and NSE
(`VERIFIED_NSE_PREMIUM_TURNOVER_RATE`) are verified. Consumers must check `exch_fee_verified`
before treating BSE pre-Oct-2024 costs as exact.

---

## 7. IV and delta are model estimates, not exchange-observed Greeks

**Status:** accepted limitation.

Implied volatility and delta are produced by a pure-Python Black-Scholes bisection solver
(`scipy` is not installed on the Oracle ARM64 target). They are **model estimates** derived from the
stored option close and the stored index spot. They are **not** exchange-published Greeks and are
**not** calibrated to a volatility surface. Use them for relative comparison, not for risk-system
substitution.

---

## 8. Slippage is a fixed percentage, not a market-impact model

**Status:** accepted limitation.

Slippage is applied as a fixed percentage of the fill price per side. There is **no order-book
model, no depth model, no participation-rate model and no latency model**. For illiquid strikes the
modelled slippage will understate real execution cost. `nse_engine/execution.py` reports the applied
slippage per leg so the assumption is visible in every trade record.

---

## 9. No assignment, delivery or physical settlement

**Status:** not applicable to the instrument set, documented for completeness.

NSE/BSE **index** options are cash-settled European options. The engine models expiry as
`EXPIRED_OTM_WORTHLESS` or `SETTLED_ITM_EXERCISED` with an intrinsic-value cash settlement. There is
**no assignment**, **no delivery**, **no early exercise** and **no stock-option path**. Single-stock
options are not part of this delivery.

---

## 10. PostgreSQL adapter verified in CI only

**Status:** accepted limitation of the verification environment.

The PostgreSQL persistence adapter and its migration are covered by the test suite, but **no
PostgreSQL instance runs on the Oracle VM**, so the delivered environment exercises the SQLite path.
PostgreSQL behaviour is verified by tests, not by a live deployment.

---

## 11. Raw-row duplicate records in the source data

**Status:** handled everywhere, but the manifest counts stay raw.

159 of 477 option Parquet files contain **exact duplicate 1-minute rows**
(`NIFTY/2021-12-02.parquet`: 519,232 raw rows / 269,080 distinct). Every query path
(`query_chart_candles`, `load_spot_bars`, `load_day_option_bars`, `get_expiry_settlement_spot`)
deduplicates on the full contract identity before aggregating, so volume is not double-counted and
OHLC is not corrupted. Measured effect: `NIFTY 17500CE 2021-12-01` raw volume 147,861,904 vs
deduplicated 73,930,952 — exactly 2.00×.

Residual limitation: `get_data_audit_summary()["row_count_semantics"]` states that manifest row
counts are **raw-row counts** and therefore include those duplicates. Consumers comparing manifest
counts to query results must account for this.

---

## 12. Runtime environment constraints

**Status:** operational note.

The target is a 1 vCPU / 5.8 GiB Oracle ARM64 VM with no swap. Measured peaks:

| Operation | Runtime | Peak RSS |
|---|---|---|
| Catalog build (477 files) | 27.9 s | — |
| 9-day straddle backtest (18 trades) | 0.93 s | 199.8 MB |

DuckDB is constrained to `memory_limit=1536MB`, `threads=1`, `temp_directory` 4 GB. Large
multi-symbol concurrent backtests will serialise; memory is bounded by design.
