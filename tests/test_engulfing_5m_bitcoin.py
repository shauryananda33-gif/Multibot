from datetime import datetime
from zoneinfo import ZoneInfo

from config import LIVE_ASSET_MAP, resolve_account
from strategies.engulfing_66_sma_5m import Engulfing66SMA5m


def test_5m_engulf_strategy_includes_bitcoin_and_nse_indices():
    strategy = Engulfing66SMA5m()
    assert set(strategy.manifest.assets) == {"^NSEI", "^NSEBANK", "BTC-USD"}
    assert "BTC-USD" in LIVE_ASSET_MAP
    assert strategy.manifest.timeframes == ("5m",)


def test_5m_bitcoin_routes_to_global_paper_account_outside_ny_session():
    asset = LIVE_ASSET_MAP["BTC-USD"]
    at = datetime(2026, 11, 28, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert resolve_account("engulfing_66_sma_5m", asset, at, "nifty_5m") == "macro"


def test_5m_bitcoin_routes_to_ny_session_paper_account_during_ny_session():
    asset = LIVE_ASSET_MAP["BTC-USD"]
    at = datetime(2026, 11, 28, 22, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert resolve_account("engulfing_66_sma_5m", asset, at, "nifty_5m") == "ny_session"


def test_5m_live_scan_uses_five_day_fetch_window_but_keeps_explicit_backtests():
    from strategy_service import StrategyService

    assert StrategyService._live_fetch_period("engulfing_66_sma_5m", "30d") == "5d"
    assert StrategyService._live_fetch_period("engulfing_66_sma_5m", "60d") == "60d"
    assert StrategyService._live_fetch_period("sweep_v2", "30d") == "30d"
