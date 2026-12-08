from pathlib import Path

import duckdb

from nse_engine.margin import estimate_portfolio_margin
from nse_engine.options import run_options_backtest


def test_single_and_multileg_margin_approximation():
    long_ce = estimate_portfolio_margin(
        [{"side": "BUY", "option_type": "CE", "strike": 24000, "qty": 65, "en_px": 150.0}],
        spot_px=24000.0, symbol="NIFTY",
    )
    assert long_ce["is_approximation"] is True
    assert long_ce["margin_model"] == "APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA"
    assert long_ce["required_margin"] == 150.0 * 65

    naked_ce = estimate_portfolio_margin(
        [{"side": "SELL", "option_type": "CE", "strike": 24000, "qty": 65, "en_px": 150.0}],
        spot_px=24000.0, symbol="NIFTY",
    )
    spread_ce = estimate_portfolio_margin(
        [
            {"side": "SELL", "option_type": "CE", "strike": 24000, "qty": 65, "en_px": 150.0},
            {"side": "BUY", "option_type": "CE", "strike": 24300, "qty": 65, "en_px": 60.0},
        ],
        spot_px=24000.0, symbol="NIFTY",
    )
    assert spread_ce["hedge_benefit"] > 0
    assert spread_ce["required_margin"] < naked_ce["required_margin"]

    naked_pe = estimate_portfolio_margin(
        [{"side": "SELL", "option_type": "PE", "strike": 24000, "qty": 65, "en_px": 150.0}],
        spot_px=24000.0, symbol="NIFTY",
    )
    straddle = estimate_portfolio_margin(
        [
            {"side": "SELL", "option_type": "CE", "strike": 24000, "qty": 65, "en_px": 150.0},
            {"side": "SELL", "option_type": "PE", "strike": 24000, "qty": 65, "en_px": 150.0},
        ],
        spot_px=24000.0, symbol="NIFTY",
    )
    assert straddle["required_margin"] < (naked_ce["required_margin"] + naked_pe["required_margin"])


def test_insufficient_capital_rejects_entry_and_tracks_margin(tmp_path: Path):
    fdir = tmp_path / "fno"
    (fdir / "index").mkdir(parents=True)
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        f"""
        COPY (
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') + INTERVAL (m) MINUTE AS timestamp,
                   24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close,
                   0::BIGINT AS volume, '2026-06-30' AS trading_day, 'NIFTY' AS symbol
            FROM range(0, 380) t(m)
        ) TO '{fdir / "index" / "NIFTY.parquet"}' (FORMAT PARQUET)
        """
    )
    con.execute(
        f"""
        COPY (
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') + INTERVAL (m) MINUTE AS timestamp,
                   150.0 AS open, 160.0 AS high, 140.0 AS low, 155.0 AS close,
                   1000::BIGINT AS volume, 0::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            FROM range(0, 380) t(m)
        ) TO '{fdir / "options" / "NIFTY" / "2026-06-30.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()

    # Too little capital (10,000) -> must reject short CE entry
    res_low = run_options_backtest(
        {
            "symbol": "NIFTY", "start": "2026-06-30", "end": "2026-06-30",
            "capital": 10000.0, "entry_time": "09:20", "exit_time": "15:30",
            "legs": [{"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 50.0}],
        },
        fno_dir=str(fdir), catalog_path=str(tmp_path / "cat.duckdb"),
    )
    assert res_low["metrics"]["total_trades"] == 0
    assert res_low["margin_summary"]["margin_rejections"] == 1
    assert any(r["reason"] == "REJECTED_INSUFFICIENT_MARGIN" for r in res_low["rejected_structures"])

    # Sufficient capital (500,000) -> enters and settles at expiry
    res_ok = run_options_backtest(
        {
            "symbol": "NIFTY", "start": "2026-06-30", "end": "2026-06-30",
            "capital": 500000.0, "entry_time": "09:20", "exit_time": "15:30",
            "legs": [{"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 50.0}],
        },
        fno_dir=str(fdir), catalog_path=str(tmp_path / "cat.duckdb"),
    )
    assert res_ok["margin_summary"]["peak_margin_used"] > 100000.0
    assert res_ok["margin_summary"]["is_approximation"] is True
    assert len(res_ok["settlements"]) == 1
