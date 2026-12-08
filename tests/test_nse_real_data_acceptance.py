from datetime import datetime, timedelta, timezone

import duckdb
import pytest

from config import DATA_DIR
from nse_data.catalog import (
    SETTLEMENT_RULE,
    get_data_audit_summary,
    get_expiry_settlement_spot,
    query_chart_candles,
)

IST = timezone(timedelta(hours=5, minutes=30))
REAL_NIFTY = DATA_DIR / "fno" / "index" / "NIFTY.parquet"


@pytest.mark.skipif(not REAL_NIFTY.exists(), reason="Real historical Parquet dataset not present in CI")
def test_real_dataset_spot_and_options_time_contract():
    audit = get_data_audit_summary()
    assert audit["provenance"]["licence"] == "CC-BY-NC-4.0"
    assert audit["provenance"]["usage_tier"] == "NON_COMMERCIAL_RESTRICTED"
    assert audit["futures"]["available"] is False

    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        res_1h = query_chart_candles(symbol=sym, instrument_type="spot", tf="1h", limit=50)
        assert res_1h["time_contract"]["source_convention"] == "TZ_AWARE"
        assert res_1h["session_audit"]["date_mismatch_rows"] == 0
        assert res_1h["session_audit"]["in_session_rows"] > 0
        for c in res_1h["candles"]:
            hm = datetime.fromtimestamp(c["time"], tz=IST).strftime("%H:%M")
            assert hm in ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")

    opt = query_chart_candles(
        symbol="NIFTY", instrument_type="option", expiry="2026-07-07", strike=25000, option_type="CE", tf="1h", limit=30
    )
    assert opt["time_contract"]["source_convention"] == "TZ_AWARE"
    assert opt["session_audit"]["date_mismatch_rows"] == 0
    for c in opt["candles"]:
        hm = datetime.fromtimestamp(c["time"], tz=IST).strftime("%H:%M")
        assert hm in ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")


@pytest.mark.skipif(not REAL_NIFTY.exists(), reason="Real historical Parquet dataset not present in CI")
@pytest.mark.parametrize("expiry", ["2026-04-28", "2026-06-30"])
def test_real_expiry_settlement_reconciles_to_last_regular_session_bar(expiry):
    res = get_expiry_settlement_spot("NIFTY", expiry)

    assert res["available"] is True
    assert res["settlement_rule"] == SETTLEMENT_RULE == "LAST_REGULAR_SESSION_BAR_CLOSE"
    assert res["settlement_is_proxy"] is True
    assert res["settlement_ts"] == f"{expiry} 15:29:00+05:30"
    assert res["settlement_bar_hm"] == "15:29"
    assert res["settlement_is_session_close_bar"] is True
    assert res["settlement_fallback_used"] is False
    # After-hours rows exist on this date and were excluded rather than used.
    assert res["post_session_rows"] > 0

    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    try:
        expected = con.execute(
            """
            SELECT close FROM read_parquet(?)
            WHERE CAST(trading_day AS VARCHAR) = ?
              AND STRFTIME(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') = '15:29'
            ORDER BY timestamp DESC LIMIT 1
            """,
            [str(REAL_NIFTY), expiry],
        ).fetchone()[0]
        last_row = con.execute(
            """
            SELECT close FROM read_parquet(?)
            WHERE CAST(trading_day AS VARCHAR) = ?
            ORDER BY timestamp DESC LIMIT 1
            """,
            [str(REAL_NIFTY), expiry],
        ).fetchone()[0]
    finally:
        con.close()

    assert res["settlement_price"] == float(expected)
    # Regression guard: the previous implementation returned the after-hours tick.
    if float(last_row) != float(expected):
        assert res["settlement_price"] != float(last_row)


@pytest.mark.skipif(not REAL_NIFTY.exists(), reason="Real historical Parquet dataset not present in CI")
def test_real_settlement_fails_closed_outside_spot_coverage():
    # SENSEX spot coverage ends 2026-07-02 while SENSEX option expiries reach 2026-07-30.
    res = get_expiry_settlement_spot("SENSEX", "2026-07-30")
    assert res["available"] is False
    assert res["reason"] in ("DATE_NOT_IN_DATASET", "NO_REGULAR_SESSION_BAR")
    assert "settlement_price" not in res
