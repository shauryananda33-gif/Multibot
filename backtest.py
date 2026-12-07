"""Registry-driven backtesting and transparent strategy scoring."""
from __future__ import annotations
from dataclasses import dataclass, asdict, field
import math
import pandas as pd
from config import ACCOUNT_SIZES, LIVE_ASSET_MAP, USD_TO_INR
from trading import AccountState, quantity_for_risk
from fsm_states import ExitReason
from strategies.base import Signal

@dataclass(frozen=True)
class BacktestTrade:
    timestamp: pd.Timestamp; direction: str; entry: float; exit: float; pnl: float; bars_held: int
    account: str = ""; risk_inr: float = 0.0
    exit_timestamp: pd.Timestamp | None = None; exit_reason: str = ""

@dataclass(frozen=True)
class BacktestMetrics:
    return_pct: float; max_drawdown_pct: float; sharpe: float; sortino: float; win_rate_pct: float
    profit_factor: float; number_of_trades: int; average_trade: float; max_losing_streak: int
    exposure_pct: float; risk_adjusted_performance: float; rating: float; rating_label: str; breakdown: dict

@dataclass(frozen=True)
class BacktestResult:
    strategy: str; strategy_version: str; symbol: str; starting_account: float
    signals: tuple[Signal,...]; trades: tuple[BacktestTrade,...]; metrics: BacktestMetrics; parameters: dict
    diagnostics: dict = field(default_factory=dict)

def _bounded_ratio(value, limit=10.0):
    if not math.isfinite(value): return limit if value>0 else -limit
    return float(max(-limit,min(limit,value)))

def _annualized_sharpe(returns, periods_per_year=252):
    if len(returns)<2: return 0.0
    deviation=float(returns.std(ddof=1))
    if not math.isfinite(deviation) or deviation<=1e-12: return 0.0
    return _bounded_ratio(float(returns.mean()/deviation*math.sqrt(periods_per_year)))

def _sortino(returns, periods_per_year=252):
    if len(returns)<2: return 0.0
    mean=float(returns.mean())
    downside=returns[returns<0]
    if len(downside)==0: return 10.0 if mean>0 else 0.0
    d=float(downside.std(ddof=1)) if len(downside)>1 else abs(float(downside.iloc[0]))
    if not math.isfinite(d) or d<=1e-12: return 10.0 if mean>0 else 0.0
    return _bounded_ratio(float(mean/d*math.sqrt(periods_per_year)))

def score_metrics(metrics_raw):
    # Transparent bounded component score. Extremes are capped to avoid one metric dominating.
    ret=max(0,min(100,50+metrics_raw["return_pct"]*1.5))
    risk=max(0,min(100,100-metrics_raw["max_drawdown_pct"]*2.5))
    consistency=max(0,min(100,metrics_raw["win_rate_pct"]*1.25))
    efficiency=max(0,min(100,50+metrics_raw["sharpe"]*20+metrics_raw["sortino"]*10))
    sample=min(100,metrics_raw["number_of_trades"]*0.5)
    pf=min(100,metrics_raw["profit_factor"]*40) if math.isfinite(metrics_raw["profit_factor"]) else 100
    breakdown={"performance":round((ret+pf)/2,2),"risk":round(risk,2),"consistency":round(consistency,2),"efficiency":round(efficiency,2),"robustness":round((sample+max(0,100-metrics_raw["max_losing_streak"]*8))/2,2)}
    raw=breakdown["performance"]*.25+breakdown["risk"]*.25+breakdown["consistency"]*.20+breakdown["efficiency"]*.15+breakdown["robustness"]*.15
    confidence=min(1.0,metrics_raw["number_of_trades"]/100)
    rating=50+(raw-50)*confidence
    label="Exceptional" if rating>=90 else "Strong" if rating>=80 else "Good" if rating>=70 else "Moderate" if rating>=60 else "Weak" if rating>=50 else "Poor"
    return round(max(0,min(100,rating)),2),label,breakdown

def _validate_candles(candles: pd.DataFrame) -> pd.DataFrame:
    """Reject malformed or ambiguous history before it can affect a simulation."""
    if not isinstance(candles, pd.DataFrame) or not isinstance(candles.index, pd.DatetimeIndex):
        raise ValueError("Backtest candles must use a timezone-aware DatetimeIndex")
    if candles.index.tz is None:
        raise ValueError("Backtest timestamps must be timezone-aware")
    required = ("open", "high", "low", "close")
    missing = [column for column in required if column not in candles.columns]
    if missing:
        raise ValueError("Backtest candles are missing OHLC columns: " + ", ".join(missing))
    frame = candles.copy().sort_index()
    if frame.index.has_duplicates:
        raise ValueError("Backtest candles contain duplicate timestamps")
    if len(frame) < 2:
        raise ValueError("Backtest requires at least two candles")
    for column in required:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    values = frame[list(required)]
    if values.isna().any().any() or not values.map(lambda value: math.isfinite(float(value))).all().all():
        raise ValueError("Backtest OHLC data contains missing or non-finite values")
    if (values <= 0).any().any():
        raise ValueError("Backtest OHLC prices must be positive")
    invalid_high = frame["high"] < frame[["open", "close"]].max(axis=1)
    invalid_low = frame["low"] > frame[["open", "close"]].min(axis=1)
    if invalid_high.any() or invalid_low.any():
        raise ValueError("Backtest OHLC data contains impossible high/low values")
    return frame


def _simulate(frame, strategy, symbol, account, account_resolver=None, start_at=None, fx_rate_series=None):
    """Causal single-position simulation using the next candle's open as fill.

    Signal slot i is evaluated with information available at the open of candle
    i. Stops/targets are active during that candle. If both are touched in one
    candle, stop-loss wins (conservative OHLC-only assumption).
    """
    signals = []
    trades = []
    f = frame
    asset = LIVE_ASSET_MAP[symbol]
    if asset.currency == "JPY" and fx_rate_series is None:
        raise ValueError("JPY-quoted backtests require a historical USD/JPY conversion series")
    base_fx_rate = 1.0 if asset.currency == "INR" else USD_TO_INR

    def fx_at(timestamp):
        if fx_rate_series is None:
            return base_fx_rate
        value = float(fx_rate_series.loc[timestamp])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid historical INR conversion rate at {timestamp}")
        return value

    precomputed = strategy.backtest_signals(symbol, f)
    if precomputed is not None and len(precomputed) != len(f):
        raise ValueError("Strategy backtest_signals must return one signal per input candle")

    first_index = 1
    if start_at is not None:
        cutoff = pd.Timestamp(start_at)
        if cutoff.tzinfo is None:
            raise ValueError("Backtest start_at must be timezone-aware")
        cutoff = cutoff.tz_convert(f.index.tz)
        first_index = max(1, int(f.index.searchsorted(cutoff, side="left")))
    if first_index >= len(f):
        raise ValueError("No candles fall inside the requested backtest period")

    # Resolve all accounts represented by the historical execution timestamps,
    # not the wall-clock time at which somebody happens to request a backtest.
    if account_resolver is None:
        account_keys = {account.name.lower()}
    else:
        account_keys = {str(account_resolver(ts)).strip().lower() for ts in f.index[first_index:]}
    if not account_keys or any(not key for key in account_keys):
        raise ValueError("Backtest account routing returned an empty account")
    books = {
        key: AccountState(name=key, starting_balance=float(ACCOUNT_SIZES[key]),
                          balance=float(ACCOUNT_SIZES[key]))
        for key in sorted(account_keys)
    }
    starting_balance = sum(book.starting_balance for book in books.values())
    equity = starting_balance
    peak = equity
    max_dd = 0.0
    exposure_bars = 0
    daily_counts = {}
    asset_daily_counts = {}
    daily_equity = {}
    max_per_asset_setting = (strategy.manifest.parameters.get("max_trades_per_asset") or {}).get("default")
    max_per_asset = int(max_per_asset_setting) if max_per_asset_setting is not None else None
    execution_diagnostics = {
        "blocked_open_position": 0,
        "blocked_daily_limit": 0,
        "blocked_asset_daily_limit": 0,
        "invalid_signal_levels": 0,
        "entry_gap_skips": 0,
        "sizing_rejections": 0,
    }
    next_eligible = first_index

    for i in range(first_index, len(f)):
        ts = f.index[i]
        if precomputed is not None:
            signal = precomputed[i]
        else:
            signal = strategy.backtest_signal(symbol, f.iloc[:i + 1], now=ts)
        signals.append(signal)

        # Signals are retained even while a position is open; only execution
        # is blocked until the previous position has exited.
        if i < next_eligible:
            if signal.is_directional:
                execution_diagnostics["blocked_open_position"] += 1
            continue
        if not signal.is_directional:
            continue
        if signal.stop_loss is None or signal.take_profit is None:
            execution_diagnostics["invalid_signal_levels"] += 1
            continue

        account_key = str(account_resolver(ts)).strip().lower() if account_resolver else account.name.lower()
        book = books.get(account_key)
        if book is None:
            raise ValueError(f"Historical account routing returned an unregistered account: {account_key}")
        day = ts.tz_convert("Asia/Kolkata").date()
        day_key = (account_key, day)
        if daily_counts.get(day_key, 0) >= book.daily_trade_limit:
            execution_diagnostics["blocked_daily_limit"] += 1
            continue
        asset_day_key = (account_key, symbol, day)
        if max_per_asset is not None and asset_daily_counts.get(asset_day_key, 0) >= max_per_asset:
            execution_diagnostics["blocked_asset_daily_limit"] += 1
            continue

        # The signal is confirmed using the previous completed candle. A
        # tradable fill is the next candle's open, never the previous close.
        entry = float(f.open.iloc[i])
        sl = float(signal.stop_loss)
        tp = float(signal.take_profit)
        reference_entry = float(signal.entry or f.close.iloc[i - 1])
        if signal.direction == "BUY":
            if not sl < reference_entry < tp or not sl < entry < tp:
                execution_diagnostics["entry_gap_skips"] += 1
                continue
        else:
            if not tp < reference_entry < sl or not tp < entry < sl:
                execution_diagnostics["entry_gap_skips"] += 1
                continue
        entry_fx_rate = fx_at(ts)
        try:
            qty = quantity_for_risk(entry, sl, account=book, fx_rate=entry_fx_rate)
        except ValueError:
            execution_diagnostics["sizing_rejections"] += 1
            continue

        direction_sign = 1.0 if signal.direction == "BUY" else -1.0
        exit_price = None
        exit_i = i
        exit_reason = ExitReason.END_OF_DATA.value
        for j in range(i, len(f)):
            op = float(f.open.iloc[j])
            hi = float(f.high.iloc[j])
            lo = float(f.low.iloc[j])
            if signal.direction == "BUY":
                # Gaps fill at the open; otherwise intrabar stop is evaluated
                # before target when OHLC cannot reveal which happened first.
                if op <= sl:
                    exit_price, exit_i, exit_reason = op, j, ExitReason.STOP_LOSS_GAP.value
                    break
                if op >= tp:
                    exit_price, exit_i, exit_reason = op, j, ExitReason.TAKE_PROFIT_GAP.value
                    break
                if lo <= sl:
                    exit_price, exit_i, exit_reason = sl, j, ExitReason.STOP_LOSS.value
                    break
                if hi >= tp:
                    exit_price, exit_i, exit_reason = tp, j, ExitReason.TAKE_PROFIT.value
                    break
            else:
                if op >= sl:
                    exit_price, exit_i, exit_reason = op, j, ExitReason.STOP_LOSS_GAP.value
                    break
                if op <= tp:
                    exit_price, exit_i, exit_reason = op, j, ExitReason.TAKE_PROFIT_GAP.value
                    break
                if hi >= sl:
                    exit_price, exit_i, exit_reason = sl, j, ExitReason.STOP_LOSS.value
                    break
                if lo <= tp:
                    exit_price, exit_i, exit_reason = tp, j, ExitReason.TAKE_PROFIT.value
                    break

            # Track unrealised equity at each candle close while a position is
            # open. This prevents drawdown and daily risk ratios from ignoring
            # losses that later recover before the exit.
            mark_price = float(f.close.iloc[j])
            mark_fx_rate = fx_at(f.index[j])
            mark_pnl = (mark_price - entry) * qty * direction_sign * mark_fx_rate
            mark_equity = equity + mark_pnl
            peak = max(peak, mark_equity)
            max_dd = max(max_dd, (peak - mark_equity) / peak * 100 if peak > 0 else 0.0)
            daily_equity[f.index[j].normalize()] = mark_equity

        if exit_price is None:
            exit_price = float(f.close.iloc[-1])
            exit_i = len(f) - 1

        exit_fx_rate = fx_at(f.index[exit_i])
        pnl = (exit_price - entry) * qty * direction_sign * exit_fx_rate
        risk_inr = abs(entry - sl) * qty * entry_fx_rate
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100 if peak > 0 else 0.0)
        daily_equity[f.index[exit_i].normalize()] = equity
        exposure_bars += max(1, exit_i - i + 1)
        trades.append(BacktestTrade(
            ts, signal.direction, entry, exit_price, pnl, exit_i - i + 1,
            account_key, risk_inr, f.index[exit_i], exit_reason,
        ))
        daily_counts[day_key] = daily_counts.get(day_key, 0) + 1
        asset_daily_counts[asset_day_key] = asset_daily_counts.get(asset_day_key, 0) + 1
        next_eligible = exit_i + 1

    return (
        signals, trades, equity, max_dd, exposure_bars, starting_balance,
        len(f) - first_index, daily_equity, execution_diagnostics,
    )


def backtest_strategy(strategy, symbol, candles, *, account=None, parameters=None, account_resolver=None, start_at=None, fx_rate_series=None):
    frame = _validate_candles(candles)
    if symbol not in LIVE_ASSET_MAP:
        raise ValueError(f"Unsupported backtest symbol: {symbol}")
    account_key = str(account or strategy.manifest.account).lower()
    if account_key not in ACCOUNT_SIZES:
        raise ValueError(f"Unknown backtest account: {account_key}")
    book = AccountState(name=account_key, starting_balance=float(ACCOUNT_SIZES[account_key]),
                        balance=float(ACCOUNT_SIZES[account_key]))
    if fx_rate_series is not None:
        if not isinstance(fx_rate_series, pd.Series) or not isinstance(fx_rate_series.index, pd.DatetimeIndex) or fx_rate_series.index.tz is None:
            raise ValueError("Historical FX conversion must use a timezone-aware DatetimeIndex")
        fx_rate_series = pd.to_numeric(fx_rate_series.reindex(frame.index), errors="coerce")
        if fx_rate_series.isna().any() or (fx_rate_series <= 0).any() or not fx_rate_series.map(math.isfinite).all():
            raise ValueError("Historical FX conversion does not cover every backtest candle")
    signals, trades, equity, max_dd, exposure_bars, starting_balance, period_candles, daily_equity, execution_diagnostics = _simulate(
        frame, strategy, symbol, book, account_resolver=account_resolver,
        start_at=start_at, fx_rate_series=fx_rate_series,
    )
    pnls = pd.Series([trade.pnl for trade in trades], dtype=float)
    wins = pnls[pnls > 0]
    losses = pnls[pnls < 0]
    pf = float(wins.sum() / abs(losses.sum())) if losses.sum() != 0 else (float("inf") if wins.sum() > 0 else 0.0)
    # Risk ratios use daily mark-to-market portfolio returns, including
    # unrealised P&L while a position remains open and zero-return days.
    period_index = frame.index
    if start_at is not None:
        cutoff = pd.Timestamp(start_at).tz_convert(frame.index.tz)
        period_index = period_index[period_index >= cutoff]
    trading_days = pd.DatetimeIndex(period_index.normalize().unique()).sort_values()
    daily_equity_series = pd.Series(daily_equity, dtype=float).sort_index()
    daily_equity_series = daily_equity_series.reindex(trading_days).ffill().fillna(starting_balance)
    prior_equity = daily_equity_series.shift(1).fillna(starting_balance)
    returns = daily_equity_series.divide(prior_equity.replace(0.0, float("nan"))).subtract(1.0).fillna(0.0)
    periods_per_year = 365 if LIVE_ASSET_MAP[symbol].asset_type == "crypto" else 252
    win_rate = float((pnls > 0).mean() * 100) if len(pnls) else 0.0
    average = float(pnls.mean()) if len(pnls) else 0.0
    streak = max_streak = 0
    for value in pnls:
        streak = streak + 1 if value < 0 else 0
        max_streak = max(max_streak, streak)
    exposure = min(100.0, exposure_bars / max(1, period_candles) * 100)
    raw = {
        "return_pct": (equity / starting_balance - 1) * 100 if starting_balance else 0.0,
        "max_drawdown_pct": max_dd,
        "sharpe": _annualized_sharpe(returns, periods_per_year),
        "sortino": _sortino(returns, periods_per_year),
        "win_rate_pct": win_rate,
        "profit_factor": pf,
        "number_of_trades": len(trades),
        "average_trade": average,
        "max_losing_streak": max_streak,
        "exposure_pct": exposure,
    }
    raw["risk_adjusted_performance"] = min(100.0, max(0.0, raw["sharpe"]) * max(0.0, raw["sortino"]))
    rating, label, breakdown = score_metrics(raw)
    metrics = BacktestMetrics(
        raw["return_pct"], raw["max_drawdown_pct"], raw["sharpe"], raw["sortino"],
        raw["win_rate_pct"], raw["profit_factor"], raw["number_of_trades"],
        raw["average_trade"], raw["max_losing_streak"], raw["exposure_pct"],
        raw["risk_adjusted_performance"], rating, label, breakdown,
    )
    max_per_asset_setting = (strategy.manifest.parameters.get("max_trades_per_asset") or {}).get("default")
    max_per_asset = int(max_per_asset_setting) if max_per_asset_setting is not None else None
    strategy_filters = {}
    for signal in signals:
        for key, value in (signal.metadata or {}).items():
            if isinstance(value, bool):
                counts = strategy_filters.setdefault(key, {"passed": 0, "failed": 0})
                counts["passed" if value else "failed"] += 1

    return BacktestResult(
        strategy.manifest.name, strategy.manifest.version, symbol, starting_balance,
        tuple(signals), tuple(trades), metrics, parameters or strategy.validate_config({}),
        {
            "signals_evaluated": len(signals),
            "directional_signals": sum(signal.is_directional for signal in signals),
            "executed_trades": len(trades),
            "strategy_filters": strategy_filters,
            "max_trades_per_asset_per_day": max_per_asset,
            **execution_diagnostics,
        },
    )
