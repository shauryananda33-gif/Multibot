from config import (
    ACCOUNT_SIZE_INR,
    LEVERAGE,
    LIVE_ASSET_MAP,
    RISK_PER_TRADE_INR,
    SIGNAL_FRESHNESS_HOURS,
)
from signal_gate import MAX_MESSAGE_SEND_COUNT


def test_core_trading_and_universe_invariants():
    assert len(LIVE_ASSET_MAP) == 25
    assert ACCOUNT_SIZE_INR == 100_000.0
    assert RISK_PER_TRADE_INR == 2_000.0
    assert LEVERAGE == 1.0
    assert SIGNAL_FRESHNESS_HOURS == 1
    assert MAX_MESSAGE_SEND_COUNT == 2
