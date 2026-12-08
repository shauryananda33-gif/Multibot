from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from nse_data.catalog import query_chart_candles
from nse_data.time_contract import SourceTimeConvention, TemporalContractError

IST = timezone(timedelta(hours=5, minutes=30))


def _write_parquet(path: Path, sql_select: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(f"COPY ({sql_select}) TO '{path}' (FORMAT PARQUET)")
    con.close()


def test_aware_utc_and_ist_normalize_to_identical_instant(tmp_path: Path):
    f1 = tmp_path / "a" / "fno" / "index" / "NIFTY.parquet"
    f2 = tmp_path / "b" / "fno" / "index" / "NIFTY.parquet"
    _write_parquet(
        f1,
        "SELECT TIMESTAMPTZ '2026-06-01 09:15:00+05:30' AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close, 0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol",
    )
    _write_parquet(
        f2,
        "SELECT TIMESTAMPTZ '2026-06-01 03:45:00+00:00' AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close, 0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol",
    )
    r1 = query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "a" / "fno")
    r2 = query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "b" / "fno")
    assert r1["candles"][0]["time"] == r2["candles"][0]["time"]
    assert datetime.fromtimestamp(r1["candles"][0]["time"], tz=IST).strftime("%Y-%m-%d %H:%M") == "2026-06-01 09:15"


def test_naive_timestamp_fails_closed_unless_explicitly_declared(tmp_path: Path):
    fp = tmp_path / "fno" / "index" / "NIFTY.parquet"
    _write_parquet(
        fp,
        "SELECT TIMESTAMP '2026-06-01 09:15:00' AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close, 0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol",
    )
    with pytest.raises(TemporalContractError) as exc:
        query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "fno")
    assert exc.value.code == "AMBIGUOUS_NAIVE_TIMESTAMP"
    assert exc.value.is_tz_aware is False

    # Explicit NAIVE_IST succeeds
    r_ist = query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "fno", naive_convention=SourceTimeConvention.NAIVE_IST)
    assert datetime.fromtimestamp(r_ist["candles"][0]["time"], tz=IST).strftime("%H:%M") == "09:15"

    # Explicit NAIVE_UTC shifts 03:45 UTC -> 09:15 IST
    fp_u = tmp_path / "u" / "fno" / "index" / "NIFTY.parquet"
    _write_parquet(
        fp_u,
        "SELECT TIMESTAMP '2026-06-01 03:45:00' AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close, 0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol",
    )
    r_utc = query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "u" / "fno", naive_convention=SourceTimeConvention.NAIVE_UTC)
    assert r_utc["candles"][0]["time"] == r_ist["candles"][0]["time"]


def test_unsupported_timestamp_type_fails_closed(tmp_path: Path):
    fp = tmp_path / "fno" / "index" / "NIFTY.parquet"
    _write_parquet(
        fp,
        "SELECT '2026-06-01 09:15:00' AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close, 0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol",
    )
    with pytest.raises(TemporalContractError) as exc:
        query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "fno")
    assert exc.value.code == "UNSUPPORTED_TIMESTAMP_TYPE"


def test_session_boundaries_and_trading_day_mismatch_audit(tmp_path: Path):
    fp = tmp_path / "fno" / "index" / "NIFTY.parquet"
    _write_parquet(
        fp,
        """
        SELECT ts AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close,
               0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol
        FROM (VALUES
            (TIMESTAMPTZ '2026-06-01 09:14:00+05:30'),
            (TIMESTAMPTZ '2026-06-01 09:15:00+05:30'),
            (TIMESTAMPTZ '2026-06-01 09:16:00+05:30'),
            (TIMESTAMPTZ '2026-06-01 15:29:00+05:30'),
            (TIMESTAMPTZ '2026-06-01 15:30:00+05:30'),
            (TIMESTAMPTZ '2026-06-01 15:31:00+05:30'),
            (TIMESTAMPTZ '2026-06-01 20:15:00+05:30'),
            (TIMESTAMPTZ '2026-06-02 09:15:00+05:30')
        ) v(ts)
        """,
    )
    res = query_chart_candles(symbol="NIFTY", tf="1m", fno_dir=tmp_path / "fno")
    hms = [datetime.fromtimestamp(c["time"], tz=IST).strftime("%H:%M") for c in res["candles"]]
    assert hms == ["09:15", "09:16", "15:29"]
    assert res["session_audit"] == {
        "in_session_rows": 3,
        "pre_session_rows": 1,   # 09:14
        "post_session_rows": 3,  # 15:30, 15:31, 20:15
        "date_mismatch_rows": 1, # 2026-06-02 row tagged trading_day=2026-06-01
    }


def test_weekly_bar_anchors_to_first_actual_trading_day_not_holiday_monday(tmp_path: Path):
    fp = tmp_path / "fno" / "index" / "NIFTY.parquet"
    # 2026-06-01 is Monday (holiday, no rows); trading starts Tuesday 2026-06-02
    _write_parquet(
        fp,
        """
        SELECT TIMESTAMPTZ '2026-06-02 09:15:00+05:30' AS timestamp, 24000.0 AS open, 24050.0 AS high, 23980.0 AS low, 24040.0 AS close, 0::BIGINT AS volume, '2026-06-02' AS trading_day, 'NIFTY' AS symbol
        UNION ALL
        SELECT TIMESTAMPTZ '2026-06-03 15:29:00+05:30' AS timestamp, 24040.0 AS open, 24100.0 AS high, 24010.0 AS low, 24090.0 AS close, 0::BIGINT AS volume, '2026-06-03' AS trading_day, 'NIFTY' AS symbol
        """,
    )
    res = query_chart_candles(symbol="NIFTY", tf="1w", fno_dir=tmp_path / "fno")
    assert len(res["candles"]) == 1
    w_dt = datetime.fromtimestamp(res["candles"][0]["time"], tz=IST)
    assert w_dt.strftime("%Y-%m-%d %H:%M") == "2026-06-02 09:15"


def test_host_timezone_does_not_alter_canonical_epochs(tmp_path: Path, monkeypatch):
    fp = tmp_path / "fno" / "index" / "NIFTY.parquet"
    _write_parquet(
        fp,
        "SELECT TIMESTAMPTZ '2026-06-01 09:15:00+05:30' AS timestamp, 24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close, 0::BIGINT AS volume, '2026-06-01' AS trading_day, 'NIFTY' AS symbol",
    )
    monkeypatch.setenv("TZ", "America/New_York")
    r_ny = query_chart_candles(symbol="NIFTY", tf="1h", fno_dir=tmp_path / "fno")
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    r_ist = query_chart_candles(symbol="NIFTY", tf="1h", fno_dir=tmp_path / "fno")
    assert r_ny["candles"][0]["time"] == r_ist["candles"][0]["time"]
