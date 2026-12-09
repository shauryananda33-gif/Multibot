"""Hermetic tests for the unified chart feed (stored Parquet/CSV only).

Every fixture is built in ``tmp_path``; no test reads the production dataset and
no network or market-data API is involved.
"""

import io
import json
from datetime import datetime, timedelta, timezone

import duckdb
import pytest

import main
from nse_data import chart_feed

IST = timezone(timedelta(hours=5, minutes=30))


def _reset_caches():
    chart_feed._asset_cache = None
    chart_feed._strike_cache.clear()


def _write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["timestamp,open,high,low,close"]
    for ts, o, h, l, c in rows:
        lines.append(f"{ts},{o},{h},{l},{c}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture()
def dataset(tmp_path, monkeypatch):
    fno = tmp_path / "fno"
    index_dir = fno / "index"
    options_dir = fno / "options" / "NIFTY"
    candles = tmp_path / "candles"
    index_dir.mkdir(parents=True)
    options_dir.mkdir(parents=True)
    candles.mkdir(parents=True)

    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    # Two sessions of 375 one-minute bars, plus one duplicated timestamp whose
    # second copy carries more volume: the dedupe policy must keep that copy.
    con.execute(
        f"""
        COPY (
            SELECT * FROM (
                SELECT
                    (TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-01 09:15:00') + INTERVAL (d) DAY + INTERVAL (m) MINUTE) AS timestamp,
                    24000.0 + d AS open, 24010.0 + d AS high, 23990.0 + d AS low, 24005.0 + d AS close,
                    10::BIGINT AS volume, 'NIFTY' AS symbol
                FROM range(0, 2) td(d), range(0, 375) tm(m)
                UNION ALL
                SELECT
                    TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-01 09:15:00') AS timestamp,
                    24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close,
                    999::BIGINT AS volume, 'NIFTY' AS symbol
            )
        ) TO '{index_dir / "NIFTY.parquet"}' (FORMAT PARQUET)
        """
    )
    con.execute(
        f"""
        COPY (
            SELECT
                TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-07-02 09:15:00') + INTERVAL (m) MINUTE AS timestamp,
                120.0 AS open, 125.0 AS high, 115.0 AS low, 122.0 AS close,
                500::BIGINT AS volume, 1234::BIGINT AS open_interest,
                '2026-07-02' AS trading_day, 'NIFTY' AS symbol,
                25000::INTEGER AS strike, 'CE' AS option_type, '2026-07-07' AS expiry
            FROM range(0, 60) tm(m)
        ) TO '{options_dir / "2026-07-07.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()

    intraday = []
    for day in (1, 2):
        for minute in range(0, 375, 5):
            ts = datetime(2026, 6, day, 9, 15, tzinfo=IST) + timedelta(minutes=minute)
            intraday.append((ts.isoformat(), 100.0 + minute, 101.0 + minute, 99.0 + minute, 100.5 + minute))
    _write_csv(candles / "INFY.NS__5m.csv", intraday)
    _write_csv(
        candles / "INFY.NS__1d.csv",
        [
            (datetime(2026, 6, 1, 15, 30, tzinfo=IST).isoformat(), 100, 110, 99, 108),
            (datetime(2026, 6, 2, 15, 30, tzinfo=IST).isoformat(), 108, 112, 105, 111),
        ],
    )
    _write_csv(
        candles / "BTC-USD__5m.csv",
        [
            (datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc).isoformat(), 44000, 44100, 43900, 44050),
            (datetime(2026, 6, 1, 0, 5, tzinfo=timezone.utc).isoformat(), 44050, 44200, 44000, 44150),
        ],
    )

    monkeypatch.setattr(chart_feed, "CSV_DIR", candles)
    monkeypatch.setattr(chart_feed, "FNO_DIR", fno)
    monkeypatch.setattr(chart_feed, "INDEX_DIR", index_dir)
    monkeypatch.setattr(chart_feed, "OPTIONS_DIR", fno / "options")
    _reset_caches()
    yield {"tmp": tmp_path, "fno": fno, "candles": candles}
    _reset_caches()


def _epoch(year, month, day, hour, minute):
    return int(datetime(year, month, day, hour, minute, tzinfo=IST).timestamp())


def test_list_assets_covers_every_stored_symbol(dataset):
    payload = chart_feed.list_assets()
    pairs = {(a["symbol"], a["exchange"]) for a in payload["assets"]}
    assert ("INFY.NS", "NSE") in pairs
    assert ("BTC-USD", "CRYPTO") in pairs
    assert ("NIFTY", "IDX") in pairs

    nifty = next(a for a in payload["assets"] if a["symbol"] == "NIFTY")
    assert nifty["intervals"] == list(chart_feed.INTERVAL_SECONDS)
    infy = next(a for a in payload["assets"] if a["symbol"] == "INFY.NS")
    assert "5m" in infy["intervals"] and "1w" in infy["intervals"]
    assert payload["provenance"]["licence"] == "CC-BY-NC-4.0"
    assert payload["provenance"]["usage_tier"] == "NON_COMMERCIAL_RESTRICTED"


def test_five_minute_bars_are_session_aligned_and_deduplicated(dataset):
    out = chart_feed.load_bars("NIFTY", "IDX", "5m")
    bars = out["bars"]
    assert out["dedup_policy"] == "KEEP_HIGHEST_VOLUME_THEN_OI_THEN_CLOSE"
    assert len(bars) == 150  # 2 sessions x 75 five-minute buckets
    assert bars[0]["time"] == _epoch(2026, 6, 1, 9, 15)
    assert bars[74]["time"] == _epoch(2026, 6, 1, 15, 25)
    assert bars[75]["time"] == _epoch(2026, 6, 2, 9, 15)
    times = [b["time"] for b in bars]
    assert times == sorted(times)
    assert len(times) == len(set(times))


def test_duplicate_record_is_resolved_by_volume_not_by_order(dataset):
    out = chart_feed.load_bars("NIFTY", "IDX", "1m")
    first = out["bars"][0]
    # The duplicate carried volume 999 against 10: the higher volume wins, so the
    # bucket keeps exactly one bar and the duplicated volume is not summed.
    assert first["time"] == _epoch(2026, 6, 1, 9, 15)
    assert first["volume"] == 999
    assert out["count"] == 750


def test_csv_interval_is_never_invented(dataset):
    with pytest.raises(ValueError) as exc:
        chart_feed.load_bars("INFY.NS", "NSE", "1m")
    assert "finer than the stored data" in str(exc.value)

    bars = chart_feed.load_bars("INFY.NS", "NSE", "1h")["bars"]
    assert len(bars) == 14  # 2 sessions x 7 hourly buckets
    assert bars[0]["time"] == _epoch(2026, 6, 1, 9, 15)
    assert bars[0]["open"] == 100.0
    assert bars[0]["close"] == 100.5 + 55  # last 5m bar of the 09:15-10:14 hour
    assert bars[6]["close"] == 100.5 + 370  # last 5m bar of the 15:15-15:29 bucket


def test_option_token_round_trip_carries_open_interest(dataset):
    token = chart_feed.option_token("NIFTY", "2026-07-07", 25000, "CE")
    assert token == "NIFTY|2026-07-07|25000|CE"
    assert chart_feed.parse_option_token(token) == ("NIFTY", "2026-07-07", 25000, "CE")

    out = chart_feed.load_bars(token, "NFO", "15m")
    assert out["count"] == 4
    assert all("oi" in bar for bar in out["bars"])
    assert chart_feed.distinct_strikes("NIFTY", "2026-07-07") == [25000]


def test_missing_contract_and_bad_interval_fail_explicitly(dataset):
    with pytest.raises(FileNotFoundError):
        chart_feed.load_bars("NIFTY|2030-01-01|25000|CE", "NFO", "5m")
    with pytest.raises(ValueError):
        chart_feed.load_bars("NIFTY", "IDX", "7m")
    with pytest.raises(ValueError):
        chart_feed.load_bars("NIFTY|2026-07-07|25000|XX", "NFO", "5m")
    with pytest.raises(FileNotFoundError):
        chart_feed.load_bars("NOPE", "NSE", "5m")
    with pytest.raises(ValueError):
        chart_feed.load_bars("INFY.NS", "CRYPTO", "5m")


def test_daily_and_weekly_buckets_from_stored_files(dataset):
    daily = chart_feed.load_bars("INFY.NS", "NSE", "1d")["bars"]
    assert len(daily) == 2
    assert daily[0]["close"] == 108.0

    weekly = chart_feed.load_bars("INFY.NS", "NSE", "W")["bars"]
    assert len(weekly) == 1
    assert weekly[0]["open"] == 100.0
    assert weekly[0]["close"] == 111.0


def test_crypto_bars_are_not_session_limited(dataset):
    bars = chart_feed.load_bars("BTC-USD", "CRYPTO", "5m")["bars"]
    assert len(bars) == 2
    assert bars[0]["time"] == int(datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc).timestamp())


def test_search_finds_assets_and_option_contracts(dataset):
    assets = chart_feed.search_assets("infy")["matches"]
    assert any(m["symbol"] == "INFY.NS" and m["exchange"] == "NSE" for m in assets)

    contracts = chart_feed.search_assets("NIFTY 25000")["matches"]
    assert any(m["symbol"].startswith("NIFTY|2026-07-07|25000|") for m in contracts)


def test_http_routes_authenticate_and_map_errors(dataset, monkeypatch):
    app = main.build_app()
    captured = {}

    def start(status, headers):
        captured["status"] = status

    def get(path, query, token=None):
        env = {
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "REQUEST_METHOD": "GET",
            "HTTP_HOST": "localhost:10000",
            "wsgi.input": io.BytesIO(b""),
        }
        if token:
            env["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        body = b"".join(app(env, start))
        return captured["status"], (json.loads(body) if body else {})

    status, body = get("/api/chart/bars", "symbol=NIFTY&exchange=IDX&interval=5m")
    assert status.startswith("401")
    assert body["code"] == "UNAUTHORIZED"

    status, body = get("/api/chart/assets", "")
    assert status.startswith("401")

    # A machine token is the documented headless path, so the same routes are
    # exercised without a browser session.
    token = "test-machine-token"
    monkeypatch.setenv("ADMIN_API_TOKEN", token)
    status, body = get("/api/chart/assets", "", token)
    assert status.startswith("200")
    assert body["ok"] is True

    status, body = get("/api/chart/bars", "symbol=NIFTY&exchange=IDX&interval=7m", token)
    assert status.startswith("400")
    assert body["code"] == "BAD_CHART_REQUEST"

    status, body = get("/api/chart/bars", "symbol=NIFTY&exchange=IDX&interval=5m&from=x", token)
    assert status.startswith("400")

    status, body = get(
        "/api/chart/bars",
        "symbol=NIFTY%7C2030-01-01%7C25000%7CCE&exchange=NFO&interval=5m",
        token,
    )
    assert status.startswith("404")
    assert body["code"] == "CHART_ASSET_NOT_FOUND"

    status, body = get("/api/chart/bars", "symbol=NIFTY&exchange=IDX&interval=5m&countback=3", token)
    assert status.startswith("200")
    assert body["count"] == 3
    assert body["bars"] == sorted(body["bars"], key=lambda b: b["time"])
