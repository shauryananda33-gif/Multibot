import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "dashboard.html").read_text(encoding="utf-8")
APP = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
FOUNDATION = (ROOT / "static" / "foundation.css").read_text(encoding="utf-8")
OVERRIDES = (ROOT / "static" / "appearance-overrides.css").read_text(encoding="utf-8")


def test_v36_shell_contains_the_five_live_pages():
    for page in ("overview", "signals", "history", "calendar", "tools"):
        assert f'id="page-{page}"' in HTML
    assert 'data-theme="dark"' in HTML
    assert 'data-style="terminal"' in HTML
    assert 'data-accent="emerald"' in HTML


def test_every_static_app_dom_lookup_exists_in_the_html():
    ids = set(re.findall(r'\$\("([A-Za-z][A-Za-z0-9_-]*)"\)', APP))
    present = set(re.findall(r'id="([^"]+)"', HTML))
    missing = sorted(ids - present)
    assert not missing, f"app.js references missing dashboard elements: {missing}"


def test_dashboard_data_is_same_origin_public_read_only_and_etag_aware():
    assert 'fetch("/api/dashboard"' in APP
    assert "If-None-Match" in APP and "r.status === 304" in APP
    assert "Authorization" not in APP and "Bearer " not in APP
    assert 'id="connBanner"' in HTML


def test_dashboard_renders_the_actual_snapshot_sections():
    for ident in ("ovEquity", "ovPnl", "ovOpen", "ovSigList", "sigList",
                  "histPanelOpen", "histPanelClosed", "histPanelScans"):
        assert f'id="{ident}"' in HTML
    for renderer in ("renderOverview", "renderSignals", "renderHistory"):
        assert f"{renderer}()" in APP


def test_current_theme_and_layout_layers_are_loaded_in_order():
    order = re.findall(r'href="/?([a-z-]+\.css)\?v=[^"]+"', HTML)
    assert order == ["styles.css", "foundation.css", "appearance-overrides.css"]
    assert "--base-bg" in CSS and "--text" in CSS
    assert "--ui-collapse-size" in FOUNDATION
    assert ".appearance-style-grid" in OVERRIDES


def test_mobile_navigation_and_reduced_motion_have_responsive_rules():
    assert "data-page=" in HTML
    assert "@media" in CSS and "@media" in FOUNDATION
    assert "prefers-reduced-motion" in CSS or "prefers-reduced-motion" in FOUNDATION


def test_backtest_keeps_generated_signals_separate_from_completed_trades():
    assert "/api/backtest?" in APP
    assert "signals" in APP and "trades" in APP
    assert "Historical Backtest" in HTML and 'id="btResults"' in HTML


def test_tools_strategy_contract_shows_supported_assets_and_routed_books():
    app = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "s.assets" in app
    assert 'Object.values(s.routes || {}).flat().map(acctName)' in app


def test_overview_keeps_directional_signals_visible_for_24_hours():
    assert "SIGNAL_DISPLAY_RETENTION_MS = 24 * 60 * 60 * 1000" in APP
    assert "signalWithinDisplayRetention(s)" in APP
    assert "const recentSignals = sigs.filter" in APP
    assert "No signals in the last 24 hours" in APP
    assert "Visible for 24h" in HTML


def test_chart_tab_ships_the_full_engine_on_stored_parquet():
    """The Chart tab runs the vendored OpenAlgo engine, not a reduced widget."""
    assert 'data-page="chart"' in HTML
    assert 'id="page-chart"' in HTML
    for ident in ("chartPro", "chartMeta", "chartWhy", "chartReloadBtn", "chartReplayBtn",
                  "chartAsset", "chartExpiry", "chartStrike", "chartOptType",
                  "chartReplayBar", "stratScript", "stratRun"):
        assert f'id="{ident}"' in HTML, f"Chart tab is missing #{ident}"
    for asset in ("openalgo-charts.standalone.js", "openalgo-charts.draw.standalone.js",
                  "openalgo-charts.indicators.standalone.js", "openalgo-charts.widget.standalone.js"):
        assert f'src="/vendor/openalgo-charts/{asset}"' in HTML
        assert (ROOT / "static" / "vendor" / "openalgo-charts" / asset).is_file()
    # Apache-2.0 attribution travels with the vendored engine.
    vendor = ROOT / "static" / "vendor" / "openalgo-charts"
    assert (vendor / "LICENSE").is_file() and (vendor / "NOTICE").is_file()
    assert 'src="/chart_pro.js?v=' in HTML
    assert "initChartTab" in APP and "renderChartProTerminal" in APP


def test_chart_terminal_serves_every_stored_asset_and_nothing_live():
    terminal = (ROOT / "static" / "chart_pro.js").read_text(encoding="utf-8")
    for fragment in ("OpenAlgoCharts", "createWidget", "/api/chart/assets", "/api/chart/bars",
                     "/api/chart/search", "ReplayController", "setMarkers", "/api/pylab/run"):
        assert fragment in terminal, f"chart terminal is missing {fragment}"
    lowered = terminal.lower()
    for forbidden in ("yfinance", "websocket", "wss://", "nseindia.com", "api.openalgo"):
        assert forbidden not in lowered, f"chart terminal must not carry {forbidden}"


def test_chart_replay_reads_only_the_stored_dataset():
    terminal = (ROOT / "static" / "chart_terminal.js").read_text(encoding="utf-8")
    # Controls an operator needs: symbol, timeframe, date jump, replay speed/reset.
    for fragment in ("showSymbol", "after_ts", "before_ts", "_repSpeed", "_repReset",
                     "_date", "_go", "/api/chart/candles"):
        assert fragment in terminal, f"chart terminal is missing {fragment}"
    # No live feed, broker SDK or scraping in the charting path.
    lowered = terminal.lower()
    for forbidden in ("yfinance", "websocket", "wss://", "openalgo", "nseindia.com"):
        assert forbidden not in lowered


def test_chart_errors_are_explained_rather_than_swallowed():
    terminal = (ROOT / "static" / "chart_terminal.js").read_text(encoding="utf-8")
    assert "explainError" in terminal
    for status in ("401", "403", "404", "422", "503"):
        assert f"status === {status}" in terminal, f"chart does not translate HTTP {status}"
    # A failed load must clear the canvas instead of leaving stale bars behind.
    assert "renderBuffer([], false)" in terminal
