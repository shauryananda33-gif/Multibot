"""Options metrics conventions, reconciliation and expiry-selection tests."""
from __future__ import annotations

from pathlib import Path

import duckdb

from nse_engine.options import _compute_metrics, _select_expiry, run_options_backtest


def _trade(date: str, net: float, gross: float | None = None, costs: float = 0.0) -> dict:
    return {"date": date, "net_pnl": net, "gross_pnl": net if gross is None else gross, "costs": costs}


def test_win_rate_is_trade_level_and_day_rate_is_separate():
    trades = [_trade("2026-06-01", 100.0), _trade("2026-06-01", -50.0), _trade("2026-06-02", 30.0)]
    settlements = [{"ok": False, "status": "SETTLEMENT_VALUE_UNAVAILABLE"}]
    m = _compute_metrics(trades, settlements, 1000.0)

    assert m["wins"] == 2 and m["losses"] == 1
    assert m["win_rate"] == m["win_rate_pct"] == m["trade_win_rate_pct"] == 66.7
    assert m["day_win_rate_pct"] == 100.0
    assert m["settled_legs"] == 0
    assert m["settlement_failures"] == 1
    assert m["expectancy_inr"] == round(80.0 / 3, 2)
    assert m["avg_win_inr"] == 65.0
    assert m["avg_loss_inr"] == -50.0
    assert m["expectancy_per_day_inr"] == 40.0
    assert m["avg_day_win_inr"] == 40.0


def test_empty_result_reports_all_conventions():
    m = _compute_metrics([], [], 1000.0)
    for key in ("win_rate", "trade_win_rate_pct", "day_win_rate_pct", "expectancy_inr",
                "expectancy_per_day_inr", "avg_day_win_inr", "avg_day_loss_inr",
                "settled_legs", "settlement_failures"):
        assert key in m


def test_monthly_selection_uses_last_expiry_of_the_month():
    expiries = [
        {"expiry": "2026-06-02", "min_day": "2026-05-01", "max_day": "2026-06-02"},
        {"expiry": "2026-06-09", "min_day": "2026-05-01", "max_day": "2026-06-09"},
        {"expiry": "2026-06-30", "min_day": "2026-05-01", "max_day": "2026-06-30"},
        {"expiry": "2026-07-07", "min_day": "2026-06-01", "max_day": "2026-07-07"},
    ]
    assert _select_expiry(expiries, "2026-06-10", "monthly")["expiry"] == "2026-06-30"
    assert _select_expiry(expiries, "2026-06-10", "weekly")["expiry"] == "2026-06-30"


def test_monthly_selection_rolls_to_next_month_not_farthest_expiry():
    expiries = [
        {"expiry": "2026-07-28", "min_day": "2026-06-01", "max_day": "2026-07-28"},
        {"expiry": "2026-08-25", "min_day": "2026-06-01", "max_day": "2026-08-25"},
        {"expiry": "2026-09-29", "min_day": "2026-06-01", "max_day": "2026-09-29"},
    ]
    # No remaining July expiry -> last August expiry, never the farthest (September) one.
    assert _select_expiry(expiries, "2026-07-29", "monthly")["expiry"] == "2026-08-25"
    assert _select_expiry(expiries, "2026-07-29", "weekly")["expiry"] == "2026-08-25"


def _make_fixture(tmp_path: Path) -> Path:
    fdir = tmp_path / "fno"
    (fdir / "index").mkdir(parents=True)
    (fdir / "options" / "NIFTY").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        f"""
        COPY (
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') + INTERVAL (i) MINUTE AS timestamp,
                   24000.0 AS open, 24010.0 AS high, 23990.0 AS low, 24005.0 AS close,
                   0::BIGINT AS volume, '2026-06-30' AS trading_day, 'NIFTY' AS symbol
            FROM range(0, 375) t(i)
        ) TO '{fdir / "index" / "NIFTY.parquet"}' (FORMAT PARQUET)
        """
    )
    con.execute(
        f"""
        COPY (
            SELECT TIMEZONE('Asia/Kolkata', TIMESTAMP '2026-06-30 09:15:00') + INTERVAL (i) MINUTE AS timestamp,
                   150.0 AS open, 160.0 AS high, 140.0 AS low, 155.0 AS close,
                   1000::BIGINT AS volume, 50000::BIGINT AS open_interest,
                   '2026-06-30' AS trading_day, 'NIFTY' AS symbol,
                   24000::INTEGER AS strike, 'CE' AS option_type, '2026-06-30' AS expiry
            FROM range(0, 375) t(i)
        ) TO '{fdir / "options" / "NIFTY" / "2026-06-30.parquet"}' (FORMAT PARQUET)
        """
    )
    con.close()
    return fdir


def _cfg(capital: float = 500000.0) -> dict:
    return {
        "symbol": "NIFTY",
        "start": "2026-06-30",
        "end": "2026-06-30",
        "capital": capital,
        "entry_time": "09:20",
        "exit_time": "15:30",
        "expiry_filter": "0dte",
        "legs": [{"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 90.0}],
    }


def test_trade_and_settlement_pnl_reconcile_to_capital_delta(tmp_path):
    fdir = _make_fixture(tmp_path)
    res = run_options_backtest(_cfg(), fno_dir=str(fdir), catalog_path=str(tmp_path / "cat.duckdb"))

    rec = res["reconciliation"]
    assert rec["reconciles"] is True
    assert rec["unsettled_legs"] == 0
    assert rec["combined_net_pnl"] == rec["metrics_net_pnl"] == rec["capital_delta"]
    assert res["margin_summary"]["ending_available_capital"] == round(500000.0 + rec["capital_delta"], 2)
    assert res["unsettled_legs"] == []
    assert res["margin_summary"]["settlement_failures"] == 0
    assert "MARGIN_CHECKED_ONCE_AT_ENTRY" in res["margin_summary"]["margin_release_semantics"]
    assert res["settlements"] and res["settlements"][0]["settlement_rule"] == "LAST_REGULAR_SESSION_BAR_CLOSE"
    disc = res["settlement_disclosure"]
    assert disc["settlement_rule"] == "LAST_REGULAR_SESSION_BAR_CLOSE"
    assert disc["is_proxy"] is True
    assert disc["official_exchange_settlement_available"] is False
    assert disc["settled_legs"] == 1 and disc["settlement_failures"] == 0
    assert disc["fallback_legs"] == 0
    assert disc["override_parameter"] == "underlying_settle_override"


def test_unavailable_settlement_is_surfaced_not_silently_dropped(tmp_path, monkeypatch):
    fdir = _make_fixture(tmp_path)
    import nse_engine.options as opt_mod

    def _fake_settle(**_kwargs):
        return {
            "ok": False,
            "status": "SETTLEMENT_VALUE_UNAVAILABLE",
            "reason": "NO_REGULAR_SESSION_BAR",
            "record_type": "EXPIRY_SETTLEMENT",
            "settlement_rule": "LAST_REGULAR_SESSION_BAR_CLOSE",
        }

    monkeypatch.setattr(opt_mod, "settle_option_at_expiry", _fake_settle)
    res = run_options_backtest(_cfg(), fno_dir=str(fdir), catalog_path=str(tmp_path / "cat.duckdb"))

    assert len(res["unsettled_legs"]) == 1
    assert res["unsettled_legs"][0]["reason"] == "NO_REGULAR_SESSION_BAR"
    assert res["reconciliation"]["unsettled_legs"] == 1
    assert res["metrics"]["settlement_failures"] == 1
    assert res["metrics"]["settled_legs"] == 0
    assert any(
        r["reason"].startswith("SETTLEMENT_VALUE_UNAVAILABLE:") for r in res["rejected_structures"]
    )
    assert res["coverage_report"]["unsettled_leg_count"] == 1
    assert res["settlement_disclosure"]["settlement_failures"] == 1
    assert res["settlement_disclosure"]["settled_legs"] == 0
