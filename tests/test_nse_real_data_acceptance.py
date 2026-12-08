from datetime import datetime, timedelta, timezone

import pytest

from config import DATA_DIR
from nse_data.catalog import get_data_audit_summary, query_chart_candles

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
