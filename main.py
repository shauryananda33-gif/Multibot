"""MULTIBOT2 runtime: registry-driven strategies, one shared trade lifecycle."""
from __future__ import annotations

import errno
import gzip
import hashlib
import hmac
import json
import logging
import os
import signal as os_signal
import threading
import time
import uuid
import warnings
from socketserver import ThreadingMixIn
from urllib import parse, request
from wsgiref.simple_server import WSGIServer, make_server

import pandas as pd

import bot_settings
import channels
import multibot_auth
from backtest import backtest_strategy
from config import *
from dashboard import build_dashboard_snapshot
from news import NewsService
from news_gate import NewsGate
from reminders import ReminderService
from strategies import discover_strategies
from strategy_scheduler import StrategyScheduler
from strategy_service import RuntimeLeadershipError, StrategyService
from supabase_db import DatabaseManager
from sweep_engine import last_quarantine
from telegram import (
    TelegramConfig,
    TelegramMessage,
    msg_backtest,
    msg_balance,
    msg_error,
    msg_news_pause,
    msg_news_refresh,
    msg_risk,
    msg_scan_error,
    msg_scan_result,
    msg_scan_started,
    msg_start,
    msg_stats,
    msg_summary,
    msg_test,
    msg_weekly,
    msg_whats_new,
    send_message,
)
from trade_monitor import TradeMonitor
from trading import AccountState
from yahoo_provider import YahooProvider

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger=logging.getLogger("multibot2")
warnings.filterwarnings("ignore", message="The .*generic.* unit for NumPy timedelta is deprecated.*", category=DeprecationWarning, module="yfinance\\..*")
DB=DatabaseManager(settings.db_path); _CONFIG_DB=DB if getattr(DB,"supabase_enabled",False) else None; bot_settings.configure_database(_CONFIG_DB); channels.configure_database(_CONFIG_DB); NEWS=NewsService(database=DB); ACCOUNTS={}; REMINDERS=None; STOP=threading.Event(); LOCK=threading.RLock(); ACCOUNT_LOCK=threading.RLock(); CYCLE_LOCK=threading.Lock(); NEWS_PAUSE_ENABLED=False
REGISTRY=None; SERVICE=None; TRADE_MONITOR=None; SCHEDULER=StrategyScheduler(); NEWS_GATE=NewsGate(NEWS, enabled=NEWS_PAUSE_ENABLED)
LAST_SCANS={}
LAST_PING_AT=None
SETTINGS_LOADED=False
# A Turso-backed lease elects exactly one active worker across overlapping
# deployment containers. Other instances may serve the dashboard in standby.
RUNTIME_LEASE_TTL_SECONDS=90
RUNTIME_LEASE_HEARTBEAT_SECONDS=30
RUNTIME_OWNER_ID=None
RUNTIME_LEADER=False
RUNTIME_LEASE_REQUIRED=False
RUNTIME_LEASE_LAST_VERIFIED=0.0
RUNTIME_LEASE_VERIFY_INTERVAL_SECONDS=15.0
RUNTIME_LEASE_VERIFY_LOCK=threading.Lock()
# A brief DNS/connect failure must not shut trading down. The deferral is a
# wall-clock window, not a call budget: one scan calls the guard once per asset,
# so a counter would be spent in milliseconds. The window opens at the first
# transient failure and trading continues until it closes.
RUNTIME_LEASE_TRANSIENT_GRACE_SECONDS=60.0
RUNTIME_LEASE_TRANSIENT_UNTIL=0.0
RUNTIME_LEASE_TRANSIENT_FAILURES=0
HTTP_SERVER=None

class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    """Serve dashboard requests concurrently so one slow API call cannot block the UI."""
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
REMINDER_THREAD=None
WORKER_THREADS={}
_MAIN_STARTED=False
_MAIN_START_LOCK=threading.Lock()

def now(): return pd.Timestamp.now(tz=IST_TIMEZONE)
def validate_runtime_configuration():
    validate_configuration()
    if settings.timezone!=IST_TIMEZONE or settings.market_data_provider!="yahoo" or settings.freshness_hours!=1: raise ValueError("Locked runtime configuration was changed")
def init_state():
    rows=DB.load_accounts(account_names(),ACCOUNT_SIZES,now().date().isoformat())
    fresh={n:AccountState(n,float(rows[n]["starting_balance"]),float(rows[n]["balance"]),float(rows[n]["planned_risk_used"]),int(rows[n]["trades_today"])) for n in account_names()}
    # Mutated in place, never rebound: StrategyService and TradeMonitor are
    # handed this exact dict at construction, so replacing it would leave them
    # holding accounts the dashboard no longer knows about.
    for gone in [name for name in ACCOUNTS if name not in fresh]: ACCOUNTS.pop(gone,None)
    ACCOUNTS.update(fresh)
def refresh_runtime_accounts():
    """Re-read account rows after the account list changed.

    Adding or removing an account changes what the scan loop and the monitor
    hold in memory, not just what config says. init_state() mutates the shared
    dict, so one call is enough.
    """
    if REGISTRY is None or SERVICE is None: return
    with LOCK: init_state()
def ensure_runtime():
    global REGISTRY,SERVICE,REMINDERS,TRADE_MONITOR,SETTINGS_LOADED
    # Install anything saved from the Tools screen before anything can trade,
    # then let validate_runtime_configuration() re-check its invariants.
    if not SETTINGS_LOADED:
        bot_settings.load(); SETTINGS_LOADED=True
    validate_runtime_configuration()
    health=DB.market_data_cache_health()
    logger.info("Market data cache health | enabled=%s remote=%s reason=%s",health["enabled"],health["remote"],health["reason"])
    if not ACCOUNTS: init_state()
    if REGISTRY is None: REGISTRY=discover_strategies()
    if SERVICE is None:
        candle_csv_dir=os.path.join(os.path.dirname(os.path.abspath(__file__)),"data","candles")
        candle_cache_dir=os.getenv("BOT_CANDLE_CACHE_DIR") or "/tmp/multibot_candles"
        SERVICE=StrategyService(
            registry=REGISTRY,
            provider=YahooProvider(database=DB,persist_cache=True,csv_dir=candle_csv_dir,local_cache_dir=candle_cache_dir),
            database=DB,accounts=ACCOUNTS,account_lock=ACCOUNT_LOCK,news_gate=NEWS_GATE,runtime_guard=_require_runtime_leader,
        )
    if TRADE_MONITOR is None: TRADE_MONITOR=TradeMonitor(database=DB,price_lookup=lambda symbol: SERVICE.current_price(symbol,priority=0),accounts=ACCOUNTS,account_lock=ACCOUNT_LOCK)
    if REMINDERS is None and settings.telegram_bot_token and settings.telegram_chat_id: REMINDERS=ReminderService(DB)
    with LOCK:
        for st in REGISTRY.all():
            LAST_SCANS.setdefault(
                st.manifest.id,
                {"status":"NOT_RUN","at":None,"checked":0,"directional":0,"sent":0,"errors":0},
            )
def _require_runtime_leader():
    global RUNTIME_LEADER,RUNTIME_LEASE_LAST_VERIFIED,RUNTIME_LEASE_TRANSIENT_FAILURES,RUNTIME_LEASE_TRANSIENT_UNTIL
    if not RUNTIME_LEASE_REQUIRED:
        return
    if not RUNTIME_LEADER or STOP.is_set() or not RUNTIME_OWNER_ID:
        raise RuntimeLeadershipError("This process is not the active MULTIBOT2 runtime leader")
    # While the transient grace window is open, skip the remote read entirely:
    # a scan touches this guard once per asset, so retrying per call would hammer
    # a failing endpoint and exhaust any call-count budget immediately.
    if RUNTIME_LEASE_TRANSIENT_UNTIL and time.monotonic()<RUNTIME_LEASE_TRANSIENT_UNTIL:
        return
    # Guard every asset and dispatch boundary, but amortize the remote read:
    # the lease heartbeat is 15s and a verification is cached for at most 5s.
    # A process resuming after a long pause always re-checks before trading.
    verified_at=time.monotonic()
    if verified_at-RUNTIME_LEASE_LAST_VERIFIED<RUNTIME_LEASE_VERIFY_INTERVAL_SECONDS:
        return
    with RUNTIME_LEASE_VERIFY_LOCK:
        verified_at=time.monotonic()
        if verified_at-RUNTIME_LEASE_LAST_VERIFIED<RUNTIME_LEASE_VERIFY_INTERVAL_SECONDS:
            return
        try:
            owned=DB.runtime_lease_is_owned(RUNTIME_OWNER_ID)
        except Exception as exc:
            # A transient DNS/connect failure is not lost leadership: open a
            # time-bounded grace window, keep trading, and only fail closed once
            # that window has actually elapsed.
            if DB.is_transient_database_error(exc):
                RUNTIME_LEASE_TRANSIENT_FAILURES+=1
                if not RUNTIME_LEASE_TRANSIENT_UNTIL:
                    RUNTIME_LEASE_TRANSIENT_UNTIL=time.monotonic()+RUNTIME_LEASE_TRANSIENT_GRACE_SECONDS
                    logger.warning(
                        "Runtime lease verification deferred | transient database error | grace_seconds=%s | error=%s",
                        RUNTIME_LEASE_TRANSIENT_GRACE_SECONDS,exc,
                    )
                    return
                if time.monotonic()<RUNTIME_LEASE_TRANSIENT_UNTIL:
                    return
            RUNTIME_LEADER=False
            STOP.set()
            if REMINDERS is not None: REMINDERS.stop()
            raise RuntimeLeadershipError("Runtime lease could not be verified; trading stopped") from None
        if not owned:
            RUNTIME_LEADER=False
            STOP.set()
            if REMINDERS is not None: REMINDERS.stop()
            raise RuntimeLeadershipError("Runtime lease ownership was lost; trading stopped")
        RUNTIME_LEASE_TRANSIENT_FAILURES=0
        RUNTIME_LEASE_TRANSIENT_UNTIL=0.0
        RUNTIME_LEASE_LAST_VERIFIED=verified_at

def run_strategy_cycle(strategy_id,*,now_at=None,send=True,period="30d"):
    _require_runtime_leader()
    ensure_runtime()
    current=now_at or now()
    started=time.monotonic()
    run_id=f"{strategy_id}_{int(current.timestamp()*1000)}"
    DB.record_scan_run(run_id,strategy_id,current.isoformat(),"RUNNING",{"checked":0,"directional":0,"sent":0,"errors":0})
    try:
        results=SERVICE.scan_and_dispatch(strategy_id,now=current,period=period,send=send)
    except Exception as exc:
        payload={"checked":0,"directional":0,"sent":0,"errors":1,"error":str(exc)}
        try:
            DB.record_scan_run(run_id,strategy_id,current.isoformat(),"FAILED",payload,now().isoformat())
        except Exception:
            logger.exception("Failed to persist FAILED scan history | strategy=%s run_id=%s",strategy_id,run_id)
        with LOCK: LAST_SCANS[strategy_id].update(status="ERROR",at=current.isoformat(),**payload)
        raise
    payload={"checked":len(results),"directional":sum(r.signal.is_directional for r in results),"sent":sum(r.sent for r in results),"errors":sum(r.reason.startswith("MARKET_DATA_ERROR") or r.reason in {"TELEGRAM_FAILED","SENT_PERSISTENCE_FAILED","SENT_ACCOUNT_LIMIT_RACE"} for r in results)}
    payload["buy"]=sum(r.signal.direction=="BUY" for r in results); payload["sell"]=sum(r.signal.direction=="SELL" for r in results); payload["no_signal"]=sum(not r.signal.is_directional for r in results)
    status="PARTIAL" if payload["errors"] else "OK"
    reasons={reason:sum(r.reason==reason for r in results) for reason in sorted({r.reason for r in results})}
    directional=[r for r in results if r.signal.is_directional]
    if directional:
        logger.info("Directional dispatch | strategy=%s | outcomes=%s",strategy_id,"; ".join("{}:{}:{}:sent={}".format(r.symbol,r.signal.direction,r.reason,r.sent) for r in directional))
    logger.info("Scan complete | strategy=%s | checked=%s | buy=%s | sell=%s | no_signal=%s | sent=%s | errors=%s | reasons=%s | elapsed_ms=%s",strategy_id,payload["checked"],payload["buy"],payload["sell"],payload["no_signal"],payload["sent"],payload["errors"],reasons,round((time.monotonic()-started)*1000))
    try:
        DB.record_scan_run(run_id,strategy_id,current.isoformat(),status,payload,now().isoformat())
    except Exception:
        # The scan and its side effects have already completed. Do not replay
        # trading or Telegram delivery because only history finalization failed.
        logger.exception("Scan completed but final history persistence failed | strategy=%s run_id=%s",strategy_id,run_id)
    with LOCK:
        info=LAST_SCANS[strategy_id]
        info.update(
            status=status,
            at=current.isoformat(),
            checked=len(results),
            directional=sum(r.signal.is_directional for r in results),
            sent=sum(r.sent for r in results),
            errors=sum(r.reason.startswith("MARKET_DATA_ERROR") or r.reason in {"TELEGRAM_FAILED","SENT_PERSISTENCE_FAILED","SENT_ACCOUNT_LIMIT_RACE"} for r in results),
            reasons={reason:sum(r.reason==reason for r in results) for reason in sorted({r.reason for r in results})},
            elapsed_ms=round((time.monotonic()-started)*1000),
        )
    _notify_scan(run_id,strategy_id,payload,results)
    invalidate_dashboard_cache()
    return results
def run_all_cycles(*,now_at=None,send=True,period="30d",force=False):
    _require_runtime_leader()
    ensure_runtime()
    # Scheduled scans and Telegram /scan requests share one cycle lock. A
    # manual request waits for the current cycle instead of racing account,
    # signal and provider state in another thread.
    with CYCLE_LOCK:
        out=[]
        current=now_at or now()
        for st in REGISTRY.all():
            if force or SCHEDULER.is_due(st,current):
                out.extend(run_strategy_cycle(st.manifest.id,now_at=current,send=send,period=period))
        return out
def scanner_loop():
    while not STOP.is_set():
        try:
            run_all_cycles(send=True)
            if SERVICE is not None: SERVICE.notifier.retry_failed()
        except RuntimeLeadershipError:
            logger.info("Scanner worker exiting after leadership loss | pid=%s",os.getpid())
            break
        except Exception: logger.exception("Strategy scan cycle failed")
        # Sleep until the next configured candle event instead of polling the
        # full strategy universe every minute. The scheduler retains overdue
        # events, so a slow scan cannot silently skip a completed-candle run.
        interval=60.0
        if REGISTRY is not None:
            try:
                current=now()
                delays=[SCHEDULER.seconds_until_next_due(st,current) for st in REGISTRY.all()]
                interval=max(1.0,min(delays)) if delays else interval
            except Exception: logger.exception("Could not resolve next strategy scan time")
        STOP.wait(interval)
def monitor_once():
    _require_runtime_leader()
    ensure_runtime(); return TRADE_MONITOR.monitor_once(now=now())
def monitor_loop():
    while not STOP.is_set():
        wait_seconds=settings.monitor_interval_seconds
        try:
            result=monitor_once()
            if isinstance(result,dict):
                if result.get("closed"):
                    invalidate_dashboard_cache()
                if int(result.get("active_trades") or 0)==0:
                    wait_seconds=max(settings.monitor_interval_seconds,120)
        except RuntimeLeadershipError:
            logger.info("Trade monitor worker exiting after leadership loss | pid=%s",os.getpid())
            break
        except Exception: logger.exception("Monitor cycle failed")
        STOP.wait(wait_seconds)
from datetime import date as _date

from pydantic import BaseModel, Field, model_validator


class BacktestQuery(BaseModel):
    strategy: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    period: str = "1y"
    start: _date | None = Field(default=None, ge=_date(2015, 1, 1), le=_date(2030, 12, 31))
    end: _date | None = Field(default=None, ge=_date(2015, 1, 1), le=_date(2030, 12, 31))

    @model_validator(mode="after")
    def _check_order(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("Start date must be on or before End date.")
        return self


def _resolve_calendar_preset(period, sub_period, ref_dt):
    d = ref_dt.date()
    p = (period or "").lower()
    if p in ("1w", "7d", "week"):
        # Previous completed Mon-Sun week
        monday_this = d - pd.Timedelta(days=d.weekday())
        end_d = monday_this - pd.Timedelta(days=1)
        start_d = end_d - pd.Timedelta(days=6)
        return start_d.isoformat(), end_d.isoformat(), f"Week {start_d.strftime('%d %b')} – {end_d.strftime('%d %b %Y')}"
    if p in ("1mo", "30d", "month"):
        first_this = d.replace(day=1)
        end_d = first_this - pd.Timedelta(days=1)
        start_d = end_d.replace(day=1)
        return start_d.isoformat(), end_d.isoformat(), f"{start_d.strftime('%b %Y')} ({start_d.strftime('%d %b')} – {end_d.strftime('%d %b')})"
    if p == "3mo":
        first_this = d.replace(day=1)
        end_d = first_this - pd.Timedelta(days=1)
        m = end_d.month - 2
        y = end_d.year
        if m <= 0:
            m += 12; y -= 1
        start_d = end_d.replace(year=y, month=m, day=1)
        return start_d.isoformat(), end_d.isoformat(), f"3M: {start_d.strftime('%b %Y')} – {end_d.strftime('%b %Y')}"
    if p == "6mo":
        sp = (sub_period or "last6").lower()
        if sp == "h1":
            y = d.year if d.month > 6 else d.year - 1
            return f"{y}-01-01", f"{y}-06-30", f"H1 {y} (Jan – Jun)"
        if sp == "h2":
            y = d.year - 1
            return f"{y}-07-01", f"{y}-12-31", f"H2 {y} (Jul – Dec)"
        first_this = d.replace(day=1)
        end_d = first_this - pd.Timedelta(days=1)
        m = end_d.month - 5
        y = end_d.year
        if m <= 0:
            m += 12; y -= 1
        start_d = end_d.replace(year=y, month=m, day=1)
        return start_d.isoformat(), end_d.isoformat(), f"Last 6M: {start_d.strftime('%b %Y')} – {end_d.strftime('%b %Y')}"
    if p == "1y":
        y = d.year - 1
        return f"{y}-01-01", f"{y}-12-31", f"Year {y} (Jan – Dec)"
    return None, None, ""

def _build_period_breakdown(period, signals, trades):
    p = (period or "").lower()
    buckets = {}
    def _key_label(ts):
        dt = pd.Timestamp(ts).tz_convert(IST_TIMEZONE) if pd.Timestamp(ts).tzinfo else pd.Timestamp(ts)
        if p in ("1mo", "30d", "month"):
            wk = (dt.day - 1) // 7 + 1
            return f"{dt.strftime('%Y-%m')}-W{wk}", f"Week {wk} ({dt.strftime('%b')})"
        return dt.strftime("%Y-%m"), dt.strftime("%b %Y")
    for s in signals:
        if not s.is_directional:
            continue
        k, lbl = _key_label(s.timestamp)
        b = buckets.setdefault(k, {"key": k, "label": lbl, "signals": 0, "trades": 0, "wins": 0, "pnl": 0.0})
        b["signals"] += 1
    for t in trades:
        k, lbl = _key_label(t.timestamp)
        b = buckets.setdefault(k, {"key": k, "label": lbl, "signals": 0, "trades": 0, "wins": 0, "pnl": 0.0})
        b["trades"] += 1
        if float(t.pnl) > 0:
            b["wins"] += 1
        b["pnl"] = round(b["pnl"] + float(t.pnl), 2)
    return [buckets[k] for k in sorted(buckets.keys())]

def _backtest_payload(strategy,symbol,period,start_date=None,end_date=None,sub_period=None):
    resolved_label = ""
    if not start_date and not end_date:
        ps, pe, pl = _resolve_calendar_preset(period, sub_period, now())
        if ps and pe:
            start_date, end_date, resolved_label = ps, pe, pl
    bq = BacktestQuery(strategy=strategy, symbol=symbol, period=period, start=start_date or None, end=end_date or None)
    start_date = bq.start.isoformat() if bq.start else None
    end_date = bq.end.isoformat() if bq.end else None
    # Historical backtests are read-only: they may run on a standby web process.
    # Runtime-leader checks remain mandatory on every live scan/trading path.
    ensure_runtime(); key=strategy.strip().lower(); st=REGISTRY.get(key); symbol=symbol.strip().upper()
    if symbol not in st.manifest.assets and key not in EXTRA_ASSET_STRATEGIES.get(symbol, ()): raise ValueError(f"{key} does not support {symbol}")
    interval,data_period=st.data_request(symbol,period=period)
    warmup_periods={
        "1h":{"30d":"60d","1mo":"60d","3mo":"6mo","6mo":"1y","1y":"2y"},
        "5m":{"5d":"30d","1mo":"60d","30d":"60d"},
    }
    fetch_period=warmup_periods.get(interval,{}).get(data_period,period)
    provenance={}
    frame=SERVICE.engine.fetch(st,symbol,period=fetch_period,provenance=provenance)
    if frame is None or frame.empty:
        raise ValueError(
            f"No historical candles returned for {symbol} at {interval}. "
            "Yahoo may be rate-limited or the requested history may be unavailable; retry later."
        )
    if not isinstance(frame.index,pd.DatetimeIndex) or frame.index.tz is None:
        raise ValueError("Backtest data must contain timezone-aware candle timestamps")
    frame=frame.sort_index()
    if frame.index.has_duplicates:
        raise ValueError("Backtest data contains duplicate candle timestamps")
    # Verify that the provider/cache actually supplied the requested warm-up
    # window. A short stale frame must never masquerade as a full-year run.
    fetch_start = YahooProvider._period_start(data_period)
    if fetch_start is not None and len(frame):
        actual_start = frame.index[0].tz_convert("UTC")
        if actual_start > fetch_start + pd.Timedelta(days=5):
            raise ValueError(
                f"Incomplete historical data for {symbol}: requested {data_period}, "
                f"but candles begin at {frame.index[0].isoformat()}"
            )
    if start_date and end_date and start_date > end_date:
        raise ValueError("Start date must be on or before End date.")
    if start_date:
        frame = frame[frame.index >= pd.Timestamp(start_date, tz=frame.index.tz)]
    if end_date:
        frame = frame[frame.index <= pd.Timestamp(end_date + " 23:59:59", tz=frame.index.tz)]
    if frame.empty:
        raise ValueError(f"No candles available for {symbol} in selected date range.")
    requested_start = pd.Timestamp(start_date, tz=frame.index.tz) if start_date else YahooProvider._period_start(period)
    # Backtests route on the same table as live dispatch, so a backtest of an
    # asset is charged to the account that would actually trade it.
    def historical_account(execution_timestamp):
        # Route each historical fill using its own timestamp. Resolving once at
        # request time made identical backtests change risk/capital by the
        # wall-clock NY-session state.
        return resolve_account(
            key, LIVE_ASSET_MAP[symbol], pd.Timestamp(execution_timestamp).to_pydatetime(),
            st.manifest.account,
        )
    fx_rate_series = None
    asset_currency = getattr(LIVE_ASSET_MAP[symbol], "currency", "INR")
    fx_conversion_source = "INR_BASE" if asset_currency == "INR" else "FIXED_USD_TO_INR"
    if asset_currency == "JPY":
        if symbol == "USDJPY=X":
            usd_jpy_close = frame["close"].astype(float)
        else:
            fx_frame = SERVICE.engine.provider.fetch(
                "USDJPY=X", period=data_period, interval=interval,
                validate_hourly=False,
            )
            if fx_frame is None or fx_frame.empty or not isinstance(fx_frame.index, pd.DatetimeIndex) or fx_frame.index.tz is None:
                raise ValueError("Historical USD/JPY conversion data is unavailable")
            fx_frame = fx_frame.sort_index()
            fx_start = fx_frame.index[0].tz_convert("UTC")
            if fetch_start is not None and fx_start > fetch_start + pd.Timedelta(days=5):
                raise ValueError("Historical USD/JPY conversion data does not cover the requested period")
            usd_jpy_close = fx_frame["close"].astype(float)
        fx_rate_series = (USD_TO_INR / usd_jpy_close).reindex(frame.index).ffill().bfill()
        fx_conversion_source = "HISTORICAL_USDJPY_TO_INR"
    result=backtest_strategy(
        st, symbol, frame, account=st.manifest.account,
        account_resolver=historical_account, start_at=requested_start,
        fx_rate_series=fx_rate_series,
    )
    m=result.metrics
    daily={}
    for sig in result.signals:
        d=sig.timestamp.tz_convert(IST_TIMEZONE).date().isoformat() if sig.timestamp.tzinfo else sig.timestamp.date().isoformat()
        daily.setdefault(d,{"buy":0,"sell":0,"total":0})
        if sig.direction=="BUY": daily[d]["buy"]+=1; daily[d]["total"]+=1
        elif sig.direction=="SELL": daily[d]["sell"]+=1; daily[d]["total"]+=1
    signals=[{
        "timestamp":x.timestamp.isoformat(),"direction":x.direction,"reason":x.reason,
        "entry":x.entry,"stop_loss":x.stop_loss,"take_profit":x.take_profit,
        "symbol":x.symbol,"strategy":x.strategy,"strategy_version":x.version,
        "timeframe":x.timeframe,"source":"BACKTEST"
    } for x in result.signals if x.is_directional][-200:]
    directional = [sig for sig in result.signals if sig.is_directional]
    buy_signals = sum(sig.direction == "BUY" for sig in directional)
    sell_signals = sum(sig.direction == "SELL" for sig in directional)
    signal_reason_counts = {}
    for signal in result.signals:
        reason = signal.reason or "UNSPECIFIED"
        signal_reason_counts[reason] = signal_reason_counts.get(reason, 0) + 1
    trades_taken = int(m.number_of_trades)
    planned_risk = float(sum(trade.risk_inr for trade in result.trades))
    equity = float(result.starting_account)
    curve_start = (
        requested_start.tz_convert(frame.index.tz)
        if requested_start is not None else frame.index[0]
    )
    equity_curve = [{"timestamp": curve_start.isoformat(), "equity": equity}]
    for trade in result.trades:
        equity += float(trade.pnl)
        equity_curve.append({
            "timestamp": (trade.exit_timestamp or trade.timestamp).isoformat(),
            "equity": round(equity, 2),
        })
    c_frame=frame if len(frame)<=12000 else frame.resample("1h").agg({"open":"first","high":"max","low":"min","close":"last"}).dropna()
    candles=[{"time":int(ts.timestamp()),"open":round(float(r["open"]),4),"high":round(float(r["high"]),4),"low":round(float(r["low"]),4),"close":round(float(r["close"]),4)} for ts,r in c_frame.iterrows()]
    period_breakdown = _build_period_breakdown(period, result.signals, result.trades)
    return {"ok":True,"resolved_range_label":resolved_label,"period_breakdown":period_breakdown,"candles":candles,"strategy":result.strategy,"strategy_id":st.manifest.id,"strategy_version":result.strategy_version,"symbol":symbol,"asset":LIVE_ASSET_MAP[symbol].label,"period":data_period,"requested_period":period,"data_interval":interval,"data_start":frame.index[0].isoformat(),"data_end":frame.index[-1].isoformat(),"backtest_start":(requested_start.tz_convert(frame.index.tz).isoformat() if requested_start is not None else frame.index[0].isoformat()),"warmup_candles":int(frame.index.searchsorted(requested_start.tz_convert(frame.index.tz),side="left")) if requested_start is not None else 0,"execution_assumptions":{"entry":"next_candle_open","gap_fills":"next_available_open","same_candle_stop_target":"stop_loss_first","fees_included":False,"slippage_included":False,"open_positions_at_end":"marked_to_last_close","fx_conversion":fx_conversion_source},"data_source":provenance.get("source"),"data_age_seconds":provenance.get("age_seconds"),"parameters":result.parameters,"candle_count":len(frame),"buy_signals":buy_signals,"sell_signals":sell_signals,"trades_taken":trades_taken,"planned_risk":planned_risk,"signals_evaluated":len(result.signals),"signal_reason_counts":signal_reason_counts,"strategy_filter_diagnostics":getattr(result,"diagnostics",{}).get("strategy_filters",{}),"execution_diagnostics":getattr(result,"diagnostics",{}),"equity_curve":equity_curve,"metrics":{"return_pct":m.return_pct,"max_drawdown_pct":m.max_drawdown_pct,"sharpe":m.sharpe,"sortino":m.sortino,"win_rate_pct":m.win_rate_pct,"profit_factor":(999.99 if m.profit_factor == float('inf') else m.profit_factor),"number_of_trades":m.number_of_trades,"average_trade":m.average_trade,"max_losing_streak":m.max_losing_streak,"exposure_pct":m.exposure_pct,"risk_adjusted_performance":m.risk_adjusted_performance,"rating":m.rating,"rating_label":m.rating_label,"breakdown":m.breakdown},"daily":[{"date":d,**v} for d,v in sorted(daily.items())],"signals":signals,"trades":[{"timestamp":x.timestamp.isoformat(),"direction":x.direction,"entry":x.entry,"exit":x.exit,"pnl":x.pnl,"bars_held":x.bars_held,"account":x.account,"risk_inr":x.risk_inr,"exit_timestamp":(x.exit_timestamp or x.timestamp).isoformat(),"exit_reason":x.exit_reason} for x in result.trades][-2000:],"generated_at":now().isoformat()}
def _scan_error_alert_state(strategy_ids, entries=None):
    """Persisted incident rows for the dashboard's scan diagnostics (no secrets).

    `entries` is the preloaded {strategy_id: row} map from the single dashboard
    read; without it each strategy costs its own Turso round trip.
    """
    ids = tuple(strategy_ids)
    if entries is None:
        try:
            entries = DB.load_scan_error_alerts(ids)
        except Exception as exc:
            # Scan diagnostics are not worth failing the whole dashboard over.
            if not DB.is_transient_database_error(exc):
                raise
            entries = {}
    state = {}
    for strategy_id in ids:
        entry = entries.get(strategy_id)
        if not entry:
            continue
        state[strategy_id] = {
            "fingerprint": entry["fingerprint"],
            "first_sent_at": entry["first_sent_at"],
            "last_sent_at": entry["last_sent_at"],
            "suppressed": int(entry["suppressed"]),
            "updated_at": entry["updated_at"],
        }
    return state

def _scan_snapshot(error_alerts=None):
    """Return one dashboard contract with aggregate and per-strategy scan state."""
    with LOCK:
        strategies = {key: dict(value) for key, value in LAST_SCANS.items()}
    if not strategies:
        return {
            "status": "NOT_RUN", "at": None, "checked": 0,
            "directional": 0, "sent": 0, "errors": 0,
            "strategies": {}, "error_alerts": _scan_error_alert_state([], error_alerts or {}),
        }
    rows = list(strategies.values())
    completed = [row for row in rows if row.get("status") in {"OK","PARTIAL"}]
    latest_at = max((row.get("at") for row in completed if row.get("at")), default=None)
    if any(row.get("status") == "ERROR" for row in rows):
        status = "ERROR"
    elif completed:
        status = "COMPLETE"
    else:
        status = "NOT_RUN"
    return {
        "status": status,
        "at": latest_at,
        "checked": sum(int(row.get("checked", 0)) for row in completed),
        "directional": sum(int(row.get("directional", 0)) for row in completed),
        "sent": sum(int(row.get("sent", 0)) for row in completed),
        "errors": sum(int(row.get("errors", 0)) for row in rows),
        "strategies": strategies,
        "error_alerts": _scan_error_alert_state(list(strategies), error_alerts),
    }

_SNAPSHOT_NO_FALLBACK=object()

def _dashboard_snapshot_stage(name,operation,*,fallback=_SNAPSHOT_NO_FALLBACK,degraded=None,attempts=3):
    """Log each snapshot stage so a stalled API request has a precise last marker.

    A brief Turso/DNS outage must not turn the dashboard into a 500: transient
    database errors are retried on a fresh connection, and a section that still
    cannot be read returns a degraded value the browser can render instead of
    aborting the whole snapshot.
    """
    started=time.monotonic()
    logger.info("Dashboard snapshot stage started | stage=%s",name)
    for attempt in range(max(1,int(attempts))):
        try:
            result=operation()
        except Exception as exc:
            if DB.is_transient_database_error(exc) and attempt+1<attempts:
                logger.warning(
                    "Dashboard snapshot stage retry | stage=%s | attempt=%s/%s | error=%s",
                    name,attempt+1,attempts,exc,
                )
                time.sleep(0.2*(2**attempt))
                continue
            # Degrade only for a transport blip. A permanent error (missing
            # table, bad SQL) must still surface instead of silently rendering
            # an empty dashboard.
            if fallback is _SNAPSHOT_NO_FALLBACK or not DB.is_transient_database_error(exc):
                logger.exception("Dashboard snapshot stage failed | stage=%s | elapsed_ms=%s",name,round((time.monotonic()-started)*1000))
                raise
            logger.warning(
                "Dashboard snapshot stage degraded | stage=%s | elapsed_ms=%s | error=%s",
                name,round((time.monotonic()-started)*1000),exc,
            )
            if degraded is not None and name not in degraded:
                degraded.append(name)
            return fallback
        logger.info("Dashboard snapshot stage complete | stage=%s | elapsed_ms=%s",name,round((time.monotonic()-started)*1000))
        return result

# The dashboard's default snapshot shows the most recent 150 signals in one
# query to keep Supabase Postgres and Render egress bounded.
SIGNAL_HISTORY_LIMIT=150
# Keep snapshots cached for 3 minutes when idle; scans and trade closes call
# invalidate_dashboard_cache() so live updates surface on the next poll.
SNAPSHOT_CACHE_TTL_SECONDS=180.0
_SNAPSHOT_CACHE={"payload":None,"at":0.0}
_SNAPSHOT_CACHE_LOCK=threading.Lock()

def invalidate_dashboard_cache():
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE["payload"]=None
        _SNAPSHOT_CACHE["at"]=0.0

def _account_fallback():
    """Last-resort account state when the durable read is unavailable."""
    return {name:{"starting_balance":acct.starting_balance,"balance":acct.balance,
                  "planned_risk_used":acct.planned_risk_used,"trades_today":acct.trades_today}
            for name,acct in ACCOUNTS.items()}

def snapshot():
    """Return the dashboard payload, reusing a recent one when it is still fresh."""
    started=time.monotonic()
    with _SNAPSHOT_CACHE_LOCK:
        cached=_SNAPSHOT_CACHE["payload"]
        cached_at=_SNAPSHOT_CACHE["at"]
    if cached is not None and started-cached_at<SNAPSHOT_CACHE_TTL_SECONDS:
        logger.info("Dashboard snapshot cache hit | age_ms=%s",round((started-cached_at)*1000))
        return cached
    payload=_build_dashboard_payload(started)
    # Never cache a degraded payload: the next request should retry the read
    # instead of serving empty sections for the whole TTL.
    if not payload.get("degraded"):
        with _SNAPSHOT_CACHE_LOCK:
            _SNAPSHOT_CACHE["payload"]=payload
            _SNAPSHOT_CACHE["at"]=time.monotonic()
    return payload

def _database_backend_label():
    """Return the real production adapter, not the legacy Turso compatibility flag."""
    return "SUPABASE_POSTGRES" if getattr(DB, "supabase_enabled", False) else "LOCAL_SQLITE"

def _build_dashboard_payload(started):
    degraded=[]
    _dashboard_snapshot_stage("runtime_init",ensure_runtime)
    names=account_names()
    today=now().date().isoformat()
    with LOCK: strategy_ids=tuple(LAST_SCANS)
    # One connection and one handshake for every section. Each Turso connection
    # costs most of a second, so the per-section reads used to dominate the
    # request even though every section is small.
    bundle=_dashboard_snapshot_stage(
        "dashboard_reads",
        lambda:DB.dashboard_reads(
            names=names,starting_balance=ACCOUNT_SIZES,today=today,
            signal_limit=SIGNAL_HISTORY_LIMIT,scan_limit=30,strategy_ids=strategy_ids,
        ),
        fallback=None,
        degraded=degraded,
        attempts=1,
    )
    if bundle is None:
        # Degrade straight away. Re-running the sections individually would pay
        # another handshake per section while Turso is already unreachable.
        fresh=_account_fallback()
        signals=[]
        trades=[]
        failed_deliveries=[]
        scan_alerts={}
        scan_history=[]
    else:
        fresh=bundle["accounts"]
        signals=bundle["signals"]
        trades=bundle["trades"]
        failed_deliveries=bundle["failed_deliveries"]
        scan_alerts=bundle["scan_error_alerts"]
        scan_history=bundle["scan_runs"]
    accounts=[AccountState(n,float(fresh[n]["starting_balance"]),float(fresh[n]["balance"]),float(fresh[n]["planned_risk_used"]),int(fresh[n]["trades_today"])) for n in names if n in fresh]
    scan=_dashboard_snapshot_stage("scan_state",lambda:_scan_snapshot(scan_alerts))
    payload=build_dashboard_snapshot(
        version=APP_VERSION,
        whats_new=WHAT_IS_NEW,
        accounts=accounts,
        signals=signals,
        trades=trades,
        scan={**scan,"history":scan_history},
        health={
            "database":_database_backend_label(),
            "provider":"YAHOO",
            "telegram":"CONFIGURED" if settings.telegram_bot_token else "DISABLED",
            "telegram_failed_deliveries":len(failed_deliveries),
            "open_trades":sum(1 for trade in trades if str(trade.get("status","")).upper()=="OPEN"),
            "signal_lifecycle":"ENABLED",
            "degraded_sections":list(degraded),
        },
        strategies=REGISTRY.all(),
    )
    payload["degraded"]=bool(degraded)
    logger.info(
        "Dashboard snapshot complete | elapsed_ms=%s | signals=%s | trades=%s | degraded=%s",
        round((time.monotonic()-started)*1000),len(signals),len(trades),degraded or "none",
    )
    return payload
# Scan-level error alerts are edge-triggered and durable: an asset outage that
# fails every sweep must not post one bubble per sweep, and a Render redeploy or
# process restart must not forget an open incident. The incident record lives in
# db.scan_error_alerts (Supabase Postgres primary, local SQLite for development), keyed per strategy:
# the first scan with errors alerts; repeats with the same failing-asset set and
# error classes stay silent (every sweep still logs full technical detail and
# records a scan_runs row); a changed failure set alerts immediately; an
# identical failure set re-alerts at most once per SCAN_ERROR_REPEAT_SECONDS.
# A clean scan clears the incident.
SCAN_ERROR_REPEAT_SECONDS = 3600

def scan_error_alert_decision(entry, fingerprint, *, now, repeat_seconds=SCAN_ERROR_REPEAT_SECONDS):
    """Decide what to do for one scan's error fingerprint.

    Pure function over the *persisted* incident row so the same decision can be
    reproduced after a restart, a redeploy or from another worker:
      send     -> no open incident, or a different affected asset/error class
      suppress -> identical open incident inside the repeat window
      reminder -> identical open incident after the window (bounded: one send
                  per window, because the reminder refreshes last_sent_at)
    """
    if entry is None or entry.get("fingerprint") != fingerprint:
        return "send"
    try:
        last = pd.Timestamp(entry.get("last_sent_at"))
    except Exception:
        return "send"
    if last.tzinfo is None:
        last = last.tz_localize("UTC")
    if (now - last).total_seconds() >= repeat_seconds:
        return "reminder"
    return "suppress"

def _short_market_reason(text):
    """One human phrase for a market-data failure; raw exceptions stay in logs."""
    lowered = str(text).lower()
    if "invalid values" in lowered or "must be positive" in lowered or "invalid high" in lowered or "invalid low" in lowered:
        return "invalid OHLC"
    if "no data" in lowered:
        return "no market data"
    if "backoff" in lowered or "rate limit" in lowered or "rate-limit" in lowered:
        return "rate-limit backoff"
    if "duplicate" in lowered:
        return "duplicate candles"
    if "missing required ohlc" in lowered or "missing ohlc" in lowered:
        return "missing OHLC columns"
    if "timezone" in lowered:
        return "bad timestamps"
    if "telegram" in lowered:
        return "telegram delivery failed"
    return "market data error"

def _scan_error_entries(results):
    """Asset-first alert entries built from signal metadata (never raw traces)."""
    entries = []
    for result in results:
        reason = getattr(result, "reason", "") or ""
        signal = getattr(result, "signal", None)
        metadata = getattr(signal, "metadata", None)
        diagnostics = (metadata or {}).get("diagnostics") if isinstance(metadata, dict) else None
        diagnostics = diagnostics or {}
        symbol = str(getattr(result, "symbol", "") or "")
        asset = LIVE_ASSET_MAP.get(symbol.strip().upper())
        label = asset.label if asset is not None else symbol
        detail = diagnostics.get("error") or reason.split(":", 1)[-1].strip() or reason
        is_market = reason.startswith("MARKET_DATA_ERROR")
        if is_market:
            heading = "MARKET DATA ERROR"
            short_reason = _short_market_reason(detail)
        elif reason == "SENT_PERSISTENCE_FAILED":
            heading = "PERSISTENCE ERROR"
            short_reason = "trade persistence failed after send"
        elif reason == "SENT_ACCOUNT_LIMIT_RACE":
            heading = "ACCOUNT LIMIT RACE"
            short_reason = "account limit reached after send"
        else:
            heading = "DELIVERY ERROR"
            short_reason = "telegram delivery failed"
        candle = None
        failing = diagnostics.get("failing_candle")
        if failing:
            try:
                timestamp = pd.Timestamp(failing)
                if timestamp.tzinfo is None:
                    timestamp = timestamp.tz_localize(IST_TIMEZONE)
                candle = timestamp.tz_convert(IST_TIMEZONE).strftime("%d %b %Y %H:%M IST")
            except Exception:
                candle = str(failing)
        entries.append({
            "heading": heading,
            "asset": label,
            "symbol": symbol,
            "reason": short_reason,
            "candle": candle,
        })
    return entries

def _notify_scan(run_id,strategy_id,payload,results,*,at=None):
    """Tell subscribed channels how one strategy's scan ended.

    Scan events are opt-in per channel (channels.py): the scanner runs every few
    minutes, so only a channel that explicitly asked for SCAN or ERROR gets this
    traffic -- the delivery fan-out never falls back to the default Telegram chat
    for SCAN, which is what posted a "Scan complete" bubble every sweep.
    `audit=False` because a scan run has no signal_events row, and
    signal_deliveries.signal_id is a foreign key into that table.

    Repeated ERROR notifications are deduplicated by the persisted incident in
    db.scan_error_alerts (see scan_error_alert_decision): strict validation and
    the per-sweep technical logs are unchanged; only the chat bubble is bounded,
    and the bubble names each affected asset with a short reason instead of
    echoing raw exceptions.
    """
    if SERVICE is None: return
    try:
        if payload.get("errors"):
            error_results=[r for r in results if getattr(r,"reason","").startswith("MARKET_DATA_ERROR") or getattr(r,"reason","") in {"TELEGRAM_FAILED","SENT_PERSISTENCE_FAILED","SENT_ACCOUNT_LIMIT_RACE"}]
            categories=sorted({r.reason.split(":")[0].strip() for r in error_results})
            symbols=sorted({r.symbol for r in error_results})
            fingerprint="|".join(categories+["@"]+symbols)
            current=at or now()
            entry=DB.load_scan_error_alert(strategy_id)
            decision=scan_error_alert_decision(entry,fingerprint,now=current)
            if decision=="suppress":
                DB.bump_scan_error_alert_suppression(strategy_id)
                refreshed=DB.load_scan_error_alert(strategy_id) or {}
                logger.info("Scan error alert suppressed | strategy=%s | errors=%s | identical failure set already reported | suppressed=%s",strategy_id,payload.get("errors"),refreshed.get("suppressed"))
                return
            message=TelegramMessage("MSG-SCAN-ERROR-V1",msg_scan_error(strategy_id,_scan_error_entries(error_results)))
            delivered=SERVICE.notifier.deliver(signal_id=f"scan:{run_id}",message=message,kind="ERROR",metadata={"strategy":strategy_id,**payload},audit=False)
            if delivered:
                first_sent_at=(entry.get("first_sent_at") if decision=="reminder" and entry else None) or current.isoformat()
                DB.save_scan_error_alert(strategy_id,fingerprint,first_sent_at=first_sent_at,last_sent_at=current.isoformat(),suppressed=0,updated_at=current.isoformat())
            else:
                # Nothing reached chat: keep the incident open so the next scan
                # retries instead of silently swallowing the first alert.
                logger.info("Scan error alert not delivered; incident not recorded | strategy=%s",strategy_id)
            return
        if DB.load_scan_error_alert(strategy_id):
            DB.clear_scan_error_alert(strategy_id)
            logger.info("Scan error alert cleared after clean scan | strategy=%s",strategy_id)
        message=TelegramMessage("MSG-SCAN-COMPLETE-V1",msg_scan_result(payload.get("sent",0),payload.get("checked",0)))
        SERVICE.notifier.deliver(signal_id=f"scan:{run_id}",message=message,kind="SCAN",metadata={"strategy":strategy_id,**payload},audit=False)
    except Exception:
        logger.exception("Scan notification failed")

def _summary_state_path():
    return os.getenv("SUMMARY_STATE_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)),"notification_summary_state.json")

def _load_summary_state():
    try:
        with open(_summary_state_path(),"r",encoding="utf-8") as handle:
            raw=json.load(handle)
        return raw if isinstance(raw,dict) else {}
    except (OSError,json.JSONDecodeError):
        return {}

def _save_summary_state(state):
    path=_summary_state_path()
    try:
        tmp=path+".tmp"
        with open(tmp,"w",encoding="utf-8") as handle: json.dump(state,handle,indent=2)
        os.replace(tmp,path)
    except OSError as exc:
        logger.warning("Summary state could not be persisted: %s",exc)

def due_summaries(current,state,*,daily_hour=None,weekly_day=None):
    """Which periodic summaries are due at `current`, given what already went out.

    Pure on purpose: the daily/weekly boundary is the kind of logic that silently
    sends twice (or never) if it is only reachable through a running thread.
    `weekly_day` uses Python's Monday=0 convention; the default is Sunday.
    """
    if daily_hour is None: daily_hour=int(os.getenv("SUMMARY_DAILY_HOUR","18"))
    if weekly_day is None: weekly_day=int(os.getenv("SUMMARY_WEEKLY_DAY","6"))
    local=pd.Timestamp(current).tz_convert(IST_TIMEZONE)
    if local.hour < daily_hour: return []
    day=local.date().isoformat()
    due=[]
    if state.get("daily") != day: due.append("daily")
    if local.weekday()==weekly_day and state.get("weekly") != day: due.append("weekly")
    return due

def _summary_subscribers():
    try:
        return [c for c in channels.load() if c["enabled"] and "SUMMARY" in c["events"]]
    except Exception:
        logger.exception("Notification channel read failed")
        return []

def run_summaries():
    """Send whatever daily/weekly summary is due, and remember what went out.

    Checked against the subscriptions rather than a flag captured at boot, so a
    channel added from the Tools screen this afternoon gets today's summary
    instead of waiting for a restart. With no subscriber this is one small file
    read a minute and nothing else.
    """
    if SERVICE is None or not _summary_subscribers(): return []
    current=now(); state=_load_summary_state(); sent=[]
    for which in due_summaries(current,state):
        try:
            if which=="daily":
                message=TelegramMessage("MSG-SUMMARY-V1",msg_summary(DB.load_trades("OPEN"),DB.load_trades("CLOSED")))
            else:
                message=TelegramMessage("MSG-WEEKLY-V1",msg_weekly(DB.load_trades("CLOSED")))
            delivered=SERVICE.notifier.deliver(signal_id=f"summary:{which}",message=message,kind="SUMMARY",metadata={"summary":which,"at":current.isoformat()},audit=False)
        except Exception:
            logger.exception("Summary notification failed | summary=%s",which); continue
        if delivered:
            state[which]=current.tz_convert(IST_TIMEZONE).date().isoformat(); sent.append(which)
    if sent: _save_summary_state(state)
    return sent

def summary_loop():
    while not STOP.is_set():
        try:
            _require_runtime_leader()
            run_summaries()
        except RuntimeLeadershipError:
            logger.info("Summary worker exiting after leadership loss | pid=%s",os.getpid())
            break
        except Exception: logger.exception("Summary cycle failed")
        STOP.wait(60)

def _send_compressed(env,start,status,headers,body):
    out_headers=list(headers)
    if env is not None and len(body)>=512 and "gzip" in str(env.get("HTTP_ACCEPT_ENCODING","")).lower():
        body=gzip.compress(body,compresslevel=6)
        out_headers.extend([("Content-Encoding","gzip"),("Vary","Accept-Encoding")])
    out_headers.append(("Content-Length",str(len(body))))
    start(status,out_headers)
    return [body]

def _json_response(start,payload,status="200 OK",*,env=None):
    body=json.dumps(payload,default=str,separators=(",",":")).encode()
    return _send_compressed(env,start,status,[("Content-Type","application/json; charset=utf-8"),("Cache-Control","no-store")],body)

def _dashboard_json_response(env,start,payload):
    """Send a conditional dashboard snapshot; unchanged polls transfer no JSON body."""
    body=json.dumps(payload,default=str,separators=(",",":")).encode()
    # Ignore generated_at in ETag so idle TTL rebuilds still return 304 Not Modified.
    etag_source=json.dumps({k:v for k,v in payload.items() if k!="generated_at"},default=str,separators=(",",":")).encode() if isinstance(payload,dict) else body
    etag='"'+hashlib.sha256(etag_source).hexdigest()+'"'
    supplied={value.strip() for value in str(env.get("HTTP_IF_NONE_MATCH","")).split(",") if value.strip()}
    headers=[("Cache-Control","no-store"),("ETag",etag)]
    if etag in supplied or "*" in supplied:
        start("304 Not Modified",headers)
        return []
    return _send_compressed(env,start,"200 OK",[("Content-Type","application/json; charset=utf-8")]+headers,body)
def _settings_response(env,start):
    """GET /api/settings - read-only accounts, assets and routing snapshot."""
    return _json_response(start,{"ok":True,"settings":bot_settings.settings_state(),"defaults":bot_settings.default_settings()})
def _notifications_response(env,start):
    """GET /api/notifications - read-only delivery channels with redacted targets/secrets."""
    return _json_response(start,{"ok":True,**channels.state()})
def _sweep_diagnostic_payload(*, period="30d"):
    """Run the real Sweep V2 data -> prepare -> signal path without dispatching or sending."""
    _require_runtime_leader()
    ensure_runtime()
    strategy = REGISTRY.get("sweep_v2")
    current = now()
    rows = []
    totals = {"assets": 0, "ok": 0, "errors": 0, "directional": 0, "reasons": {}}
    for asset in assets_for_strategy(strategy.manifest.id):
        totals["assets"] += 1
        row = {"symbol": asset.symbol, "label": asset.label, "market": asset.market,
               "timeframe": asset.sweep_timeframe}
        try:
            frame = SERVICE.engine.fetch(strategy, asset.symbol, period=period)
            row["raw_candles"] = len(frame) if frame is not None else 0
            prepared = strategy.prepare_candles(asset.symbol, frame, now=current)
            row["prepared_candles"] = len(prepared) if prepared is not None else 0
            signal = strategy.generate_signal(asset.symbol, prepared, now=current)
            row.update({"status": "OK", "direction": signal.direction, "reason": signal.reason,
                        "timestamp": signal.timestamp.isoformat(), "entry": signal.entry,
                        "stop_loss": signal.stop_loss, "take_profit": signal.take_profit,
                        "metadata": signal.metadata})
            totals["ok"] += 1
            totals["directional"] += int(signal.is_directional)
            totals["reasons"][signal.reason] = totals["reasons"].get(signal.reason, 0) + 1
        except Exception as exc:
            row.update({"status": "ERROR", "error_type": type(exc).__name__, "error": str(exc),
                        "diagnostics": getattr(exc, "diagnostics", None),
                        "quarantined": last_quarantine(asset.symbol),
                        "direction": None, "reason": "MARKET_DATA_ERROR"})
            totals["errors"] += 1
            totals["reasons"]["MARKET_DATA_ERROR"] = totals["reasons"].get("MARKET_DATA_ERROR", 0) + 1
        else:
            # Rows that scanned clean still surface any quarantined (dropped)
            # provider rows the sweep engine saw while building candles.
            quarantined = last_quarantine(asset.symbol)
            if quarantined:
                row["quarantined"] = quarantined
        rows.append(row)
    return {"ok": True, "strategy": {"id": strategy.manifest.id, "name": strategy.manifest.name,
            "version": strategy.manifest.version}, "generated_at": current.isoformat(),
            "period": period, "totals": totals, "assets": rows}
def _calendar_payload(query):
    _require_runtime_leader()
    target=query.get("date",[None])[0]; impacts={x.strip().title() for x in query.get("impact",["All"])[0].split(",") if x.strip()} or {"All"}; return NEWS.get(target_date=target,impacts={"All"} if "All" in impacts else impacts,force=query.get("refresh")==["1"])
def _hostname(value, *, authority=False):
    """Lowercased hostname from an Origin/Referer URL or a Host-style authority."""
    text=str(value or "").strip().lower()
    if not text: return ""
    try:
        return parse.urlsplit(("//"+text) if authority else text).hostname or ""
    except ValueError:
        return ""
def _same_origin_request(env):
    """Cross-origin reads and writes to configuration endpoints are rejected.

    Browsers attach Origin (sometimes Referer) to cross-site calls, so a
    hostile page can never read or forge a settings/notifications request from
    the operator's browser. A request with neither header (curl, server-to-
    server) passes this layer — state-changing clients still need the admin
    token when one is configured. Hostnames are compared without ports so a
    proxy does not break the dashboard."""
    forwarded=env.get("HTTP_X_FORWARDED_HOST") or ""
    if "," in forwarded: forwarded=forwarded.split(",")[0]
    host=_hostname(forwarded,authority=True) or _hostname(env.get("HTTP_HOST",""),authority=True)
    origin=env.get("HTTP_ORIGIN")
    if origin:
        return bool(host) and _hostname(origin)==host
    referer=env.get("HTTP_REFERER")
    if referer:
        referrer_host=_hostname(referer)
        if referrer_host: return bool(host) and referrer_host==host
    return True
def _extract_admin_token(env):
    auth = str(env.get("HTTP_AUTHORIZATION") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return str(env.get("HTTP_X_ADMIN_TOKEN") or "").strip()

def _machine_tokens() -> list[str]:
    """Server-to-server secrets. Docs and deployments named this differently over
    time (DASHBOARD_API_TOKEN), so both spellings are accepted. Never additive
    security: any configured value is a full-privilege machine caller."""
    seen: list[str] = []
    for name in ("ADMIN_API_TOKEN", "DASHBOARD_API_TOKEN"):
        value = os.getenv(name, "").strip()
        if value and value not in seen:
            seen.append(value)
    return seen

def _machine_token_matches(provided: str) -> bool:
    if not provided:
        return False
    return any(hmac.compare_digest(provided, expected) for expected in _machine_tokens())

def _session_principal(env):
    """Return the logged-in operator for this request, or None. Never raises."""
    try:
        return multibot_auth.session_from_env(env)
    except Exception:
        logger.exception("Session lookup failed | path=%s", env.get("PATH_INFO"))
        return None

def _admin_api_guard(env,start):
    """Fail-closed guard for state-mutating routes.

    A logged-in operator (session cookie) is the normal path. API tokens remain
    accepted so scripts and OpenAlgo can call the service headlessly. Neither a
    missing token nor a missing session is ever treated as authorised.
    """
    user = _session_principal(env)
    if user and user.get("is_admin"):
        return None
    if _machine_token_matches(_extract_admin_token(env)):
        return None
    logger.warning("Admin API request rejected | path=%s reason=UNAUTHORIZED", env.get("PATH_INFO"))
    return _json_response(start,{"ok":False,"error":"Authentication required: sign in or send a valid API token.","code":"UNAUTHORIZED"},"401 Unauthorized",env=env)


def _parse_customer_tokens() -> dict[str, str]:
    raw = os.getenv("MULTIBOT_API_TOKENS", "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
            return {str(k).strip(): str(v).strip() for k, v in data.items() if str(k).strip() and str(v).strip()}
        except Exception:
            return {}
    out: dict[str, str] = {}
    for item in raw.split(","):
        if ":" in item:
            acct, tok = item.split(":", 1)
            if acct.strip() and tok.strip():
                out[acct.strip()] = tok.strip()
    return out

def _authenticate_principal(env, start):
    """Fail-closed authentication returning ((account_id, is_admin), None) or (None, error_response)."""
    user = _session_principal(env)
    if user:
        return (str(user.get("account_id") or user.get("username") or "operator"), bool(user.get("is_admin"))), None
    provided = _extract_admin_token(env) or str(env.get("HTTP_X_API_TOKEN") or "").strip()
    if provided and _machine_token_matches(provided):
        return ("admin", True), None
    for acct_id, tok in _parse_customer_tokens().items():
        if provided and hmac.compare_digest(provided, tok):
            return (acct_id, False), None
    logger.warning("Authenticated API request rejected | path=%s reason=UNAUTHORIZED", env.get("PATH_INFO"))
    return None, _json_response(start, {"ok": False, "error": "Authentication required.", "code": "UNAUTHORIZED"}, "401 Unauthorized", env=env)

def _read_body(env) -> dict:
    try:
        length = int(env.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    raw = env["wsgi.input"].read(length) if length > 0 else b""
    if not raw:
        return {}
    text = raw.decode("utf-8", "replace")
    if "application/json" in str(env.get("CONTENT_TYPE") or "").lower() or text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {k: v[0] for k, v in parse.parse_qs(text).items()}

def _login_response(env, start):
    """POST /api/auth/login - verify credentials and set the session cookie."""
    if not _same_origin_request(env):
        return _json_response(start,{"ok":False,"error":"Cross-origin login is not allowed.","code":"CROSS_ORIGIN"},"403 Forbidden",env=env)
    body = _read_body(env)
    username = str(body.get("username") or "")
    password = str(body.get("password") or "")
    remember = str(body.get("remember") or "").lower() in ("1", "true", "on", "yes")
    ip = str(env.get("HTTP_X_FORWARDED_FOR") or env.get("REMOTE_ADDR") or "").split(",")[0].strip()
    try:
        user = multibot_auth.authenticate(username, password, ip=ip)
    except multibot_auth.AuthError as exc:
        logger.warning("Login rejected | user=%s reason=%s", username[:64], exc)
        return _json_response(start,{"ok":False,"error":str(exc),"code":"INVALID_CREDENTIALS"},"401 Unauthorized",env=env)
    token, max_age = multibot_auth.create_session(
        user, ip=ip, user_agent=str(env.get("HTTP_USER_AGENT") or ""), remember=remember)
    logger.info("Login accepted | user=%s ip=%s", user["username"], ip)
    response = {
        "ok": True,
        "user": {"username": user["username"], "account_id": user["account_id"],
                 "is_admin": bool(user["is_admin"]), "must_change_password": bool(user["must_change_password"])},
    }
    body_bytes = json.dumps(response, separators=(",", ":")).encode()
    return _send_compressed(env, start, "200 OK",
        [("Content-Type","application/json; charset=utf-8"),("Cache-Control","no-store"),
         multibot_auth.session_cookie(env, token, max_age)], body_bytes)

def _logout_response(env, start):
    """POST /api/auth/logout - revoke the presented session server-side."""
    token = multibot_auth.parse_cookie(env)
    if token:
        multibot_auth.revoke_session(token)
    body_bytes = b'{"ok":true}'
    return _send_compressed(env, start, "200 OK",
        [("Content-Type","application/json; charset=utf-8"),("Cache-Control","no-store"),
         multibot_auth.clear_cookie(env)], body_bytes)

def _me_response(env, start):
    """GET /api/auth/me - current operator, or 401 when not signed in."""
    user = _session_principal(env)
    if not user:
        return _json_response(start,{"ok":False,"error":"Not signed in.","code":"UNAUTHORIZED"},"401 Unauthorized",env=env)
    return _json_response(start,{"ok":True,"user":{k:user[k] for k in
        ("username","account_id","is_admin","must_change_password","last_login_at","session_expires_at")}},env=env)

def _change_password_response(env, start):
    """POST /api/auth/password - change the signed-in operator's own password."""
    user = _session_principal(env)
    if not user:
        return _json_response(start,{"ok":False,"error":"Not signed in.","code":"UNAUTHORIZED"},"401 Unauthorized",env=env)
    if not user.get("is_admin"):
        # Deliberate: only the owner changes passwords. A created operator who
        # could set its own credential could lock the owner out of an account
        # the owner is responsible for.
        return _json_response(start,{"ok":False,"error":"Only the owner account can change passwords.","code":"ADMIN_ONLY"},"403 Forbidden",env=env)
    body = _read_body(env)
    current = str(body.get("current_password") or "")
    new = str(body.get("new_password") or "")
    row = multibot_auth.get_user(user["username"])
    if not row or not multibot_auth.verify_password(current, row["password_hash"]):
        return _json_response(start,{"ok":False,"error":"Current password is incorrect.","code":"INVALID_CREDENTIALS"},"403 Forbidden",env=env)
    try:
        multibot_auth.set_password(user["username"], new)
    except multibot_auth.AuthError as exc:
        return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
    token = multibot_auth.parse_cookie(env)
    new_token, max_age = multibot_auth.create_session(
        multibot_auth.get_user(user["username"]) or user,
        ip=str(env.get("REMOTE_ADDR") or ""), user_agent=str(env.get("HTTP_USER_AGENT") or ""))
    if token:
        multibot_auth.revoke_session(token)
    body_bytes = b'{"ok":true}'
    return _send_compressed(env, start, "200 OK",
        [("Content-Type","application/json; charset=utf-8"),("Cache-Control","no-store"),
         multibot_auth.session_cookie(env, new_token, max_age)], body_bytes)


def _public_user(user: dict) -> dict:
    """One account as the browser sees it: flags as booleans, never a hash."""
    return {
        "username": user.get("username"),
        "account_id": user.get("account_id"),
        "is_admin": bool(user.get("is_admin")),
        "is_active": bool(user.get("is_active")),
        "created_at": user.get("created_at"),
        "last_login_at": user.get("last_login_at"),
    }

def _admin_users_response(env,start):
    """GET /api/admin/users - every account, never a password hash."""
    me = _session_principal(env) or {}
    users = [_public_user(u) for u in multibot_auth.list_users()]
    return _json_response(start,{"ok":True,"users":users,"you":me.get("username"),
                                 "admin_count":multibot_auth.count_admins()},env=env)

def _admin_user_create(env,start):
    """POST /api/admin/users - create an operator with a password the owner typed."""
    body = _read_body(env)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    is_admin = bool(body.get("is_admin"))
    try:
        user = multibot_auth.create_user(username, password, is_admin=is_admin, must_change_password=False)
    except multibot_auth.AuthError as exc:
        return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
    logger.info("Account created | user=%s admin=%s by=%s", user.get("username"), is_admin, (_session_principal(env) or {}).get("username"))
    return _json_response(start,{"ok":True,"user":_public_user(user)},"201 Created",env=env)

def _admin_user_update(env,start,username):
    """PATCH /api/admin/users/<u> - role and enabled flag only."""
    if multibot_auth.get_user(username) is None:
        return _json_response(start,{"ok":False,"error":f"Unknown user {username!r}.","code":"NOT_FOUND"},"404 Not Found",env=env)
    body = _read_body(env)
    try:
        if "is_admin" in body:
            multibot_auth.set_admin(username, bool(body.get("is_admin")))
        if "is_active" in body:
            multibot_auth.set_active(username, bool(body.get("is_active")))
    except multibot_auth.AuthError as exc:
        return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
    logger.info("Account updated | user=%s by=%s", username, (_session_principal(env) or {}).get("username"))
    return _json_response(start,{"ok":True,"user":_public_user(multibot_auth.get_user(username) or {})},env=env)

def _admin_user_password(env,start,username):
    """POST /api/admin/users/<u>/password - owner sets a password. Revokes sessions."""
    if multibot_auth.get_user(username) is None:
        return _json_response(start,{"ok":False,"error":f"Unknown user {username!r}.","code":"NOT_FOUND"},"404 Not Found",env=env)
    body = _read_body(env)
    password = str(body.get("password") or "")
    try:
        multibot_auth.set_password(username, password)
    except multibot_auth.AuthError as exc:
        return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
    logger.info("Password reset | user=%s by=%s", username, (_session_principal(env) or {}).get("username"))
    return _json_response(start,{"ok":True,"user":username,"sessions_revoked":True},env=env)

def _admin_user_delete(env,start,username):
    """DELETE /api/admin/users/<u> - refused for the last active admin."""
    me = (_session_principal(env) or {}).get("username")
    if me and str(username).lower() == str(me).lower():
        return _json_response(start,{"ok":False,"error":"You cannot delete the account you are signed in as.","code":"SELF_DELETE"},"400 Bad Request",env=env)
    if multibot_auth.get_user(username) is None:
        return _json_response(start,{"ok":False,"error":f"Unknown user {username!r}.","code":"NOT_FOUND"},"404 Not Found",env=env)
    try:
        multibot_auth.delete_user(username)
    except multibot_auth.AuthError as exc:
        return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
    logger.info("Account deleted | user=%s by=%s", username, me)
    return _json_response(start,{"ok":True,"user":username},env=env)

def _telegram_discover_response(env,start):
    """POST /api/telegram/discover - chats that have spoken to the bot.

    A bot cannot look up a phone number: Telegram only exposes chat ids of people
    who have started the bot. The owner asks them to send /start once, then picks
    the chat here.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        return _json_response(start,{"ok":False,"error":"TELEGRAM_BOT_TOKEN is not configured."},"400 Bad Request",env=env)
    try:
        with request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates?limit=100&timeout=0", timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        logger.warning("Telegram discover failed | error=%s", exc)
        return _json_response(start,{"ok":False,"error":f"Telegram rejected the request: {exc}"},"502 Bad Gateway",env=env)
    if not payload.get("ok"):
        return _json_response(start,{"ok":False,"error":payload.get("description") or "Telegram returned an error."},"502 Bad Gateway",env=env)
    found: dict[str, dict] = {row["chat_id"]: dict(row) for row in channels.known_chats()}
    for update in payload.get("result") or []:
        message = update.get("message") or update.get("channel_post") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None:
            continue
        name = " ".join(part for part in (chat.get("first_name"), chat.get("last_name")) if part) or chat.get("title") or chat.get("username") or str(chat_id)
        found[str(chat_id)] = {"chat_id": str(chat_id), "name": name, "type": chat.get("type") or "", "username": chat.get("username") or ""}
    configured = {str(c.get("target") or "") for c in channels.load()}
    chats = [{**row, "already_added": row["chat_id"] in configured} for row in found.values()]
    return _json_response(start,{"ok":True,"chats":chats,"count":len(chats)},env=env)

def _config_endpoint_guard(env,start):
    """Apply same-origin protection to public read-only configuration views."""
    if not _same_origin_request(env):
        logger.info("API request rejected | reason=CROSS_ORIGIN origin=%s host=%s",env.get("HTTP_ORIGIN") or env.get("HTTP_REFERER"),env.get("HTTP_HOST"))
        return _json_response(start,{"ok":False,"error":"Cross-origin requests to the dashboard API are not allowed.","code":"CROSS_ORIGIN"},"403 Forbidden",env=env)
    return None
def _authenticated_guard(env,start):
    """Same-origin plus any signed-in operator, or a machine token.

    Dashboard data exposes positions and account state, so it is never public.
    Any active account may read it: role only gates administration, not the
    trading view the owner deliberately shared.
    """
    user = _session_principal(env)
    if user:
        return None
    if _machine_token_matches(_extract_admin_token(env)):
        return None
    logger.warning("API request rejected | path=%s reason=UNAUTHORIZED", env.get("PATH_INFO"))
    return _json_response(start,{"ok":False,"error":"Authentication required: sign in or send a valid API token.","code":"UNAUTHORIZED"},"401 Unauthorized",env=env)

def _admin_only_guard(env,start):
    """Same-origin plus the owner role. Machine tokens are rejected on purpose.

    Account CRUD and recipient management can delete an operator or redirect
    every alert. A long-lived shared token that lives in a shell history must
    not be able to do that; only a signed-in admin session may.
    """
    guard=_config_endpoint_guard(env,start)
    if guard is not None: return guard
    user = _session_principal(env)
    if user and user.get("is_admin"):
        return None
    if not user:
        return _json_response(start,{"ok":False,"error":"Sign in as the owner account.","code":"UNAUTHORIZED"},"401 Unauthorized",env=env)
    logger.warning("Admin-only request rejected | path=%s user=%s reason=ADMIN_ONLY", env.get("PATH_INFO"), user.get("username"))
    return _json_response(start,{"ok":False,"error":"Only the owner account can manage accounts or recipients.","code":"ADMIN_ONLY"},"403 Forbidden",env=env)

def _operator_guard(env,start):
    """Same-origin plus an authenticated operator (any role)."""
    guard=_config_endpoint_guard(env,start)
    if guard is not None: return guard
    return _authenticated_guard(env,start)
def build_app():
    try:
        from nse_engine.jobs import mark_stale_jobs_on_startup
        mark_stale_jobs_on_startup()
    except Exception:
        pass
    try:
        multibot_auth.init_db()
        bootstrap_user = os.getenv("MULTIBOT_OWNER_USER", "").strip()
        bootstrap_password = os.getenv("MULTIBOT_OWNER_PASSWORD", "").strip()
        if bootstrap_user and bootstrap_password and multibot_auth.user_count() == 0:
            multibot_auth.create_user(bootstrap_user, bootstrap_password, account_id=bootstrap_user)
            logger.warning("Bootstrap operator created from environment | user=%s", bootstrap_user)
    except Exception:
        logger.exception("Operator account initialisation failed")
    root=os.path.dirname(__file__); files={"/":("static/dashboard.html","text/html; charset=utf-8"),"/dashboard":("static/dashboard.html","text/html; charset=utf-8"),"/app.js":("static/app.js","application/javascript"),"/lightweight-charts.js":("static/lightweight-charts.js","application/javascript"),"/chart_terminal.js":("static/chart_terminal.js","application/javascript"),"/styles.css":("static/styles.css","text/css"),"/appearance.js":("static/appearance.js","application/javascript"),"/dashboard-live-wiring.js":("static/dashboard-live-wiring.js","application/javascript"),"/appearance-overrides.css":("static/appearance-overrides.css","text/css"),"/foundation.css":("static/foundation.css","text/css"),"/notifications.js":("static/notifications.js","application/javascript"),"/manifest.webmanifest":("static/manifest.webmanifest","application/manifest+json"),"/sw.js":("static/sw.js","application/javascript"),"/app-icon.svg":("static/app-icon.svg","image/svg+xml"),"/login":("static/login.html","text/html; charset=utf-8"),"/admin.js":("static/admin.js","application/javascript"),"/chart_pro.js":("static/chart_pro.js","application/javascript")}
    def app(env,start):
        path=env.get("PATH_INFO","/"); query=parse.parse_qs(env.get("QUERY_STRING",""))
        if path=="/ping":
            global LAST_PING_AT
            with LOCK: LAST_PING_AT=now().isoformat(); last_ping=LAST_PING_AT
            logger.info("Keepalive ping received | at=%s",last_ping)
            start("200 OK",[("Content-Type","text/plain"),("Cache-Control","no-store")])
            return [b"pong"]
        if path=="/api/health":
            # Public health contract: expose status and keepalive only.
            try:
                current=now()
                with LOCK: last_ping=LAST_PING_AT
                keepalive_age_minutes=None
                keepalive="UNKNOWN"
                if last_ping:
                    keepalive_age_minutes=max(0,(current-pd.Timestamp(last_ping)).total_seconds()/60)
                    keepalive="OK" if keepalive_age_minutes <= 15 else "STALE"
                payload={"ok":True,"status":"ONLINE","timestamp":current.isoformat(),
                    "keepalive":keepalive,"last_ping_at":last_ping,
                    "keepalive_age_minutes":round(keepalive_age_minutes,1) if keepalive_age_minutes is not None else None}
                return _json_response(start,payload)
            except Exception:
                logger.exception("Health check failed")
                return _json_response(start,{"ok":False,"status":"DEGRADED","timestamp":now().isoformat()},"503 Service Unavailable")
        if path=="/api/auth/login":
            if env.get("REQUEST_METHOD","GET").upper()!="POST":
                return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
            return _login_response(env,start)
        if path=="/api/auth/logout":
            if env.get("REQUEST_METHOD","GET").upper()!="POST":
                return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
            return _logout_response(env,start)
        if path=="/api/auth/me":
            return _me_response(env,start)
        if path=="/api/auth/password":
            if env.get("REQUEST_METHOD","GET").upper()!="POST":
                return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
            return _change_password_response(env,start)
        if path=="/api/admin/users":
            guard=_admin_only_guard(env,start)
            if guard is not None: return guard
            method=str(env.get("REQUEST_METHOD","GET")).upper()
            if method=="GET":
                return _admin_users_response(env,start)
            if method=="POST":
                return _admin_user_create(env,start)
            return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
        if path.startswith("/api/admin/users/"):
            guard=_admin_only_guard(env,start)
            if guard is not None: return guard
            rest=path[len("/api/admin/users/"):].strip("/")
            method=str(env.get("REQUEST_METHOD","GET")).upper()
            if rest.endswith("/password"):
                target=rest[:-len("/password")].strip("/")
                if method!="POST":
                    return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
                return _admin_user_password(env,start,parse.unquote(target))
            target=parse.unquote(rest)
            if method in ("PATCH","PUT"):
                return _admin_user_update(env,start,target)
            if method=="DELETE":
                return _admin_user_delete(env,start,target)
            return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
        if path=="/api/telegram/discover":
            guard=_admin_only_guard(env,start)
            if guard is not None: return guard
            if env.get("REQUEST_METHOD","GET").upper()!="POST":
                return _json_response(start,{"ok":False,"error":"Method not allowed.","code":"METHOD_NOT_ALLOWED"},"405 Method Not Allowed",env=env)
            return _telegram_discover_response(env,start)
        if path=="/api/dashboard":
            # Operator-only dashboard data; mutations remain separately guarded.
            guard=_operator_guard(env,start)
            if guard is not None: return guard
            request_started=time.monotonic()
            try:
                payload=snapshot()
                logger.info("Dashboard API request complete | elapsed_ms=%s",round((time.monotonic()-request_started)*1000))
                return _dashboard_json_response(env,start,payload)
            except Exception as exc:
                logger.exception("Dashboard API request failed | elapsed_ms=%s",round((time.monotonic()-request_started)*1000))
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error")
        if path=="/api/diagnostics/sweep":
            guard=_operator_guard(env,start)
            if guard is not None: return guard
            try:return _json_response(start,_sweep_diagnostic_payload(period=query.get("period",["30d"])[0]),env=env)
            except RuntimeLeadershipError as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"503 Service Unavailable",env=env)
            except Exception as exc:
                logger.exception("Sweep diagnostics failed")
                return _json_response(start,{"ok":False,"error_type":type(exc).__name__,"error":str(exc)},"500 Internal Server Error",env=env)
        if path=="/api/settings":
            guard=_operator_guard(env,start)
            if guard is not None: return guard
            if env.get("REQUEST_METHOD","GET").upper()!="GET":
                return _json_response(start,{"ok":False,"error":"Settings editing is disabled on this public dashboard."},"403 Forbidden",env=env)
            try:
                return _settings_response(env,start)
            except Exception as exc:
                logger.exception("Settings request failed")
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error",env=env)
        if path=="/api/notifications":
            if env.get("REQUEST_METHOD","GET").upper()!="GET":
                guard=_admin_only_guard(env,start)
                if guard is not None: return guard
                try:
                    channels.save(_read_body(env))
                except ValueError as exc:
                    return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
                logger.info("Notification channels updated | by=%s", (_session_principal(env) or {}).get("username"))
                return _notifications_response(env,start)
            guard=_operator_guard(env,start)
            if guard is not None: return guard
            try:
                return _notifications_response(env,start)
            except Exception as exc:
                logger.exception("Notification channel request failed")
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error",env=env)
        if path=="/api/telegram/test":
            guard=_admin_api_guard(env,start)
            if guard is not None: return guard
            try:
                ok=send_message(TelegramMessage("MSG-PING-V1","🧪 *MULTIBOT2 PING*\nTelegram connection is working!"),TelegramConfig.from_env())
                return _json_response(start,{"ok":bool(ok)},env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error",env=env)
        if path=="/api/pylab/init":
            try:
                import py_sandbox
                return _json_response(start,py_sandbox.get_pylab_init(),env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error",env=env)
        if path=="/api/pylab/script":
            try:
                import py_sandbox
                nm=query.get("name",[""])[0]
                return _json_response(start,{"ok":True,"name":nm,"code":py_sandbox.load_script(nm)},env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"404 Not Found",env=env)
        if path in ("/api/pylab/run","/api/pylab/save","/api/pylab/delete"):
            guard=_admin_api_guard(env,start)
            if guard is not None: return guard
            if os.getenv("ENABLE_PY_SANDBOX","false").strip().lower()!="true":
                return _json_response(start,{"ok":False,"error":"Python sandbox disabled in production.","code":"SANDBOX_DISABLED"},"403 Forbidden",env=env)
            try:
                import py_sandbox
                clen=int(env.get("CONTENT_LENGTH") or 0)
                raw=env["wsgi.input"].read(clen) if clen>0 else b"{}"
                payload=json.loads(raw.decode("utf-8"))
                if path=="/api/pylab/run":
                    out=py_sandbox.run_isolated_python(payload)
                elif path=="/api/pylab/save":
                    out=py_sandbox.save_script(payload.get("name",""),payload.get("code",""))
                else:
                    out=py_sandbox.delete_script(payload.get("name",""))
                return _json_response(start,out,env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
        if path=="/api/builder/templates":
            guard=_operator_guard(env,start)
            if guard is not None: return guard
            try:
                import fno_builder
                return _json_response(start,fno_builder.get_builder_metadata(),env=env)
            except Exception as exc:
                logger.exception("Builder templates failed")
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error",env=env)
        if path in ("/api/builder/run","/api/builder/save","/api/builder/delete"):
            guard=_admin_api_guard(env,start)
            if guard is not None: return guard
            try:
                import fno_builder
                from nse_engine.futures import DataUnavailableError
                clen=int(env.get("CONTENT_LENGTH") or 0)
                raw=env["wsgi.input"].read(clen) if clen>0 else b"{}"
                payload=json.loads(raw.decode("utf-8"))
                if path=="/api/builder/run": out=fno_builder.run_builder_backtest(payload)
                elif path=="/api/builder/save": out={"ok":True,"saved":fno_builder.save_custom_strategy(payload)}
                else: out={"ok":True,"deleted":fno_builder.delete_custom_strategy(str(payload.get("id") or ""))}
                return _json_response(start,out,env=env)
            except DataUnavailableError as exc:
                return _json_response(start,{"ok":False,"code":"DATA_UNAVAILABLE","error":str(exc)},"422 Unprocessable Entity",env=env)
            except Exception as exc:
                logger.exception("Builder request failed")
                return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
        if path=="/api/chart/candles":
            guard=_config_endpoint_guard(env,start)
            if guard is not None: return guard
            principal, auth_err = _authenticate_principal(env, start)
            if auth_err is not None: return auth_err
            try:
                from nse_data.catalog import query_chart_candles
                from nse_data.time_contract import TemporalContractError
                sym=query.get("symbol",["NIFTY"])[0]
                itype=query.get("instrument_type",["spot"])[0]
                tf=query.get("tf",["5m"])[0]
                before_raw=query.get("before_ts",[None])[0]
                before_ts=int(before_raw) if before_raw not in (None,"") else None
                limit=int(query.get("limit",["500"])[0])
                after_raw=query.get("after_ts",[None])[0]
                after_ts=int(after_raw) if after_raw not in (None,"") else None
                anchor_date=(query.get("date",[None])[0] or "").strip() or None
                expiry=query.get("expiry",[None])[0]
                strike_raw=query.get("strike",[None])[0]
                strike=int(strike_raw) if strike_raw not in (None,"") else None
                otype=query.get("option_type",[None])[0]
                out=query_chart_candles(symbol=sym,instrument_type=itype,tf=tf,before_ts=before_ts,after_ts=after_ts,anchor_date=anchor_date,limit=limit,expiry=expiry,strike=strike,option_type=otype)
                return _json_response(start,out,env=env)
            except TemporalContractError as exc:
                return _json_response(start,{"ok":False,"code":exc.code,"error":str(exc),"column_type":exc.column_type,"is_tz_aware":exc.is_tz_aware,"remediation_hint":exc.remediation_hint},"422 Unprocessable Entity",env=env)
            except FileNotFoundError as exc:
                return _json_response(start,{"ok":False,"code":"CONTRACT_NOT_FOUND","error":str(exc)},"404 Not Found",env=env)
            except ValueError as exc:
                # Bad symbol/timeframe/strike/cursor: the caller can fix the request.
                return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
            except Exception as exc:
                # A Parquet read failure or a DuckDB error is the server's problem, not
                # a malformed request; a 400 would send the operator hunting for a typo.
                logger.exception("Chart data query failed")
                return _json_response(start,{"ok":False,"code":"CHART_DATA_ERROR","error":f"Chart data could not be read: {exc}"},"500 Internal Server Error",env=env)
        if path in ("/api/chart/assets","/api/chart/search","/api/chart/bars","/api/chart/strikes"):
            guard=_config_endpoint_guard(env,start)
            if guard is not None: return guard
            principal, auth_err = _authenticate_principal(env, start)
            if auth_err is not None: return auth_err
            try:
                from nse_data import chart_feed
                if path=="/api/chart/assets":
                    return _json_response(start,chart_feed.list_assets(),env=env)
                if path=="/api/chart/search":
                    raw_limit=query.get("limit",["40"])[0]
                    try:
                        limit=int(raw_limit)
                    except (TypeError,ValueError):
                        return _json_response(start,{"ok":False,"error":"limit must be a whole number"},"400 Bad Request",env=env)
                    return _json_response(start,chart_feed.search_assets(query.get("q",[""])[0],limit=limit),env=env)
                if path=="/api/chart/strikes":
                    return _json_response(start,{"ok":True,"strikes":chart_feed.distinct_strikes(
                        query.get("symbol",["NIFTY"])[0],query.get("expiry",[""])[0])},env=env)
                def _int_param(name):
                    raw=query.get(name,[None])[0]
                    if raw in (None,""): return None
                    try:
                        return int(raw)
                    except (TypeError,ValueError):
                        raise ValueError(f"{name} must be an integer") from None
                out=chart_feed.load_bars(
                    query.get("symbol",[""])[0],
                    query.get("exchange",[""])[0],
                    query.get("interval",["5m"])[0],
                    start_ts=_int_param("from"),
                    end_ts=_int_param("to"),
                    count_back=_int_param("countback"),
                )
                return _json_response(start,out,env=env)
            except FileNotFoundError as exc:
                return _json_response(start,{"ok":False,"code":"CHART_ASSET_NOT_FOUND","error":str(exc)},"404 Not Found",env=env)
            except ValueError as exc:
                return _json_response(start,{"ok":False,"code":"BAD_CHART_REQUEST","error":str(exc)},"400 Bad Request",env=env)
            except Exception as exc:
                logger.exception("Chart feed query failed")
                return _json_response(start,{"ok":False,"code":"CHART_DATA_ERROR",
                    "error":f"Stored chart data could not be read: {exc}"},"500 Internal Server Error",env=env)
        if path=="/api/fno/data-audit":
            guard=_config_endpoint_guard(env,start)
            if guard is not None: return guard
            principal, auth_err = _authenticate_principal(env, start)
            if auth_err is not None: return auth_err
            try:
                from nse_data.catalog import get_data_audit_summary
                return _json_response(start,get_data_audit_summary(),env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"500 Internal Server Error",env=env)
        if path=="/api/fno/contracts":
            guard=_config_endpoint_guard(env,start)
            if guard is not None: return guard
            principal, auth_err = _authenticate_principal(env, start)
            if auth_err is not None: return auth_err
            try:
                from nse_data.catalog import list_option_contracts
                sym=query.get("symbol",["NIFTY"])[0]
                return _json_response(start,list_option_contracts(sym),env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
        if path=="/api/fno/jobs" or path.startswith("/api/fno/jobs/"):
            method=env.get("REQUEST_METHOD","GET").upper()
            principal, auth_err = _authenticate_principal(env, start)
            if auth_err is not None: return auth_err
            acct_id, is_admin = principal
            from nse_engine.jobs import cancel_fno_job, get_fno_job, submit_fno_job
            if method=="POST" and path=="/api/fno/jobs":
                try:
                    clen=int(env.get("CONTENT_LENGTH") or 0)
                    raw=env["wsgi.input"].read(clen) if clen>0 else b"{}"
                    payload=json.loads(raw.decode("utf-8"))
                    return _json_response(start,submit_fno_job(payload,owner_account_id=acct_id),"202 Accepted",env=env)
                except Exception as exc:
                    return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
            if path.startswith("/api/fno/jobs/"):
                job_id=path.split("/api/fno/jobs/",1)[1].strip("/")
                try:
                    if method=="DELETE":
                        res=cancel_fno_job(job_id,requester_account_id=acct_id,is_admin=is_admin)
                        if res is None:
                            return _json_response(start,{"ok":False,"error":"Job not found"},"404 Not Found",env=env)
                        return _json_response(start,res,env=env)
                    job=get_fno_job(job_id,requester_account_id=acct_id,is_admin=is_admin)
                    if job is None:
                        return _json_response(start,{"ok":False,"error":"Job not found"},"404 Not Found",env=env)
                    return _json_response(start,job,env=env)
                except PermissionError as exc:
                    return _json_response(start,{"ok":False,"code":"FORBIDDEN","error":str(exc)},"403 Forbidden",env=env)
        if path=="/api/backtest/range":
            guard=_operator_guard(env,start)
            if guard is not None: return guard
            try:
                ensure_runtime()
                sym = query.get("symbol",[""])[0].strip().upper()
                strat = query.get("strategy",[""])[0].strip().lower()
                st = REGISTRY.get(strat)
                iv = st.data_request(sym, period="1y")[0] if st else "1h"
                safe = sym.replace("^","_").replace("=","_")
                p = f"data/candles/{sym}__{iv}.csv"
                if not os.path.exists(p):
                    p = f"data/candles/{safe}__{iv}.csv"
                if os.path.exists(p):
                    with open(p,"rb") as f:
                        f.readline()
                        first = f.readline().decode(errors="ignore").split(",")[0][:10]
                        f.seek(0, 2)
                        sz = f.tell()
                        f.seek(max(0, sz - 512))
                        last = f.read().decode(errors="ignore").strip().splitlines()[-1].split(",")[0][:10]
                    return _json_response(start,{"ok":True,"min":first,"max":last,"interval":iv},env=env)
                return _json_response(start,{"ok":True,"min":"2020-01-01","max":now().date().isoformat(),"interval":iv},env=env)
            except Exception as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
        if path in ("/api/calendar","/api/news"):
            guard=_config_endpoint_guard(env,start)
            if guard is not None: return guard
            try:return _json_response(start,_calendar_payload(query),env=env)
            except RuntimeLeadershipError as exc:return _json_response(start,{"ok":False,"error":str(exc)},"503 Service Unavailable",env=env)
            except Exception as exc:return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
        if path=="/api/backtest":
            guard=_admin_api_guard(env,start)
            if guard is not None: return guard
            try:
                ensure_runtime()
                default_strategy = REGISTRY.ids()[0]
                return _json_response(start,_backtest_payload(
                    query.get("strategy",[default_strategy])[0],
                    query.get("symbol",[LIVE_SYMBOLS[0]])[0],
                    query.get("period",["30d"])[0],
                ),env=env)
            except RuntimeLeadershipError as exc:
                return _json_response(start,{"ok":False,"error":str(exc)},"503 Service Unavailable",env=env)
            except Exception as exc:
                logger.exception("Backtest request failed")
                return _json_response(start,{"ok":False,"error":str(exc)},"400 Bad Request",env=env)
        if path == "/architecture":
            architecture_path = os.path.join(root, "docs", "architecture", "multibot2-architecture.html")
            try:
                body = open(architecture_path, "rb").read()
            except OSError:
                start("404 Not Found", [("Content-Type", "text/plain")])
                return [b"Architecture file not found"]
            return _send_compressed(env, start, "200 OK", [("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "public, max-age=300")], body)
        if path.startswith("/vendor/openalgo-charts/"):
            # Apache-2.0 chart engine (openalgo-charts 2.7.5), served unmodified
            # from static/vendor/openalgo-charts/. Filenames are allowlisted, so
            # no request can walk out of that directory.
            vendor_name=path.rsplit("/",1)[-1]
            vendor_types={"openalgo-charts.standalone.js":"application/javascript; charset=utf-8",
                "openalgo-charts.draw.standalone.js":"application/javascript; charset=utf-8",
                "openalgo-charts.indicators.standalone.js":"application/javascript; charset=utf-8",
                "openalgo-charts.widget.standalone.js":"application/javascript; charset=utf-8",
                "LICENSE":"text/plain; charset=utf-8",
                "NOTICE":"text/plain; charset=utf-8",
                "README.md":"text/markdown; charset=utf-8",
                "package.json":"application/json; charset=utf-8"}
            if vendor_name not in vendor_types:
                start("404 Not Found",[("Content-Type","text/plain; charset=utf-8")])
                return [b"Unknown chart engine file"]
            try:
                body=open(os.path.join(root,"static","vendor","openalgo-charts",vendor_name),"rb").read()
            except OSError:
                start("404 Not Found",[("Content-Type","text/plain; charset=utf-8")])
                return [b"Chart engine file missing"]
            return _send_compressed(env,start,"200 OK",[("Content-Type",vendor_types[vendor_name]),
                ("Cache-Control","public, max-age=31536000, immutable")],body)
        if path in files:
            name,typ=files[path]
            try: body=open(os.path.join(root,name),"rb").read()
            except OSError: start("404 Not Found",[("Content-Type","text/plain")]); return [b"Not found"]
            if path in ("/","/sw.js") or name.endswith(".html"):
                cache_control="no-store"
            elif typ.startswith(("text/javascript", "application/javascript", "text/css")):
                # JS/CSS carry a build token in dashboard.html, but a deploy that
                # forgets to bump it must revalidate instead of serving stale code.
                cache_control="no-cache"
            else:
                cache_control="public, max-age=3600"
            return _send_compressed(env,start,"200 OK",[("Content-Type",typ),("Cache-Control",cache_control)],body)
        start("404 Not Found",[("Content-Type","text/plain")]); return [b"Not found"]
    return app
def web_server():
    global HTTP_SERVER
    host=os.getenv("HOST","127.0.0.1")
    port=int(os.getenv("PORT","8000"))
    while not STOP.is_set():
        server=None
        try:
            server=make_server(host,port,build_app(),server_class=ThreadingWSGIServer)
            with LOCK: HTTP_SERVER=server
            logger.info("Dashboard HTTP server listening | port=%s pid=%s",port,os.getpid())
            server.serve_forever()
            return
        except OSError as exc:
            if exc.errno==errno.EADDRINUSE and not STOP.is_set():
                # Another process may already own the shared application port.
                # Keep this runtime alive and retry; do not kill its trading
                # supervisor just because this process cannot bind the UI yet.
                logger.warning("Dashboard port already in use | port=%s pid=%s retry_in=5s",port,os.getpid())
                STOP.wait(5)
                continue
            logger.exception("Dashboard HTTP server stopped unexpectedly | pid=%s",os.getpid())
            return
        except Exception:
            logger.exception("Dashboard HTTP server stopped unexpectedly | pid=%s",os.getpid())
            return
        finally:
            if server is not None:
                try: server.server_close()
                except Exception: logger.exception("Dashboard HTTP server close failed")
            with LOCK:
                if HTTP_SERVER is server:
                    HTTP_SERVER=None
def _send_chat(chat_id,message):
    config=TelegramConfig.from_env(); target=TelegramConfig(config.bot_token,str(chat_id)); send_message(message if isinstance(message,TelegramMessage) else TelegramMessage("MSG-COMMAND-V1",message),target)
def _handle_command(chat_id,cmd):
    global NEWS_PAUSE_ENABLED
    try:
        if cmd in ("/start","/menu"): _send_chat(chat_id,msg_start())
        elif cmd=="/whatsnew": _send_chat(chat_id,msg_whats_new())
        elif cmd in ("/check","/scan"): _send_chat(chat_id,msg_scan_started()); results=run_all_cycles(send=True,force=True); _send_chat(chat_id,msg_scan_result(sum(r.sent for r in results),sum(len(assets_for_strategy(st.manifest.id)) for st in REGISTRY.all())))
        elif cmd=="/balance": _send_chat(chat_id,msg_balance(ACCOUNTS))
        elif cmd=="/summary": _send_chat(chat_id,msg_summary(DB.load_trades("OPEN"),DB.load_trades("CLOSED")))
        elif cmd=="/risk": _send_chat(chat_id,msg_risk(DB.load_trades("OPEN")))
        elif cmd=="/stats": _send_chat(chat_id,msg_stats(DB.load_trades("CLOSED")))
        elif cmd=="/weekly": _send_chat(chat_id,msg_weekly(DB.load_trades("CLOSED")))
        elif cmd=="/newspause":
            # Read-modify-write plus the paired NEWS_GATE mutation. The Telegram
            # polling thread and the scheduler thread both read this, so the
            # whole flip has to be atomic under the lock that already exists.
            with LOCK:
                NEWS_PAUSE_ENABLED=not NEWS_PAUSE_ENABLED
                NEWS_GATE.enabled=NEWS_PAUSE_ENABLED
                paused=NEWS_PAUSE_ENABLED
            _send_chat(chat_id,msg_news_pause(paused))
        elif cmd=="/refreshnews": NEWS.refresh(); _send_chat(chat_id,msg_news_refresh())
        elif cmd=="/backtest": _send_chat(chat_id,msg_backtest())
        elif cmd=="/test": ensure_runtime(); frame=SERVICE.engine.provider.fetch("RELIANCE.NS",period="2d",interval="1d",validate_hourly=False); ok=frame is not None and not frame.empty; _send_chat(chat_id,msg_test(ok,"Yahoo Finance responded." if ok else "Yahoo Finance did not respond."))
    except Exception as exc:
        logger.exception("Telegram command failed")
        try:
            _send_chat(chat_id,msg_error(f"COMMAND {cmd}",exc))
        except Exception:
            logger.exception("Failed to send Telegram command error response")
def _telegram_api_call(token,method,payload=None,timeout=15):
    data=parse.urlencode(payload or {}).encode(); req=request.Request(f"https://api.telegram.org/bot{token}/{method}",data=data,method="POST",headers={"Content-Type":"application/x-www-form-urlencoded"})
    from bandwidth_metrics import record as record_bandwidth
    record_bandwidth("telegram_polling",outbound_bytes=len(data))
    with request.urlopen(req,timeout=timeout) as response:
        response_body=response.read()
        record_bandwidth("telegram_polling",requests=0,inbound_bytes=len(response_body))
        body=json.loads(response_body)
    if not body.get("ok"): raise RuntimeError(body.get("description") or f"Telegram API {method} failed")
    return body
def _prepare_telegram_polling(token):
    _telegram_api_call(token,"deleteWebhook",{"drop_pending_updates":"false"}); me=_telegram_api_call(token,"getMe").get("result",{}); logger.info("Telegram polling ready: bot=@%s id=%s",me.get("username","unknown"),me.get("id","unknown"))
def _process_telegram_update(update):
    """Process one update before acknowledging its durable Telegram offset.

    Pending updates are replayed after a crash; completed updates are skipped.
    The single runtime lease ensures only one poller owns this state machine.
    """
    update_id = int(update["update_id"])
    received_at = now().isoformat()
    if not DB.claim_telegram_update(update_id, received_at):
        return False
    message = update.get("message", {})
    chat = message.get("chat", {}) or {}
    if chat.get("id") is not None:
        # The poller confirms (and therefore consumes) this update, so
        # getUpdates will no longer list this chat when the owner opens
        # Tools. Remember it here or "Add recipient" only works once.
        try:
            channels.remember_chat(
                chat["id"],
                " ".join(p for p in (chat.get("first_name"), chat.get("last_name")) if p)
                or chat.get("title") or chat.get("username") or str(chat["id"]),
                username=chat.get("username") or "",
                ctype=chat.get("type") or "",
            )
        except Exception as exc:
            logger.warning("Could not record telegram chat | chat_id=%s error=%s",
                           chat.get("id"), exc)
    chat_id = chat.get("id")
    sender_id = message.get("from", {}).get("id")
    admin_ids = {x.strip() for x in os.getenv("ADMIN_USER_IDS", "").split(",") if x.strip()}
    message_text = str(message.get("text", ""))
    cmd = message_text.split()[0].split("@")[0].lower() if message_text else ""
    if (
        chat_id
        and sender_id is not None
        and admin_ids
        and str(chat_id) == str(settings.telegram_chat_id)
        and str(sender_id) in admin_ids
        and cmd
    ):
        # Run synchronously: acknowledging before the handler returns could
        # lose a command if the process restarted mid-execution.
        _handle_command(str(chat_id), cmd)
    DB.complete_telegram_update(update_id, update_id + 1, now().isoformat())
    return True

def telegram_commands():
    token=settings.telegram_bot_token
    if not token:return
    try:_prepare_telegram_polling(token)
    except Exception as exc: logger.warning("Telegram polling initialization failed: %s",exc); STOP.wait(30)
    conflict_logged_at=0.0; conflict_backoff=30
    while not STOP.is_set():
        try:
            _require_runtime_leader()
            data=_telegram_api_call(token,"getUpdates",{"timeout":20,"offset":DB.telegram_update_offset(),"allowed_updates":'["message"]'},timeout=30)
            conflict_backoff=30
            for update in sorted(data.get("result", []), key=lambda item: int(item["update_id"])):
                _process_telegram_update(update)
        except RuntimeLeadershipError:
            logger.info("Telegram command poller exiting after leadership loss | pid=%s",os.getpid())
            break
        except Exception as exc:
            msg=str(exc)
            if "409" in msg or "conflict" in msg.lower():
                t=time.monotonic()
                if t-conflict_logged_at>=60: logger.warning("Telegram polling conflict; another getUpdates consumer may be active | retry_in=%ss | error=%s",conflict_backoff,msg); conflict_logged_at=t
                STOP.wait(conflict_backoff)
                conflict_backoff=min(conflict_backoff*2,300)
            else:
                logger.warning("Telegram polling failed: %s",msg)
                STOP.wait(5)
def _telegram_command_polling_enabled():
    # Signal delivery uses sendMessage and does not require getUpdates polling.
    # Polling is enabled by default for the configured bot; set the environment
    # variable to false when another consumer owns getUpdates.
    return os.getenv("TELEGRAM_COMMAND_POLLING", "true").strip().lower() in {"1","true","yes","on"}

def _send_startup_announcement():
    """Send the startup notice and release notes as two separate Telegram messages."""
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        logger.info("Telegram startup announcements skipped | reason=not_configured")
        return
    try:
        config = TelegramConfig.from_env()
    except Exception as exc:
        logger.warning("Telegram startup announcements skipped | pid=%s error=%s", os.getpid(), exc)
        return

    # Keep these as two independent sends: a failure in one must not suppress
    # the other, and neither may prevent the trading runtime from starting.
    announcements = (
        ("MSG-STARTUP-V1", msg_start(), "startup"),
        ("MSG-WHATSNEW-STARTUP-V1", msg_whats_new(), "what's-new"),
    )
    for message_type, body, label in announcements:
        try:
            send_message(TelegramMessage(message_type, body), config)
            logger.info("Telegram %s announcement sent | pid=%s", label, os.getpid())
        except Exception as exc:
            logger.warning("Telegram %s announcement failed | pid=%s error=%s", label, os.getpid(), exc)

def _start_worker(name,target):
    """Start one named worker in this process; never create duplicate loops."""
    with LOCK:
        current=WORKER_THREADS.get(name)
        if current is not None and current.is_alive():
            logger.warning("Worker start skipped | name=%s pid=%s reason=already_alive",name,os.getpid())
            return current
        worker=threading.Thread(target=target,daemon=True,name=name)
        WORKER_THREADS[name]=worker
        worker.start()
        logger.info("Worker started | name=%s pid=%s",name,os.getpid())
        return worker

def _start_leader_workers():
    global RUNTIME_LEADER,REMINDER_THREAD
    RUNTIME_LEADER=True
    logger.info("Runtime leadership acquired | pid=%s owner=%s",os.getpid(),RUNTIME_OWNER_ID)
    _require_runtime_leader()
    _send_startup_announcement()
    _require_runtime_leader()
    _start_worker("scanner",scanner_loop)
    _start_worker("monitor",monitor_loop)
    _start_worker("summaries",summary_loop)
    logger.info("Summary scheduler started | daily_hour=%s weekly_day=%s pid=%s",os.getenv("SUMMARY_DAILY_HOUR","18"),os.getenv("SUMMARY_WEEKLY_DAY","6"),os.getpid())
    if settings.telegram_bot_token and settings.telegram_chat_id:
        if _telegram_command_polling_enabled():
            _start_worker("telegram",telegram_commands)
            logger.info("Telegram command polling enabled | pid=%s",os.getpid())
        else:
            logger.info("Telegram command polling disabled; signal delivery remains enabled")
        if REMINDERS is not None:
            REMINDER_THREAD=REMINDERS.start()
            logger.info("Reminder worker started | pid=%s",os.getpid())
    logger.info("MULTIBOT2 %s started: %d assets, Yahoo, %d plug-in strategies, 1h freshness, paper mode | pid=%s owner=%s",APP_VERSION,len(live_assets()),len(REGISTRY.all()),os.getpid(),RUNTIME_OWNER_ID)

def _validate_runtime_lease_backend():
    # A local SQLite lease cannot coordinate separate deployment containers.
    # Render must use the shared Supabase Postgres lease; SQLite is local-only.
    allow_local=os.getenv("MULTIBOT_ALLOW_LOCAL_RUNTIME_LEASE","").strip().lower() in {"1","true","yes","on"}
    if os.getenv("PORT") and not DB.supabase_enabled and not allow_local:
        raise RuntimeError(
            "Supabase Postgres is required for deployment-wide runtime leadership. "
            "Configure SUPABASE_DB_URL with the project's Postgres session-pooler "
            "connection string. SQLite is supported only for local development."
        )

def main():
    global _MAIN_STARTED,RUNTIME_OWNER_ID,RUNTIME_LEADER,RUNTIME_LEASE_REQUIRED,RUNTIME_LEASE_LAST_VERIFIED
    try:
        _validate_runtime_lease_backend()
    except Exception as exc:
        logger.critical("Runtime startup refused | reason=%s",exc)
        return 1
    with _MAIN_START_LOCK:
        if _MAIN_STARTED:
            logger.warning("Runtime entrypoint invoked more than once in one process | pid=%s",os.getpid())
            return 0
        _MAIN_STARTED=True

    STOP.clear()
    RUNTIME_LEASE_REQUIRED=True
    RUNTIME_LEASE_LAST_VERIFIED=0.0
    RUNTIME_OWNER_ID=f"{os.getenv('HOSTNAME','host')}:{os.getpid()}:{uuid.uuid4().hex[:12]}"
    logger.info("Runtime process booting | pid=%s owner=%s",os.getpid(),RUNTIME_OWNER_ID)

    def request_shutdown(signum,frame):
        logger.info("Runtime shutdown requested | signal=%s pid=%s",signum,os.getpid())
        STOP.set()

    previous_handlers={}
    for sig in (os_signal.SIGTERM,os_signal.SIGINT):
        try:
            previous_handlers[sig]=os_signal.getsignal(sig)
            os_signal.signal(sig,request_shutdown)
        except (ValueError,OSError):
            # Signal handlers can only be installed by the main interpreter thread.
            pass

    _start_worker("dashboard",web_server)
    try:
        while not STOP.is_set():
            if not RUNTIME_LEADER:
                try:
                    if DB.acquire_runtime_lease(RUNTIME_OWNER_ID,ttl_seconds=RUNTIME_LEASE_TTL_SECONDS):
                        # Initialize before declaring leadership. If initialization
                        # fails, release the lease so another healthy instance can try.
                        try:
                            ensure_runtime()
                            # Initialization/migration may take time on a cold
                            # deployment. Re-claim immediately before workers
                            # start so an expired lease cannot activate a stale owner.
                            if not DB.renew_runtime_lease(RUNTIME_OWNER_ID,ttl_seconds=RUNTIME_LEASE_TTL_SECONDS):
                                raise RuntimeError("Runtime lease was lost during initialization")
                            RUNTIME_LEASE_LAST_VERIFIED=time.monotonic()
                        except Exception:
                            DB.release_runtime_lease(RUNTIME_OWNER_ID)
                            raise
                        _start_leader_workers()
                    else:
                        current=DB.runtime_lease_owner() or {}
                        logger.info("Runtime standby | pid=%s active_owner=%s retry_in=%ss",os.getpid(),current.get("owner_id","unknown"),RUNTIME_LEASE_HEARTBEAT_SECONDS)
                except Exception:
                    logger.exception("Runtime leadership acquisition failed; trading workers remain stopped | pid=%s",os.getpid())
            else:
                try:
                    renewed=DB.renew_runtime_lease(RUNTIME_OWNER_ID,ttl_seconds=RUNTIME_LEASE_TTL_SECONDS)
                    if renewed: RUNTIME_LEASE_LAST_VERIFIED=time.monotonic()
                except Exception:
                    logger.exception("Runtime lease heartbeat failed; stopping trading workers | pid=%s",os.getpid())
                    renewed=False
                if not renewed:
                    RUNTIME_LEADER=False
                    logger.critical("Runtime leadership lost; fail-closed shutdown initiated | pid=%s",os.getpid())
                    STOP.set()
                    if REMINDERS is not None: REMINDERS.stop()
            STOP.wait(RUNTIME_LEASE_HEARTBEAT_SECONDS)
    finally:
        RUNTIME_LEADER=False
        STOP.set()
        if REMINDERS is not None:
            try: REMINDERS.stop()
            except Exception: logger.exception("Reminder worker shutdown failed")
        with LOCK: server=HTTP_SERVER
        if server is not None:
            try: server.shutdown()
            except Exception: logger.exception("Dashboard shutdown failed | pid=%s",os.getpid())
        # Keep the lease until every operational worker has stopped. If a worker
        # is stuck in an upstream request, leave the lease to expire rather than
        # allowing a replacement process to trade concurrently with it.
        deadline=time.monotonic()+45.0
        workers=list(WORKER_THREADS.values())
        if REMINDER_THREAD is not None: workers.append(REMINDER_THREAD)
        for worker in workers:
            if worker is threading.current_thread(): continue
            worker.join(timeout=max(0.0,deadline-time.monotonic()))
        still_alive=[worker.name for worker in workers if worker.is_alive()]
        if still_alive:
            logger.error("Runtime workers did not stop before shutdown deadline; lease left to expire | workers=%s",still_alive)
        else:
            try:
                DB.release_runtime_lease(RUNTIME_OWNER_ID)
                logger.info("Runtime lease released | pid=%s owner=%s",os.getpid(),RUNTIME_OWNER_ID)
            except Exception:
                logger.exception("Runtime lease release failed | pid=%s",os.getpid())
        for sig,handler in previous_handlers.items():
            try: os_signal.signal(sig,handler)
            except (ValueError,OSError): pass
        logger.info("Runtime process stopped | pid=%s",os.getpid())
    return 0
if __name__=="__main__": raise SystemExit(main())
