import os
from pathlib import Path

import duckdb
import pytest

from config import DATA_DIR
from nse_engine.execution import classify_liquidity, estimate_bs_iv_delta, evaluate_intrabar_exit
from nse_engine.futures import DataUnavailableError, run_futures_backtest
from nse_engine.options import run_options_backtest


def _make_sample_fno_dir(tmp_path: Path) -> Path:
    fdir = tmp_path / "fno"
    (fdir / "index").mkdir(parents=True)
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        f"""
        COPY (
            SELECT
                TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') + INTERVAL (i) MINUTE AS timestamp,
                24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close,
                0::BIGINT AS volume, '2026-06-30' AS trading_day, 'NIFTY' AS symbol
            FROM range(0, 30) t(i)
        ) TO '{fdir / "index" / "NIFTY.parquet"}' (FORMAT PARQUET)
        """
    )
    con.execute(
        f"""
        COPY (
            SELECT
                TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') + INTERVAL (i) MINUTE AS timestamp,
                150.0 AS open, 160.0 AS high, 140.0 AS low, 155.0 AS close,
                1000::BIGINT AS volume, 50000::BIGINT AS open_interest,
                '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            FROM range(0, 30) t(i)
        ) TO '{fdir / "options" / "NIFTY" / "2026-06-30.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()
    return fdir


def test_intrabar_sl_executes_before_tp():
    reason, px = evaluate_intrabar_exit(side="SELL", bar_high=130.0, bar_low=70.0, sl_lvl=120.0, tp_lvl=80.0)
    assert reason == "SL_HIT"
    assert px == 120.0


def test_three_state_liquidity_classification():
    for vol, v_exp in [(None, "MISSING"), (0, "ZERO"), (150, "POSITIVE")]:
        for oi, oi_exp in [(None, "MISSING"), (0, "ZERO"), (5000, "POSITIVE")]:
            assert classify_liquidity(vol, oi) == {"volume_state": v_exp, "oi_state": oi_exp}


def test_zero_oi_on_real_or_fixture_data_never_crashes(tmp_path):
    has_real = (DATA_DIR / "fno" / "index" / "NIFTY.parquet").exists()
    fno_dir = None if has_real else str(_make_sample_fno_dir(tmp_path))
    cat_path = None if has_real else str(tmp_path / "cat.duckdb")
    start, end = ("2026-04-28", "2026-04-28") if has_real else ("2026-06-30", "2026-06-30")
    res = run_options_backtest(
        {
            "symbol": "NIFTY",
            "start": start,
            "end": end,
            "capital": 500000.0,
            "entry_time": "09:20",
            "exit_time": "15:30",
            "expiry_filter": "0dte",
            "legs": [
                {"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 90.0},
                {"side": "SELL", "option_type": "PE", "offset": 0, "lots": 1, "sl_pct": 90.0},
            ],
        },
        fno_dir=fno_dir,
        catalog_path=cat_path,
    )
    assert res["ok"] is True
    assert "margin_summary" in res
    assert res["margin_summary"]["is_approximation"] is True


def test_model_estimated_bs_greeks():
    g = estimate_bs_iv_delta(option_px=250.0, spot_px=24000.0, strike=24000.0, t_years=7 / 365.0, option_type="CE")
    assert "estimated_iv" in g and "estimated_delta" in g
    assert g["estimated_iv"] is not None and 0.05 < g["estimated_iv"] < 1.0
    assert 0.45 < g["estimated_delta"] < 0.65


def test_futures_gatekeeper_blocks_when_no_dated_data():
    with pytest.raises(DataUnavailableError):
        run_futures_backtest({"symbol": "NIFTY", "kind": "futures"})


def test_atomic_multileg_rejects_impossible_far_strike(tmp_path):
    has_real = (DATA_DIR / "fno" / "index" / "NIFTY.parquet").exists()
    fno_dir = None if has_real else str(_make_sample_fno_dir(tmp_path))
    cat_path = None if has_real else str(tmp_path / "cat.duckdb")
    start, end = ("2026-06-29", "2026-07-02") if has_real else ("2026-06-30", "2026-06-30")

    res = run_options_backtest(
        {
            "symbol": "NIFTY",
            "start": start,
            "end": end,
            "legs": [
                {"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 25.0},
                {"side": "SELL", "option_type": "PE", "offset": 99000, "lots": 1, "sl_pct": 25.0},
            ],
        },
        fno_dir=fno_dir,
        catalog_path=cat_path,
    )
    assert res["metrics"]["total_trades"] == 0
    assert len(res["rejected_structures"]) > 0
    assert any("REJECTED_MISSING_LEG" in r["reason"] for r in res["rejected_structures"])
    assert res["provenance"]["licence"] == "CC-BY-NC-4.0"
    assert res["provenance"]["usage_tier"] == "NON_COMMERCIAL_RESTRICTED"
    assert os.getenv("DISABLE_DUMMY", "1") == "1"
