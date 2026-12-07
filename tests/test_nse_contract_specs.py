from nse_engine.contract_specs import expected_expiry_weekday, get_contract_lot_size


def test_nifty_contract_aware_lot_sizes():
    assert get_contract_lot_size("NIFTY", "2024-03-28", "2024-03-20")[0] == 50
    assert get_contract_lot_size("NIFTY", "2024-05-02", "2024-04-29")[0] == 25
    assert get_contract_lot_size("NIFTY", "2024-12-26", "2024-11-25")[0] == 75
    assert get_contract_lot_size("NIFTY", "2026-01-27", "2026-01-05")[0] == 65
    lot, meta = get_contract_lot_size("NIFTY")
    assert lot == 65
    assert meta["circular"] == "NSE/FAOP/70616"


def test_banknifty_and_sensex_lot_sizes():
    assert get_contract_lot_size("BANKNIFTY", "2023-06-29", "2023-06-15")[0] == 25
    assert get_contract_lot_size("BANKNIFTY", "2023-08-31", "2023-08-10")[0] == 15
    assert get_contract_lot_size("BANKNIFTY", "2024-12-26", "2024-11-25")[0] == 30
    assert get_contract_lot_size("BANKNIFTY", "2025-07-31", "2025-07-10")[0] == 35
    assert get_contract_lot_size("BANKNIFTY", "2026-01-27", "2026-01-05")[0] == 30

    assert get_contract_lot_size("SENSEX", "2024-06-28", "2024-06-15")[0] == 10
    assert get_contract_lot_size("SENSEX", "2025-02-04", "2025-01-20")[0] == 20
    assert get_contract_lot_size("SENSEX", "2027-01-28", "2026-11-10")[0] == 25


def test_sep_2025_expiry_weekday_transition_and_holidays():
    assert expected_expiry_weekday("NIFTY", "2025-08-28")["expected_weekday"] == "Thu"
    assert expected_expiry_weekday("NIFTY", "2025-09-02")["expected_weekday"] == "Tue"
    assert expected_expiry_weekday("NIFTY", "2025-09-30")["expected_weekday"] == "Tue"
    assert expected_expiry_weekday("SENSEX", "2025-08-26")["expected_weekday"] == "Tue"
    assert expected_expiry_weekday("SENSEX", "2025-09-04")["expected_weekday"] == "Thu"
    hol = expected_expiry_weekday("SENSEX", "2025-10-01")
    assert hol["actual_weekday"] == "Wed"
    assert hol["holiday_shifted"] is True
