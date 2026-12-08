# NSE Data Coverage & Provenance

Read-only description of the historical dataset the NSE backtesting engine consumes.
No file described here was modified, rewritten or regenerated during this delivery.

---

## 1. Provenance and licence

| Field | Value |
|---|---|
| Source | `thetrademarkk/india-index-options-1m` |
| Licence | `CC-BY-NC-4.0` |
| Usage tier | `NONCOMMERCIAL_RESTRICTED` |
| Commercial clearance required | `true` |
| Attribution | `thetrademarkk/india-index-options-1m (CC-BY-NC-4.0)` |
| Current dataset | `false` |
| Dataset root | `data/fno/` |
| Catalog artifact | `data/fno_catalog.duckdb` (~2.01 MB, gitignored, derived) |

These values are emitted by the catalog itself (`nse_data/catalog.py`, `DATASET_LICENCE`) and are
returned by the data-audit API, so they travel with every result rather than living only in docs.

Dataset README (`data/fno/README.md`) states the data is **educational use only** and must be
verified against official exchange data before being relied on.

**No external market-data API is used anywhere in this system.** No data is downloaded at backtest
time, no synthetic candles are generated, and raw Parquet files are never modified. The catalog is a
derived DuckDB artifact and can be rebuilt with `build_or_refresh_catalog(force=True)`.

---

## 2. Physical schema

All **480** Parquet files (3 index spot + 477 options) store the timestamp column as
`timestamp[ns, tz=+05:30]`, i.e. DuckDB `TIMESTAMP WITH TIME ZONE`. **Zero naive timestamp columns**
were found.

### Index spot — `data/fno/index/<SYMBOL>.parquet`

| Column | Type | Notes |
|---|---|---|
| `timestamp` | `TIMESTAMP WITH TIME ZONE` | `+05:30` (Asia/Kolkata) |
| `open` | `DOUBLE` | |
| `high` | `DOUBLE` | |
| `low` | `DOUBLE` | |
| `close` | `DOUBLE` | |
| `volume` | `BIGINT` | always `0` for index spot |
| `trading_day` | `DATE` | authoritative exchange session date |
| `symbol` | `VARCHAR` | |

### Options — `data/fno/options/<SYMBOL>/<YYYY-MM-DD>.parquet`

Spot columns plus:

| Column | Type | Notes |
|---|---|---|
| `open_interest` | `BIGINT` | |
| `strike` | `DOUBLE` | |
| `option_type` | `VARCHAR` | `CE` / `PE` |
| `expiry` | `DATE` | contract expiry |

Contract identity used for deduplication and joins:
`(symbol, expiry, strike, option_type, trading_day, timestamp)`.

---

## 3. Coverage — index spot

| Symbol | Files | Rows | Trading days | First day | Last day | Duplicate keys |
|---|---|---|---|---|---|---|
| NIFTY | 1 | 486,050 | 1,262 | 2021-05-24 | 2026-07-02 | 0 |
| BANKNIFTY | 1 | 486,861 | 1,264 | 2021-05-27 | 2026-07-02 | 0 |
| SENSEX | 1 | 364,715 | 939 | 2022-09-01 | 2026-07-02 | 0 |

Spot `volume` is `0` on **100 %** of rows: an index spot series carries no traded volume. The engine
therefore never derives volume-based signals from index spot.

---

## 4. Coverage — options

| Symbol | Files | Rows | Expiry range |
|---|---|---|---|
| NIFTY | 267 | — | 2021-05-27 → 2026-08-04 |
| BANKNIFTY | 62 | — | 2021-05-27 → 2026-07-28 |
| SENSEX | 148 | — | 2023-08-11 → 2026-07-30 |
| **Total** | **477** | **168,152,401** | |

Option files are partitioned by **trade date** (one file per symbol per trading day), each containing
all expiries, strikes and both option types observed that day.

### Coverage asymmetry (important)

- **SENSEX spot ends 2026-07-02**, but SENSEX option expiries extend to **2026-07-30**. Expiries after
  the last spot date cannot be settled and fail closed with `DATE_NOT_IN_DATASET`. This is a data
  limitation, not an engine defect.
- Strike/expiry density is **non-uniform**: liquid near-the-money weekly contracts are dense, far
  strikes and far expiries are sparse. Missing legs cause atomic rejection of the whole basket.

---

## 5. Data-quality facts (measured, read-only)

| Fact | Value |
|---|---|
| Files with post-15:30 rows | NIFTY 1,257/1,262 · BANKNIFTY 1,258/1,264 · SENSEX 934/939 |
| Option files containing exact duplicate rows | **159 / 477** (318 clean) |
| Worst duplicate file | `NIFTY/2021-12-02.parquet` — 519,232 rows / 269,080 distinct (250,152 dup rows, 48.2 %) |
| Conflicting-OHLC duplicate keys in spot | **0** |
| Volume inflation from duplicates (measured) | `NIFTY 17500CE 2021-12-01`: raw 752 rows / 147,861,904 vol → dedup 376 rows / 73,930,952 vol = **exactly 2.00×** |
| Quarantined rows | BANKNIFTY 1 (`NON_POSITIVE_PRICE`), SENSEX 10 (`NON_POSITIVE_PRICE`) |

### Duplicate handling

Every read path deduplicates on the full contract identity **before** timeframe aggregation:

- `query_chart_candles` (chart candles)
- `load_spot_bars` (execution bars)
- `load_day_option_bars` (option bars)
- `get_expiry_settlement_spot` (settlement)

Duplicate selection is deterministic. Conflicting duplicates are detected and reported through the
existing audit/logging path rather than silently dropped. Manifest row counts remain **raw-row
counts**; `get_data_audit_summary()["row_count_semantics"]` states this explicitly.

### Post-close rows

Rows at or after `15:30` IST exist on almost every trading day. They are excluded from chart candles,
from intraday backtest bars and from expiry settlement, and are counted in `session_audit` /
`post_session_rows` so the exclusion is auditable.

---

## 6. Data the dataset does NOT contain

Stated explicitly so no downstream claim can overreach:

1. **No dated futures.** `data/fno/futures/` **does not exist** (0 files). The futures engine is
   therefore NOT IMPLEMENTED and refuses to run.
2. **No official exchange settlement or closing index value.** Expiry settlement is a documented
   proxy (`LAST_REGULAR_SESSION_BAR_CLOSE`, `settlement_is_proxy=true`).
3. **No historical SPAN / ELM margin parameters.** Margin is approximated and labelled
   `APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA`.
4. **No order book, depth, tick-by-tick or trade-print data.** Slippage is a fixed percentage model.
5. **No exchange-published Greeks or volatility surface.** IV/delta are model estimates.
6. **No single-stock derivatives.** Index derivatives only.
7. **No corporate-action, dividend or interest-rate data.**

---

## 7. Reproduction

```bash
# Rebuild the derived catalog from the stored Parquet files (raw data untouched)
python -c "from nse_data.catalog import build_or_refresh_catalog; build_or_refresh_catalog(force=True)"

# Inspect coverage / licence / duplicate semantics
python -c "from nse_data.catalog import get_data_audit_summary; import json; print(json.dumps(get_data_audit_summary(), indent=2, default=str))"

# Real-data acceptance (skips cleanly when the private dataset is absent)
pytest tests/test_nse_real_data_acceptance.py -q
```

Measured on the Oracle ARM64 target: catalog build over 477 files takes **27.9 s**; a 9-day
multi-leg backtest takes **0.93 s** with peak RSS **199.8 MB**.
