# NSE Historical Data Timestamp & Session Contract

## 1. Source Schema & Timezone Interpretation
- **Observed Production Dataset (`data/fno/index/*.parquet`, `data/fno/options/*/*.parquet`)**:
  - Physical/logical Parquet timestamp type across all 480 files (`3` index + `477` options): **`timestamp[ns, tz=+05:30]`** (DuckDB **`TIMESTAMP WITH TIME ZONE`**).
  - Interpreted via `nse_data/time_contract.py::inspect_parquet_timestamp_contract()` as `SourceTimeConvention.TZ_AWARE`, preserving the exact absolute instant.
- **Timezone-Naive Input Handling**:
  - Naive `TIMESTAMP` columns **fail closed** with `TemporalContractError(code="AMBIGUOUS_NAIVE_TIMESTAMP")` unless an explicit `SourceTimeConvention.NAIVE_IST` or `SourceTimeConvention.NAIVE_UTC` contract is provided.
  - Unsupported column types (e.g., `VARCHAR` or missing `timestamp`) fail closed with diagnostics (`file_path`, `column_type`, `is_tz_aware`, `remediation_hint`).

## 2. Canonical Internal UTC & IST Display Semantics
- DuckDB connections (`open_duckdb()`) run in canonical **`UTC`**.
- All internal comparisons, `trading_day` cross-checks, intraday bucketing, and `before_ts` pagination cursors use **UTC epoch seconds** (`BIGINT`).
- Chart UI: the Chart tab (`static/chart_pro.js`, vendored openalgo-charts engine) sets `timezone: 'Asia/Kolkata'` on the chart and the legacy panels (`static/chart_terminal.js`) convert epoch seconds to **`Asia/Kolkata` (`+05:30`)** for display.

## 3. Authoritative `trading_day` & Regular Session Bounds
- `trading_day` (`YYYY-MM-DD`) is the authoritative exchange session date.
- Every normalized timestamp's `Asia/Kolkata` calendar date must equal `trading_day`; mismatches are rejected and counted in `session_audit.date_mismatch_rows`.
- **Regular NSE Session (`09:15-15:29 IST`)**: Only bars with `09:15:00 <= ts_ist < 15:30:00` are included in regular chart candles and intraday backtest bars. Pre-open (`< 09:15`, e.g., `09:07` ticks) and post-close (`>= 15:30`, e.g., `15:30`/`15:31` closing ticks) are excluded from chart bars and reported in `session_audit`.
- **Expiry settlement (`get_expiry_settlement_spot`)**: uses the **last bar whose IST timestamp is inside the regular session** (`09:15:00 <= ts_ist < 15:30:00`) on `expiry_date`, after removing duplicate `(trading_day, ts)` rows, rejecting rows whose IST date differs from `trading_day`, and rejecting invalid OHLC. Post-close ticks (`15:30`–`15:59`) are excluded.
  - The dataset stores **no official exchange settlement/closing index value**, so the resolved value is always reported as an explicit proxy: `settlement_rule="LAST_REGULAR_SESSION_BAR_CLOSE"`, `settlement_is_proxy=true`, plus `settlement_ts`, `settlement_bar_epoch`, `settlement_bar_hm` and `duplicate_rows_removed`.
  - **Fallback when the 15:29 bar is missing.** If the `15:29` IST bar is absent (truncated or partially recorded session) the last available regular-session bar is used, and the result reports `settlement_bar_hm` (e.g. `15:20`), `settlement_is_session_close_bar=false` and `settlement_fallback_used=true`. The fallback is never silent.
  - When no eligible bar exists the resolver returns `available=false` with a typed `reason` (`SPOT_FILE_MISSING`, `DATE_NOT_IN_DATASET`, `TRADING_DAY_MISMATCH`, `NO_VALID_OHLC_ROWS`, `NO_REGULAR_SESSION_BAR`). Settlement then fails closed as `SETTLEMENT_VALUE_UNAVAILABLE`; no price is invented and no nearby candle is silently substituted.
  - `underlying_settle_override` remains the supported path for real official settlement values (`settlement_rule="EXPLICIT_OVERRIDE"`, `settlement_is_proxy=false`).

## 3a. Raw-row duplicate semantics
- Part of the stored option dataset contains **exact duplicate 1-minute rows** (159 of 477 files; e.g. `NIFTY/2021-12-02.parquet` = 519,232 rows / 269,080 distinct).
- Every query path (`query_chart_candles`, `load_spot_bars`, `load_day_option_bars`, `get_expiry_settlement_spot`) deduplicates on the full contract identity before aggregating, so volume is never double-counted.
- `get_data_audit_summary()["row_count_semantics"]` states that manifest counts are raw-row counts and therefore include those duplicates.

## 4. Intraday, Daily & Weekly Bucketing
- **Intraday (`1m, 3m, 5m, 15m, 30m, 1h`)**: Anchored to `09:15:00+05:30` of each `trading_day` (`1h` bars start at `09:15, 10:15, 11:15, 12:15, 13:15, 14:15, 15:15` IST).
- **Daily (`1d`)**: Anchored to `09:15:00+05:30` of each `trading_day`.
- **Weekly (`1w`)**: Anchored to the **first actual `trading_day`'s `09:15:00+05:30`** in that ISO week (never a non-trading holiday Monday).

## 5. Deterministic CI vs Real-Dataset Acceptance
- **Deterministic CI Unit Suite**: `tests/test_nse_time_contract.py` and `tests/test_chart_api_pagination.py` always use self-contained `TIMESTAMPTZ` synthetic Parquet fixtures.
- **Opt-In Real-Data Acceptance**: `tests/test_nse_real_data_acceptance.py` runs against `data/fno/` when present on VM and skips cleanly when private Parquet files are absent in CI.
