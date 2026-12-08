"""Deterministic expiry-settlement rule tests (no real dataset required)."""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from nse_data.catalog import SETTLEMENT_RULE, SETTLEMENT_SESSION_CLOSE_HM, get_expiry_settlement_spot
from nse_engine.settlement import settle_option_at_expiry


def _write_spot(tmp_path: Path, rows: list[tuple[str, str, str, float]]) -> str:
    """rows = [(trading_day, ts_date, 'HH:MM', close)] written as TIMESTAMPTZ Asia/Kolkata."""
    fdir = tmp_path / "fno"
    (fdir / "index").mkdir(parents=True)
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    con.execute(
        "CREATE TABLE spot (timestamp TIMESTAMPTZ, open DOUBLE, high DOUBLE, low DOUBLE, "
        "close DOUBLE, volume BIGINT, trading_day VARCHAR, symbol VARCHAR)"
    )
    con.executemany(
        "INSERT INTO spot VALUES (TIMEZONE('Asia/Kolkata', CAST(? AS TIMESTAMP)), ?, ?, ?, ?, 0, ?, 'NIFTY')",
        [(f"{ts_date} {hm}:00", c, c, c, c, day) for day, ts_date, hm, c in rows],
    )
    con.execute(f"COPY spot TO '{fdir / 'index' / 'NIFTY.parquet'}' (FORMAT PARQUET)")
    con.close()
    return str(fdir)


def _regular(day: str, last_hm: str, base: float) -> list[tuple[str, str, str, float]]:
    h, m = 9, 15
    out: list[tuple[str, str, str, float]] = []
    i = 0
    while True:
        hm = f"{h:02d}:{m:02d}"
        out.append((day, day, hm, base + i))
        if hm == last_hm:
            return out
        i += 1
        m += 1
        if m == 60:
            h, m = h + 1, 0


def _fixture(tmp_path: Path) -> str:
    rows: list[tuple[str, str, str, float]] = []
    # Expiry day: full regular session 09:15..15:29 then flat after-hours 15:30..15:59.
    rows += _regular("2026-06-30", "15:29", 24000.0)
    rows += [("2026-06-30", "2026-06-30", f"15:{m:02d}", 99999.0) for m in range(30, 60)]
    rows += [("2026-06-30", "2026-06-30", "09:07", 11111.0)]  # pre-open tick
    rows += [("2026-06-30", "2026-06-30", "15:29", 24374.0)]  # exact duplicate closing bar
    # Truncated session: last regular bar is 15:20.
    rows += _regular("2026-06-29", "15:20", 23000.0)
    # After-hours only -> no eligible regular-session bar.
    rows += [("2026-07-01", "2026-07-01", f"15:{m:02d}", 88888.0) for m in range(31, 41)]
    # Regular-session rows but invalid OHLC (close <= 0).
    rows += [("2026-07-02", "2026-07-02", f"10:{m:02d}", 0.0) for m in range(0, 10)]
    # trading_day / IST-date mismatch -> excluded entirely.
    rows += [("2026-07-03", "2026-07-04", "09:20", 77777.0)]
    return _write_spot(tmp_path, rows)


def test_expiry_settlement_uses_last_regular_session_bar_not_after_hours(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-06-30", fno_dir=fdir)

    assert res["available"] is True
    assert res["settlement_rule"] == SETTLEMENT_RULE == "LAST_REGULAR_SESSION_BAR_CLOSE"
    assert res["settlement_is_proxy"] is True
    assert res["settlement_price"] == 24374.0
    assert res["settlement_ts"] == "2026-06-30 15:29:00+05:30"
    assert res["trading_day"] == "2026-06-30"
    # After-hours and pre-open rows are counted but excluded.
    assert res["post_session_rows"] == 30
    assert res["pre_session_rows"] == 1
    assert res["in_session_rows"] == 375
    # The duplicate closing bar was removed, not double-counted.
    assert res["duplicate_rows_removed"] == 1


def test_after_hours_observation_is_never_selected(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-06-30", fno_dir=fdir)
    assert res["settlement_price"] != 99999.0
    assert res["settlement_price"] != 11111.0


def test_missing_final_bar_falls_back_to_last_in_session_observation(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-06-29", fno_dir=fdir)
    assert res["available"] is True
    assert res["settlement_ts"] == "2026-06-29 15:20:00+05:30"
    assert res["settlement_price"] == 23000.0 + 365
    # Fallback behaviour is explicit, never silent.
    assert res["settlement_bar_hm"] == "15:20"
    assert res["settlement_is_session_close_bar"] is False
    assert res["settlement_fallback_used"] is True
    assert "15:29" in res["settlement_fallback_note"]


def test_session_close_bar_is_not_flagged_as_fallback(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-06-30", fno_dir=fdir)
    assert res["settlement_bar_hm"] == SETTLEMENT_SESSION_CLOSE_HM == "15:29"
    assert res["settlement_is_session_close_bar"] is True
    assert res["settlement_fallback_used"] is False


def test_no_regular_session_bar_fails_closed(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-07-01", fno_dir=fdir)
    assert res["available"] is False
    assert res["reason"] == "NO_REGULAR_SESSION_BAR"
    assert "settlement_price" not in res


def test_invalid_ohlc_rows_are_not_used_for_settlement(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-07-02", fno_dir=fdir)
    assert res["available"] is False
    assert res["reason"] == "NO_VALID_OHLC_ROWS"
    assert res["date_rows"] == 10
    assert res["valid_rows"] == 0


def test_trading_day_mismatch_is_rejected(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2026-07-03", fno_dir=fdir)
    assert res["available"] is False
    assert res["reason"] == "TRADING_DAY_MISMATCH"
    assert res["trading_day_mismatch_rows"] == 1


def test_absent_expiry_date_fails_closed(tmp_path):
    fdir = _fixture(tmp_path)
    res = get_expiry_settlement_spot("NIFTY", "2099-01-01", fno_dir=fdir)
    assert res["available"] is False
    assert res["reason"] == "DATE_NOT_IN_DATASET"


def test_missing_spot_file_fails_closed(tmp_path):
    res = get_expiry_settlement_spot("NIFTY", "2026-06-30", fno_dir=str(tmp_path))
    assert res["available"] is False
    assert res["reason"] == "SPOT_FILE_MISSING"


def test_settlement_ledger_propagates_rule_and_proxy_flag(tmp_path):
    fdir = _fixture(tmp_path)
    rec = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2026-06-30",
        strike=24000,
        option_type="CE",
        side="BUY",
        entry_px=150.0,
        qty=65,
        fno_dir=fdir,
    )
    assert rec["ok"] is True
    assert rec["underlying_settle_px"] == 24374.0
    assert rec["intrinsic_value"] == 374.0
    assert rec["settlement_rule"] == SETTLEMENT_RULE
    assert rec["settlement_is_proxy"] is True
    assert rec["settlement_ts"] == "2026-06-30 15:29:00+05:30"
    assert rec["settlement_bar_hm"] == "15:29"
    assert rec["settlement_is_session_close_bar"] is True
    assert rec["settlement_fallback_used"] is False


def test_settlement_ledger_surfaces_typed_unavailable_reason(tmp_path):
    fdir = _fixture(tmp_path)
    rec = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2026-07-01",
        strike=24000,
        option_type="PE",
        side="BUY",
        entry_px=100.0,
        qty=65,
        fno_dir=fdir,
    )
    assert rec["ok"] is False
    assert rec["status"] == "SETTLEMENT_VALUE_UNAVAILABLE"
    assert rec["reason"] == "NO_REGULAR_SESSION_BAR"
    assert "NO_REGULAR_SESSION_BAR" in rec["error"]


def test_override_is_not_marked_as_proxy(tmp_path):
    rec = settle_option_at_expiry(
        symbol="NIFTY",
        expiry_date="2026-06-30",
        strike=24000,
        option_type="CE",
        side="BUY",
        entry_px=150.0,
        qty=65,
        underlying_settle_override=24250.0,
    )
    assert rec["ok"] is True
    assert rec["settlement_rule"] == "EXPLICIT_OVERRIDE"
    assert rec["settlement_is_proxy"] is False
    assert rec["settlement_fallback_used"] is False


@pytest.mark.parametrize("symbol", ["NIFTY", "BANKNIFTY", "SENSEX"])
def test_rule_is_symbol_agnostic(tmp_path, symbol):
    res = get_expiry_settlement_spot(symbol, "2026-06-30", fno_dir=str(tmp_path))
    assert res["settlement_rule"] == SETTLEMENT_RULE
    assert res["available"] is False
