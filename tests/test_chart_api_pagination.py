import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

import main
from nse_data.catalog import get_data_audit_summary, query_chart_candles


def _make_chart_fixture(tmp_path: Path) -> tuple[str, str]:
    fdir = tmp_path / "fno"
    (fdir / "index").mkdir(parents=True)
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    # 16 days * 375 mins = 6000 bars (TIMESTAMPTZ in Asia/Kolkata, matching real dataset)
    con.execute(
        f"""
        COPY (
            SELECT
                (TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-01 09:15:00') + INTERVAL (d) DAY + INTERVAL (m) MINUTE) AS timestamp,
                24000.0 + d AS open, 24010.0 + d AS high, 23990.0 + d AS low, 24005.0 + d AS close,
                0::BIGINT AS volume,
                STRFTIME(TIMESTAMP '2026-06-01 09:15:00' + INTERVAL (d) DAY, '%Y-%m-%d') AS trading_day,
                'NIFTY' AS symbol
            FROM range(0, 16) td(d), range(0, 375) tm(m)
        ) TO '{fdir / "index" / "NIFTY.parquet"}' (FORMAT PARQUET)
        """
    )
    con.execute(
        f"""
        COPY (
            SELECT
                TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-07-02 09:15:00') + INTERVAL (m) MINUTE AS timestamp,
                120.0 AS open, 125.0 AS high, 115.0 AS low, 122.0 AS close,
                500::BIGINT AS volume, 10000::BIGINT AS open_interest,
                '2026-07-02' AS trading_day, 'NIFTY' AS symbol,
                25000::INTEGER AS strike, 'CE' AS option_type, '2026-07-07' AS expiry
            FROM range(0, 60) tm(m)
        ) TO '{fdir / "options" / "NIFTY" / "2026-07-07.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()
    return str(fdir), str(tmp_path / "cat.duckdb")


def test_spot_and_option_chart_queries_and_ist_session_alignment(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)

    ist = timezone(timedelta(hours=5, minutes=30))
    spot_1h = query_chart_candles(symbol="NIFTY", instrument_type="spot", tf="1h", limit=15, fno_dir=fno_dir, catalog_path=cat_path)
    assert spot_1h["ok"] is True
    assert spot_1h["provenance"]["licence"] == "CC-BY-NC-4.0"
    assert spot_1h["provenance"]["usage_tier"] == "NON_COMMERCIAL_RESTRICTED"
    assert spot_1h["provenance"]["is_current_dataset"] is False
    for c in spot_1h["candles"]:
        hm = datetime.fromtimestamp(c["time"], tz=ist).strftime("%H:%M")
        assert hm in ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"), f"Bad 1h IST bar: {hm}"

    opt_5m = query_chart_candles(
        symbol="NIFTY", instrument_type="option", expiry="2026-07-07", strike=25000, option_type="CE", tf="5m", limit=50,
        fno_dir=fno_dir, catalog_path=cat_path,
    )
    assert opt_5m["ok"] is True
    assert opt_5m["instrument_type"] == "option"
    assert opt_5m["count"] > 0


def test_5000_plus_bar_deterministic_cursor_pagination(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)

    total = 0
    cursor = None
    all_times = []
    for _ in range(12):
        page = query_chart_candles(symbol="NIFTY", instrument_type="spot", tf="1m", before_ts=cursor, limit=500, fno_dir=fno_dir, catalog_path=cat_path)
        bars = page["candles"]
        assert len(bars) > 0
        times = [b["time"] for b in bars]
        assert times == sorted(times)
        if cursor is not None:
            assert times[-1] < cursor
        all_times = times + all_times
        total += len(bars)
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert total >= 5000
    assert len(all_times) == len(set(all_times))


def test_data_audit_reports_non_commercial_and_jul_aug_2026_end(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)

    audit = get_data_audit_summary(fno_dir=fno_dir, catalog_path=cat_path)
    assert audit["provenance"]["licence"] == "CC-BY-NC-4.0"
    assert audit["provenance"]["usage_tier"] == "NON_COMMERCIAL_RESTRICTED"
    assert audit["futures"]["available"] is False
    assert audit["spot"]["NIFTY"]["max_day"] <= "2026-08-31"


def test_chart_and_jobs_http_auth_and_cross_account_isolation(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMIN_API_TOKEN", "admin-tok-999")
    monkeypatch.setenv("MULTIBOT_API_TOKENS", '{"acct_a": "tok-a-111", "acct_b": "tok-b-222"}')
    monkeypatch.setattr("nse_engine.jobs._jobs_db_path", lambda: tmp_path / "jobs.db")

    app = main.build_app()
    captured = {}

    def start(status, headers):
        captured["status"] = status

    # 1. Unauthenticated same-origin GET /api/chart/candles -> 401 Fail-Closed
    env_unauth = {
        "PATH_INFO": "/api/chart/candles",
        "QUERY_STRING": "symbol=NIFTY&tf=5m",
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000",
        "wsgi.input": io.BytesIO(b""),
    }
    body_unauth = json.loads(b"".join(app(env_unauth, start)))
    assert captured["status"].startswith("401")
    assert body_unauth["code"] == "UNAUTHORIZED"

    # 2. Cross-origin GET /api/chart/candles -> 403
    env_x = {
        "PATH_INFO": "/api/chart/candles",
        "QUERY_STRING": "symbol=NIFTY&tf=5m",
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000",
        "HTTP_ORIGIN": "https://evil.example.com",
        "HTTP_AUTHORIZATION": "Bearer tok-a-111",
        "wsgi.input": io.BytesIO(b""),
    }
    body_x = json.loads(b"".join(app(env_x, start)))
    assert captured["status"].startswith("403")
    assert body_x["code"] == "CROSS_ORIGIN"

    # 3. Customer acct_a creates job -> 202 Accepted
    payload = json.dumps({"symbol": "NIFTY", "kind": "futures"}).encode("utf-8")
    env_post_a = {
        "PATH_INFO": "/api/fno/jobs",
        "QUERY_STRING": "",
        "REQUEST_METHOD": "POST",
        "HTTP_HOST": "localhost:10000",
        "HTTP_AUTHORIZATION": "Bearer tok-a-111",
        "CONTENT_LENGTH": str(len(payload)),
        "wsgi.input": io.BytesIO(payload),
    }
    res_a = json.loads(b"".join(app(env_post_a, start)))
    assert captured["status"].startswith("202")
    job_id = res_a["job_id"]
    assert res_a["owner_account_id"] == "acct_a"

    # 4. Customer acct_a reads own job -> 200 OK
    res_get_a = json.loads(b"".join(app({
        "PATH_INFO": f"/api/fno/jobs/{job_id}", "QUERY_STRING": "", "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000", "HTTP_AUTHORIZATION": "Bearer tok-a-111", "wsgi.input": io.BytesIO(b""),
    }, start)))
    assert captured["status"].startswith("200")
    assert res_get_a["owner_account_id"] == "acct_a"

    # 5. Customer acct_b tries GET & DELETE on acct_a's job -> 403 Forbidden
    res_get_b = json.loads(b"".join(app({
        "PATH_INFO": f"/api/fno/jobs/{job_id}", "QUERY_STRING": "", "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000", "HTTP_AUTHORIZATION": "Bearer tok-b-222", "wsgi.input": io.BytesIO(b""),
    }, start)))
    assert captured["status"].startswith("403")
    assert res_get_b["code"] == "FORBIDDEN"

    json.loads(b"".join(app({
        "PATH_INFO": f"/api/fno/jobs/{job_id}", "QUERY_STRING": "", "REQUEST_METHOD": "DELETE",
        "HTTP_HOST": "localhost:10000", "HTTP_AUTHORIZATION": "Bearer tok-b-222", "wsgi.input": io.BytesIO(b""),
    }, start)))
    assert captured["status"].startswith("403")

    # 6. Admin can inspect & cancel acct_a's job -> 200 OK
    res_adm = json.loads(b"".join(app({
        "PATH_INFO": f"/api/fno/jobs/{job_id}", "QUERY_STRING": "", "REQUEST_METHOD": "DELETE",
        "HTTP_HOST": "localhost:10000", "HTTP_AUTHORIZATION": "Bearer admin-tok-999", "wsgi.input": io.BytesIO(b""),
    }, start)))
    assert captured["status"].startswith("200")
    # The response must report the job's real state, never a hard-coded CANCELLED.
    assert res_adm["ok"] is True
    assert res_adm["status"] in ("CANCELLED", "FAILED")
    assert res_adm["cancelled"] is (res_adm["status"] == "CANCELLED")

    res_after = json.loads(b"".join(app({
        "PATH_INFO": f"/api/fno/jobs/{job_id}", "QUERY_STRING": "", "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000", "HTTP_AUTHORIZATION": "Bearer admin-tok-999", "wsgi.input": io.BytesIO(b""),
    }, start)))
    assert captured["status"].startswith("200")
    # The worker thread may finish between the DELETE and this GET, so the
    # reported status can legitimately move CANCELLED -> FAILED. What must hold
    # is that both reads are terminal and that `cancelled` always mirrors the
    # reported status instead of being hard-coded.
    assert res_after["status"] in ("CANCELLED", "FAILED")
    if "cancelled" in res_after:
        assert res_after["cancelled"] is (res_after["status"] == "CANCELLED")


def test_duplicate_timestamp_dedup_keeps_highest_volume(tmp_path):
    from nse_data.catalog import load_day_option_bars

    fdir = tmp_path / "fno"
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        f"""
        COPY (
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') AS timestamp,
                   100.0 AS open, 110.0 AS high, 95.0 AS low, 105.0 AS close,
                   10::BIGINT AS volume, 500::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') AS timestamp,
                   102.0 AS open, 112.0 AS high, 98.0 AS low, 108.0 AS close,
                   900::BIGINT AS volume, 800::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
        ) TO '{fdir / "options" / "NIFTY" / "2026-06-30.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()
    bars = load_day_option_bars("NIFTY", "2026-06-30", "2026-06-30", strikes=[24000], fno_dir=str(fdir))
    assert len(bars) == 1
    assert bars[0]["volume"] == 900
    assert bars[0]["close"] == 108.0


def test_query_chart_candles_dedup_conflicts_contracts_agg_and_pagination(tmp_path, caplog):
    fdir = tmp_path / "fno"
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        f"""
        COPY (
            -- 1. Exact duplicate at 09:15 (24000 CE): volume must stay 100, NOT 200
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') AS timestamp,
                   100.0 AS open, 105.0 AS high, 99.0 AS low, 102.0 AS close,
                   100::BIGINT AS volume, 500::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') AS timestamp,
                   100.0 AS open, 105.0 AS high, 99.0 AS low, 102.0 AS close,
                   100::BIGINT AS volume, 500::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            -- 2. Conflicting OHLC duplicate at 09:16 (24000 CE): highest volume (300) wins
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:16:00') AS timestamp,
                   102.0 AS open, 106.0 AS high, 101.0 AS low, 104.0 AS close,
                   50::BIGINT AS volume, 500::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:16:00') AS timestamp,
                   103.0 AS open, 112.0 AS high, 100.0 AS low, 110.0 AS close,
                   300::BIGINT AS volume, 600::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            -- 3. Next 5m bucket bar at 09:20 (24000 CE) for pagination test
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:20:00') AS timestamp,
                   110.0 AS open, 115.0 AS high, 109.0 AS low, 114.0 AS close,
                   200::BIGINT AS volume, 700::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            -- 4. Different contract (24000 PE) and different strike (24100 CE) at same 09:15 timestamp
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') AS timestamp,
                   200.0 AS open, 205.0 AS high, 195.0 AS low, 202.0 AS close,
                   80::BIGINT AS volume, 400::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'PE' AS option_type, '2026-06-30' AS expiry
            UNION ALL
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') AS timestamp,
                   55.0 AS open, 58.0 AS high, 52.0 AS low, 56.0 AS close,
                   90::BIGINT AS volume, 450::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24100::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
        ) TO '{fdir / "options" / "NIFTY" / "2026-06-30.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()

    # Check 5m aggregated OHLC & volume after deduplication (09:15..09:16 -> vol 100 + 300 = 400; high=112, close=110)
    with caplog.at_level("WARNING"):
        res_5m = query_chart_candles(
            symbol="NIFTY", instrument_type="option", expiry="2026-06-30", strike=24000, option_type="CE",
            tf="5m", limit=1, fno_dir=str(fdir),
        )
    assert res_5m["dedup_audit"]["duplicate_rows_removed"] == 2
    assert res_5m["dedup_audit"]["conflicting_ohlc_duplicates"] == 1
    assert any("Conflicting OHLC duplicate" in r.message for r in caplog.records)
    assert res_5m["has_more"] is True
    assert res_5m["candles"][0]["close"] == 114.0

    # Cursor page -> gets the 09:15 5m bucket cleanly
    res_prev = query_chart_candles(
        symbol="NIFTY", instrument_type="option", expiry="2026-06-30", strike=24000, option_type="CE",
        tf="5m", before_ts=res_5m["next_cursor"], limit=1, fno_dir=str(fdir),
    )
    assert len(res_prev["candles"]) == 1
    b0 = res_prev["candles"][0]
    assert b0["open"] == 100.0
    assert b0["high"] == 112.0
    assert b0["low"] == 99.0
    assert b0["close"] == 110.0
    assert b0["volume"] == 400

    # Different contract (24000 PE) and strike (24100 CE) at same timestamp remain isolated
    pe = query_chart_candles(
        symbol="NIFTY", instrument_type="option", expiry="2026-06-30", strike=24000, option_type="PE",
        tf="1m", limit=5, fno_dir=str(fdir),
    )
    assert len(pe["candles"]) == 1 and pe["candles"][0]["close"] == 202.0 and pe["candles"][0]["volume"] == 80

    ce_241 = query_chart_candles(
        symbol="NIFTY", instrument_type="option", expiry="2026-06-30", strike=24100, option_type="CE",
        tf="1m", limit=5, fno_dir=str(fdir),
    )
    assert len(ce_241["candles"]) == 1 and ce_241["candles"][0]["close"] == 56.0 and ce_241["candles"][0]["volume"] == 90



# ---------------------------------------------------------------------------
# Chart tab: date jump and forward paging (bar replay)
#
# The chart tab loads the newest bars, but replay and "jump to date" need two
# more directions: end the window at an arbitrary trading day, and continue
# forward from the newest loaded bar. Both must stay inside the 09:15-15:29 IST
# session and never invent bars outside the stored dataset.
# ---------------------------------------------------------------------------

def test_anchor_date_ends_the_window_at_that_trading_day(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)
    ist = timezone(timedelta(hours=5, minutes=30))

    d = query_chart_candles(symbol="NIFTY", tf="1h", limit=5, anchor_date="2026-06-05",
                            fno_dir=fno_dir, catalog_path=cat_path)
    assert d["ok"] is True
    assert d["anchor_date"] == "2026-06-05"
    assert d["direction"] == "backward"
    assert d["count"] == 5
    assert d["has_more_after"] is True, "bars after the anchor exist and replay must be able to reach them"
    last = datetime.fromtimestamp(d["candles"][-1]["time"], tz=ist)
    assert last.strftime("%Y-%m-%d") == "2026-06-05"
    assert last.strftime("%H:%M") in ("14:15", "15:15")
    for c in d["candles"]:
        assert datetime.fromtimestamp(c["time"], tz=ist).strftime("%Y-%m-%d") <= "2026-06-05"


def test_forward_cursor_returns_newer_bars_in_ascending_order(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)

    d = query_chart_candles(symbol="NIFTY", tf="1h", limit=4, anchor_date="2026-06-03",
                            fno_dir=fno_dir, catalog_path=cat_path)
    cursor = d["next_cursor_after"]

    fwd = query_chart_candles(symbol="NIFTY", tf="1h", limit=4, after_ts=cursor,
                              fno_dir=fno_dir, catalog_path=cat_path)
    assert fwd["direction"] == "forward"
    times = [c["time"] for c in fwd["candles"]]
    assert times == sorted(times), "forward bars must arrive oldest-first for setData/slice replay"
    assert times[0] > cursor, "after_ts is exclusive, so replay never re-sends the painted bar"


def test_the_last_page_forward_reports_that_it_is_the_last_page(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)
    d = query_chart_candles(symbol="NIFTY", tf="1d", limit=2, fno_dir=fno_dir, catalog_path=cat_path)
    assert d["has_more_after"] is False, "the newest page cannot have newer bars"

    fwd = query_chart_candles(symbol="NIFTY", tf="1d", limit=500, after_ts=d["next_cursor_after"],
                              fno_dir=fno_dir, catalog_path=cat_path)
    assert fwd["candles"] == []
    assert fwd["has_more"] is False
    assert fwd["next_cursor"] is None


def test_ambiguous_and_malformed_cursors_are_refused(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)
    with pytest.raises(ValueError, match="mutually exclusive"):
        query_chart_candles(symbol="NIFTY", tf="5m", before_ts=1, after_ts=2,
                            fno_dir=fno_dir, catalog_path=cat_path)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        query_chart_candles(symbol="NIFTY", tf="5m", anchor_date="05-06-2026",
                            fno_dir=fno_dir, catalog_path=cat_path)


def test_an_absent_option_file_fails_loudly(tmp_path):
    fno_dir, cat_path = _make_chart_fixture(tmp_path)
    with pytest.raises(FileNotFoundError):
        query_chart_candles(symbol="NIFTY", instrument_type="option", tf="5m",
                            expiry="2026-12-31", strike=25000, option_type="CE",
                            fno_dir=fno_dir, catalog_path=cat_path)


def test_the_http_route_rejects_a_malformed_date_without_touching_data(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "chart-tok")
    app = main.build_app()
    captured = {}

    def start(status, headers):
        captured["status"] = status

    env = {
        "PATH_INFO": "/api/chart/candles",
        "QUERY_STRING": "symbol=NIFTY&tf=5m&date=05-06-2026",
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000",
        "HTTP_AUTHORIZATION": "Bearer chart-tok",
        "wsgi.input": io.BytesIO(b""),
    }
    body = json.loads(b"".join(app(env, start)))
    assert captured["status"].startswith("400")
    assert "YYYY-MM-DD" in body["error"]


def test_the_http_route_rejects_a_non_numeric_after_ts(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "chart-tok")
    app = main.build_app()
    captured = {}

    def start(status, headers):
        captured["status"] = status

    env = {
        "PATH_INFO": "/api/chart/candles",
        "QUERY_STRING": "symbol=NIFTY&tf=5m&after_ts=yesterday",
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000",
        "HTTP_AUTHORIZATION": "Bearer chart-tok",
        "wsgi.input": io.BytesIO(b""),
    }
    body = json.loads(b"".join(app(env, start)))
    assert captured["status"].startswith("400")
    assert body["ok"] is False


def test_a_dataset_read_failure_is_a_500_not_a_bad_request(monkeypatch):
    """A broken Parquet or busy DuckDB must not be reported as a typo in the URL."""
    import nse_data.catalog as catalog

    monkeypatch.setenv("ADMIN_API_TOKEN", "chart-tok")

    def boom(**kwargs):
        raise RuntimeError("Parquet file is corrupt")

    monkeypatch.setattr(catalog, "query_chart_candles", boom)
    app = main.build_app()
    captured = {}

    def start(status, headers):
        captured["status"] = status

    env = {
        "PATH_INFO": "/api/chart/candles",
        "QUERY_STRING": "symbol=NIFTY&tf=5m",
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000",
        "HTTP_AUTHORIZATION": "Bearer chart-tok",
        "wsgi.input": io.BytesIO(b""),
    }
    body = json.loads(b"".join(app(env, start)))
    assert captured["status"].startswith("500")
    assert body["code"] == "CHART_DATA_ERROR"


def test_a_bad_parameter_is_still_a_400(monkeypatch):
    import nse_data.catalog as catalog

    monkeypatch.setenv("ADMIN_API_TOKEN", "chart-tok")

    def bad(**kwargs):
        raise ValueError("Unsupported timeframe: 7m")

    monkeypatch.setattr(catalog, "query_chart_candles", bad)
    app = main.build_app()
    captured = {}

    def start(status, headers):
        captured["status"] = status

    env = {
        "PATH_INFO": "/api/chart/candles",
        "QUERY_STRING": "symbol=NIFTY&tf=7m",
        "REQUEST_METHOD": "GET",
        "HTTP_HOST": "localhost:10000",
        "HTTP_AUTHORIZATION": "Bearer chart-tok",
        "wsgi.input": io.BytesIO(b""),
    }
    body = json.loads(b"".join(app(env, start)))
    assert captured["status"].startswith("400")
    assert "7m" in body["error"]
