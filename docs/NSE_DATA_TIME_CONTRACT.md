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
- Chart UI (`static/chart_terminal.js`) converts epoch seconds to **`Asia/Kolkata` (`+05:30`)** for display.

## 3. Authoritative `trading_day` & Regular Session Bounds
- `trading_day` (`YYYY-MM-DD`) is the authoritative exchange session date.
- Every normalized timestamp's `Asia/Kolkata` calendar date must equal `trading_day`; mismatches are rejected and counted in `session_audit.date_mismatch_rows`.
- **Regular NSE Session (`09:15-15:29 IST`)**: Only bars with `09:15:00 <= ts_ist < 15:30:00` are included in regular chart candles and intraday backtest bars. Pre-open (`< 09:15`, e.g., `09:07` ticks) and post-close (`>= 15:30`, e.g., `15:30`/`15:31` closing ticks) are excluded from chart bars and reported in `session_audit`.
- Expiry-day official index settlement (`get_expiry_settlement_spot`) uses the final valid closing tick on `expiry_date` where `ist_day == trading_day`.

## 4. Intraday, Daily & Weekly Bucketing
- **Intraday (`1m, 3m, 5m, 15m, 30m, 1h`)**: Anchored to `09:15:00+05:30` of each `trading_day` (`1h` bars start at `09:15, 10:15, 11:15, 12:15, 13:15, 14:15, 15:15` IST).
- **Daily (`1d`)**: Anchored to `09:15:00+05:30` of each `trading_day`.
- **Weekly (`1w`)**: Anchored to the **first actual `trading_day`'s `09:15:00+05:30`** in that ISO week (never a non-trading holiday Monday).

## 5. Deterministic CI vs Real-Dataset Acceptance
- **Deterministic CI Unit Suite**: `tests/test_nse_time_contract.py` and `tests/test_chart_api_pagination.py` always use self-contained `TIMESTAMPTZ` synthetic Parquet fixtures.
- **Opt-In Real-Data Acceptance**: `tests/test_nse_real_data_acceptance.py` runs against `data/fno/` when present on VM and skips cleanly when private Parquet files are absent in CI.
