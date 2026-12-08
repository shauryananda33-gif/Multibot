from nse_engine.cost_model import BrokeragePlan, calculate_futures_costs, calculate_options_costs


def test_configurable_brokerage_separated_from_statutory():
    zero_broker = BrokeragePlan(broker_name="Zero Plan", model="flat_per_order", rate=0.0, is_default_assumption=False)
    default_broker = BrokeragePlan()  # Rs 20/order assumption

    c_zero = calculate_options_costs(100000.0, 100000.0, trade_date="2025-06-01", symbol="NIFTY", brokerage_plan=zero_broker)
    c_def = calculate_options_costs(100000.0, 100000.0, trade_date="2025-06-01", symbol="NIFTY", brokerage_plan=default_broker)

    assert c_zero["brokerage"] == 0.0
    assert c_def["brokerage"] == 40.0
    assert c_zero["stt"] == c_def["stt"]
    assert c_def["brokerage_plan"]["is_default_assumption"] is True


def test_oct_2024_and_apr_2026_stt_transitions():
    pre = calculate_options_costs(100000.0, 100000.0, trade_date="2024-09-15", symbol="NIFTY")
    oct24 = calculate_options_costs(100000.0, 100000.0, trade_date="2024-11-15", symbol="NIFTY")
    apr26 = calculate_options_costs(100000.0, 100000.0, trade_date="2026-05-15", symbol="NIFTY")

    assert pre["regime"] == "PRE_OCT_2024"
    assert oct24["regime"] == "FINANCE_ACT_2024_10"
    assert apr26["regime"] == "FINANCE_ACT_2026_04"
    assert pre["stt"] < oct24["stt"] < apr26["stt"]

    f_pre = calculate_futures_costs(1000000.0, 1000000.0, trade_date="2024-09-15")
    f_oct = calculate_futures_costs(1000000.0, 1000000.0, trade_date="2024-11-15")
    f_apr = calculate_futures_costs(1000000.0, 1000000.0, trade_date="2026-05-15")
    assert f_pre["stt"] < f_oct["stt"] < f_apr["stt"]


def test_nse_vs_bse_exchange_charges_and_exercise_stt():
    nse = calculate_options_costs(100000.0, 100000.0, trade_date="2025-06-01", symbol="NIFTY")
    bse = calculate_options_costs(100000.0, 100000.0, trade_date="2025-06-01", symbol="SENSEX")
    assert nse["exchange"] == "NSE"
    assert bse["exchange"] == "BSE"
    assert nse["exch_fee_verified"] is True
    assert bse["exch_fee_verified"] is True
    assert nse["exchange_txn"] != bse["exchange_txn"]

    bse_pre = calculate_options_costs(100000.0, 100000.0, trade_date="2024-06-01", symbol="SENSEX")
    assert bse_pre["exch_fee_verified"] is False
    assert "UNVERIFIED_SLAB_APPROXIMATION" in bse_pre["exch_fee_note"]

    ex_pre = calculate_options_costs(
        50000.0, 0.0, trade_date="2025-06-01", symbol="NIFTY",
        is_expiry_exercise=True, settlement_value_turnover=200000.0,
    )
    assert ex_pre["stt"] == 250.0  # 0.125% pre-Apr 2026

    ex_apr26 = calculate_options_costs(
        50000.0, 0.0, trade_date="2026-06-01", symbol="NIFTY",
        is_expiry_exercise=True, settlement_value_turnover=200000.0,
    )
    assert ex_apr26["stt"] == 300.0  # 0.15% Apr 2026+
