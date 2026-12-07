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

__all__ = [
    "DATASET_PROVENANCE",
    "SUPPORTED_SYMBOLS",
    "TIMEFRAME_SECONDS",
    "build_or_refresh_catalog",
    "get_data_audit_summary",
    "get_expiry_settlement_spot",
    "list_option_contracts",
    "load_day_option_bars",
    "load_spot_bars",
    "open_duckdb",
    "query_chart_candles",
]
