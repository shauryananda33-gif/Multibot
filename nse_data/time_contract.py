"""Canonical NSE/BSE historical timestamp normalization and session contract.

Establishes one shared temporal boundary from Parquet schema inspection through
UTC instant normalization, trading_day cross-checking, regular NSE session
filtering (09:15-15:29 IST), and exchange-calendar-aware bucketing.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import duckdb


class SourceTimeConvention(str, Enum):
    TZ_AWARE = "TZ_AWARE"
    NAIVE_IST = "NAIVE_IST"
    NAIVE_UTC = "NAIVE_UTC"


class TemporalContractError(ValueError):
    """Fail-closed diagnostic error for ambiguous or invalid Parquet time schemas."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        file_path: str,
        instrument_type: str,
        column_type: str,
        is_tz_aware: bool,
        declared_convention: str | None,
        sample_rows: list[dict[str, Any]] | None = None,
        affected_count: int = 0,
        remediation_hint: str = "",
    ) -> None:
        self.code = code
        self.file_path = file_path
        self.instrument_type = instrument_type
        self.column_type = column_type
        self.is_tz_aware = is_tz_aware
        self.declared_convention = declared_convention
        self.sample_rows = sample_rows or []
        self.affected_count = affected_count
        self.remediation_hint = remediation_hint
        super().__init__(f"[{code}] {message} (file={file_path}, type={column_type}, hint={remediation_hint})")


@dataclass(frozen=True)
class ParquetTimeContract:
    file_path: str
    instrument_type: str
    column_type: str
    is_tz_aware: bool
    convention: SourceTimeConvention
    ts_utc_sql: str


def inspect_parquet_timestamp_contract(
    con: duckdb.DuckDBPyConnection,
    parquet_path: str | Path,
    *,
    instrument_type: str = "spot",
    naive_convention: SourceTimeConvention | None = None,
) -> ParquetTimeContract:
    """Inspect Parquet schema and return explicit UTC-normalization SQL, or fail closed."""
    fp = str(parquet_path)
    fp_sql = fp.replace("'", "''")
    cols = con.execute(f"DESCRIBE SELECT * FROM read_parquet('{fp_sql}')").fetchall()
    col_map = {str(r[0]): str(r[1]).upper() for r in cols}
    if "timestamp" not in col_map:
        raise TemporalContractError(
            code="MISSING_TIMESTAMP_COLUMN",
            message="Parquet schema missing required 'timestamp' column.",
            file_path=fp,
            instrument_type=instrument_type,
            column_type="MISSING",
            is_tz_aware=False,
            declared_convention=naive_convention.value if naive_convention else None,
            remediation_hint="Ensure Parquet includes a TIMESTAMP or TIMESTAMPTZ 'timestamp' column.",
        )

    col_type = col_map["timestamp"]
    if "TIME ZONE" in col_type or "TIMESTAMPTZ" in col_type:
        return ParquetTimeContract(
            file_path=fp,
            instrument_type=instrument_type,
            column_type=col_type,
            is_tz_aware=True,
            convention=SourceTimeConvention.TZ_AWARE,
            ts_utc_sql="CAST(timestamp AS TIMESTAMPTZ)",
        )

    if col_type.startswith("TIMESTAMP"):
        if naive_convention is None:
            sample = con.execute(
                f"SELECT CAST(timestamp AS VARCHAR), CAST(trading_day AS VARCHAR) FROM read_parquet('{fp_sql}') LIMIT 3"
            ).fetchall()
            raise TemporalContractError(
                code="AMBIGUOUS_NAIVE_TIMESTAMP",
                message="Timezone-naive TIMESTAMP column encountered without an explicit source convention.",
                file_path=fp,
                instrument_type=instrument_type,
                column_type=col_type,
                is_tz_aware=False,
                declared_convention=None,
                sample_rows=[{"timestamp": r[0], "trading_day": r[1]} for r in sample],
                remediation_hint="Provide naive_convention=SourceTimeConvention.NAIVE_IST or NAIVE_UTC, or store TIMESTAMPTZ.",
            )
        if naive_convention == SourceTimeConvention.NAIVE_IST:
            return ParquetTimeContract(
                file_path=fp,
                instrument_type=instrument_type,
                column_type=col_type,
                is_tz_aware=False,
                convention=SourceTimeConvention.NAIVE_IST,
                ts_utc_sql="TIMEZONE('Asia/Kolkata', timestamp)",
            )
        if naive_convention == SourceTimeConvention.NAIVE_UTC:
            return ParquetTimeContract(
                file_path=fp,
                instrument_type=instrument_type,
                column_type=col_type,
                is_tz_aware=False,
                convention=SourceTimeConvention.NAIVE_UTC,
                ts_utc_sql="TIMEZONE('UTC', timestamp)",
            )

    raise TemporalContractError(
        code="UNSUPPORTED_TIMESTAMP_TYPE",
        message=f"Unsupported Parquet timestamp column type: {col_type}.",
        file_path=fp,
        instrument_type=instrument_type,
        column_type=col_type,
        is_tz_aware=False,
        declared_convention=naive_convention.value if naive_convention else None,
        remediation_hint="Convert 'timestamp' column to TIMESTAMPTZ (+05:30 or UTC).",
    )


def session_open_utc_sql(trading_day_expr: str = "CAST(trading_day AS VARCHAR)") -> str:
    """UTC TIMESTAMPTZ for 09:15:00 Asia/Kolkata on trading_day, independent of session TZ."""
    return f"TIMEZONE('Asia/Kolkata', CAST({trading_day_expr} || ' 09:15:00' AS TIMESTAMP))"


def session_close_utc_sql(trading_day_expr: str = "CAST(trading_day AS VARCHAR)") -> str:
    """Exclusive UTC TIMESTAMPTZ end (15:30:00 Asia/Kolkata; regular 1m bars are 09:15..15:29)."""
    return f"TIMEZONE('Asia/Kolkata', CAST({trading_day_expr} || ' 15:30:00' AS TIMESTAMP))"


def ist_trading_day_sql(ts_utc_expr: str) -> str:
    """Calendar YYYY-MM-DD date in Asia/Kolkata for normalized UTC TIMESTAMPTZ."""
    return f"STRFTIME({ts_utc_expr} AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%d')"
