"""Canonical NSE F&O DuckDB + Parquet data catalog and session-aligned chart queries."""
from nse_data.catalog import (
    DATASET_PROVENANCE,
    SUPPORTED_SYMBOLS,
    TIMEFRAME_SECONDS,
    build_or_refresh_catalog,
    get_data_audit_summary,
    get_expiry_settlement_spot,
    list_option_contracts,
    load_day_option_bars,
    load_spot_bars,
    open_duckdb,
    query_chart_candles,
)
from nse_data.time_contract import (
    ParquetTimeContract,
    SourceTimeConvention,
    TemporalContractError,
    inspect_parquet_timestamp_contract,
)

__all__ = [
    "DATASET_PROVENANCE",
    "ParquetTimeContract",
    "SUPPORTED_SYMBOLS",
    "SourceTimeConvention",
    "TIMEFRAME_SECONDS",
    "TemporalContractError",
    "build_or_refresh_catalog",
    "get_data_audit_summary",
    "get_expiry_settlement_spot",
    "inspect_parquet_timestamp_contract",
    "list_option_contracts",
    "load_day_option_bars",
    "load_spot_bars",
    "open_duckdb",
    "query_chart_candles",
]
