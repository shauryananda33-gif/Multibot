"""Duplicate raw 1-minute option records: dedup, volume and pagination integrity."""
from __future__ import annotations

from pathlib import Path

import duckdb

from nse_data.catalog import load_day_option_bars, query_chart_candles

EXPIRY = "2026-07-07"
DAY = "2026-07-02"

# (minute_offset, open, high, low, close, volume)
CE_25000 = [
    (0, 100.0, 110.0, 90.0, 105.0, 100),
    (1, 105.0, 115.0, 95.0, 110.0, 100),
    (2, 110.0, 120.0, 100.0, 115.0, 100),
    (3, 115.0, 125.0, 105.0, 120.0, 100),
    (4, 120.0, 130.0, 110.0, 125.0, 100),
]


def _make_dup_fixture(tmp_path: Path) -> str:
    fdir = tmp_path / "fno"
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        "CREATE TABLE opt (timestamp TIMESTAMPTZ, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, "
        "volume BIGINT, open_interest BIGINT, trading_day VARCHAR, symbol VARCHAR, strike INTEGER, "
        "option_type VARCHAR, expiry VARCHAR)"
    )
    ins = (
        "INSERT INTO opt VALUES (TIMEZONE('Asia/Kolkata', CAST(? AS TIMESTAMP)), ?, ?, ?, ?, ?, ?, ?, "
        "'NIFTY', ?, ?, '" + EXPIRY + "')"
    )
    rows: list[tuple] = []
    # 25000 CE: every bar stored twice (exact duplicate) -> volume must not double.
    for off, o, h, l, c, v in CE_25000:
        ts = f"{DAY} 09:{15 + off:02d}:00"
        for _ in range(2):
            rows.append((ts, o, h, l, c, v, 10000, DAY, 25000, "CE"))
    # 25000 PE: single copy, volume 200.
    for off, o, h, l, c, _v in CE_25000:
        ts = f"{DAY} 09:{15 + off:02d}:00"
        rows.append((ts, o, h, l, c, 200, 20000, DAY, 25000, "PE"))
    # 25100 CE: single copy, volume 300.
    for off, o, h, l, c, _v in CE_25000:
        ts = f"{DAY} 09:{15 + off:02d}:00"
        rows.append((ts, o, h, l, c, 300, 30000, DAY, 25100, "CE"))
    # 25200 CE at 09:15: conflicting duplicate (different close AND volume).
    rows.append((f"{DAY} 09:15:00", 10.0, 10.0, 10.0, 10.0, 5, 1000, DAY, 25200, "CE"))
    rows.append((f"{DAY} 09:15:00", 12.0, 12.0, 12.0, 12.0, 7, 1000, DAY, 25200, "CE"))
    con.executemany(ins, rows)
    con.execute(f"COPY opt TO '{fdir / 'options' / 'NIFTY' / (EXPIRY + '.parquet')}' (FORMAT PARQUET)")
    con.close()
    return str(fdir)


def _q(fdir: str, strike: int, otype: str, tf: str, limit: int = 50, before_ts=None):
    return query_chart_candles(
        symbol="NIFTY",
        instrument_type="option",
        expiry=EXPIRY,
        strike=strike,
        option_type=otype,
        tf=tf,
        limit=limit,
        before_ts=before_ts,
        fno_dir=fdir,
    )


def test_exact_duplicate_rows_do_not_inflate_volume(tmp_path):
    fdir = _make_dup_fixture(tmp_path)
    res = _q(fdir, 25000, "CE", "5m")

    assert res["count"] == 1
    bar = res["candles"][0]
    assert bar["volume"] == 500  # 5 bars x 100, not 1000
    assert bar["open"] == 100.0
    assert bar["high"] == 130.0
    assert bar["low"] == 90.0
    assert bar["close"] == 125.0
    assert res["dedup_audit"]["duplicate_rows_removed"] == 5
    assert res["dedup_audit"]["conflicting_ohlc_duplicates"] == 0


def test_conflicting_duplicate_is_detected_and_resolved_deterministically(tmp_path):
    fdir = _make_dup_fixture(tmp_path)
    res = _q(fdir, 25200, "CE", "1m")

    assert res["dedup_audit"]["conflicting_ohlc_duplicates"] == 1
    assert res["dedup_audit"]["duplicate_rows_removed"] == 1
    bar = res["candles"][0]
    # Highest-volume row wins: volume 7 / close 12.0.
    assert bar["volume"] == 7
    assert bar["close"] == 12.0


def test_same_timestamp_different_strikes_and_option_types_are_not_merged(tmp_path):
    fdir = _make_dup_fixture(tmp_path)
    ce = _q(fdir, 25000, "CE", "1m")
    pe = _q(fdir, 25000, "PE", "1m")
    ce2 = _q(fdir, 25100, "CE", "1m")

    assert ce["count"] == 5 and pe["count"] == 5 and ce2["count"] == 5
    assert [c["time"] for c in ce["candles"]] == [c["time"] for c in pe["candles"]]
    assert ce["candles"][0]["volume"] == 100
    assert pe["candles"][0]["volume"] == 200
    assert ce2["candles"][0]["volume"] == 300
    assert ce["dedup_audit"]["duplicate_rows_removed"] == 5
    assert pe["dedup_audit"]["duplicate_rows_removed"] == 0
    assert ce2["dedup_audit"]["duplicate_rows_removed"] == 0


def test_pagination_is_stable_after_deduplication(tmp_path):
    fdir = _make_dup_fixture(tmp_path)
    seen: list[int] = []
    cursor = None
    for _ in range(10):
        page = _q(fdir, 25000, "CE", "1m", limit=2, before_ts=cursor)
        times = [c["time"] for c in page["candles"]]
        assert times == sorted(times)
        if cursor is not None:
            assert times[-1] < cursor
        seen = times + seen
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert len(seen) == 5
    assert len(seen) == len(set(seen))


def test_load_day_option_bars_deduplicates_before_execution(tmp_path):
    fdir = _make_dup_fixture(tmp_path)
    bars = load_day_option_bars("NIFTY", EXPIRY, DAY, strikes=[25000], fno_dir=fdir)
    keys = {(b["ts"], b["strike"], b["option_type"]) for b in bars}
    assert len(keys) == len(bars) == 10
    ce = [b for b in bars if b["option_type"] == "CE"]
    pe = [b for b in bars if b["option_type"] == "PE"]
    assert {b["volume"] for b in ce} == {100}
    assert {b["volume"] for b in pe} == {200}
