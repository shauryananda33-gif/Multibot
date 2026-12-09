"""Shared plug-in strategy lifecycle: evaluate -> persist -> notify -> accept trade."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from threading import RLock

import pandas as pd

from config import (
    ACCOUNT_SIZES,
    EXTRA_ASSET_STRATEGIES,
    LIVE_ASSET_MAP,
    USD_TO_INR,
    account_names,
    assets_for_strategy,
    resolve_account,
)
from db import DatabaseError, DatabaseManager
from market_sessions import market_session_status
from notification_service import NotificationService
from signal_gate import SignalGate
from signal_lifecycle import new_signal_id, signal_key
from strategies.base import Signal
from strategy_engine import StrategyEngine
from telegram import TelegramMessage, render_signal_message
from trading import AccountState, PaperTrade, TradePlan, can_open_trade, quantity_for_risk

logger=logging.getLogger("multibot2.strategy_service")

class RuntimeLeadershipError(RuntimeError):
    """Raised when this process no longer owns the live worker lease."""

@dataclass(frozen=True)
class DispatchResult:
    symbol:str; signal:Signal; trade:PaperTrade|None; message:TelegramMessage|None
    sent:bool; reason:str; account:str; trade_id:str|None=None; signal_id:str|None=None

class StrategyService:
    @staticmethod
    def _live_fetch_period(strategy_id, period):
        """Keep recurring 5m live scans small; backtests retain their requested history."""
        if strategy_id == "engulfing_66_sma_5m" and str(period or "").strip().lower() == "30d":
            return "5d"
        return period

    def __init__(self,*,registry,provider=None,database=None,accounts=None,account_lock=None,telegram_config=None,notifier=None,news_gate=None,runtime_guard=None):
        self.registry=registry; self.engine=StrategyEngine(provider); self.database=database or DatabaseManager(); self.runtime_guard=runtime_guard
        self.gate=SignalGate(); self.news_gate=news_gate; self.telegram_config=telegram_config; self.notifier=notifier or NotificationService(self.database,telegram_config)
        self._lock=account_lock or RLock()
        if accounts is not None:self.accounts=accounts
        else:
            today=pd.Timestamp.now(tz="Asia/Kolkata").date().isoformat(); rows=self.database.load_accounts(account_names(),ACCOUNT_SIZES,today)
            self.accounts={n:AccountState(n,float(rows[n]["starting_balance"]),float(rows[n]["balance"]),float(rows[n]["planned_risk_used"]),int(rows[n]["trades_today"])) for n in account_names()}

    def _check_runtime_guard(self):
        if self.runtime_guard is not None:
            self.runtime_guard()

    def _now(self,value=None):
        t=pd.Timestamp.now(tz="Asia/Kolkata") if value is None else pd.Timestamp(value)
        if t.tzinfo is None: raise ValueError("Runtime timestamp must be timezone-aware")
        return t.tz_convert("Asia/Kolkata")

    def scan_symbol(self,strategy_id,symbol,*,now=None,period="30d"):
        strategy=self.registry.get(strategy_id); current=self._now(now)
        if symbol not in strategy.manifest.assets and strategy_id not in EXTRA_ASSET_STRATEGIES.get(symbol, ()): raise ValueError(f"{strategy_id} does not support {symbol}")
        asset=LIVE_ASSET_MAP[symbol]
        period=self._live_fetch_period(strategy_id, period)
        interval,fetch_period=strategy.data_request(symbol,period=period)
        # Filled by the provider as the frame is obtained: when validation
        # fails later, the failure record must say fresh-vs-cache and how old.
        provenance={"source":"unknown","yahoo_symbol":asset.yahoo_symbol,"interval":interval,"period":fetch_period,"age_seconds":None,"cache_key":None}
        try:
            raw=self.engine.fetch(strategy,symbol,period=period,provenance=provenance)
            signal,prepared=self.engine.evaluate(strategy,symbol,now=current,period=period,candles=raw)
        except DatabaseError:
            raise
        except Exception as exc:
            self._attach_market_data_diagnostics(exc,strategy=strategy,asset=asset,symbol=symbol,provenance=provenance,scan_ts=current)
            raise
        metadata=dict(signal.metadata or {})
        metadata.update({"raw_candle_count":len(raw),"prepared_candle_count":len(prepared)})
        signal=Signal(signal.strategy,signal.version,signal.symbol,signal.direction,signal.timestamp,signal.timeframe,signal.reason,signal.entry,signal.stop_loss,signal.take_profit,metadata)
        return signal,prepared

    @staticmethod
    def _attach_market_data_diagnostics(exc,*,strategy,asset,symbol,provenance,scan_ts):
        """Enrich a market-data failure with the full internal capture list.

        Everything captured is market-data context only (symbols, timings,
        invalid-cell detail, cache provenance) — never configuration secrets.
        The diagnostics ride on the exception for logs, signal metadata and
        the dashboard; the Telegram bubble only ever sees a short summary.
        """
        diagnostics=dict(getattr(exc,"diagnostics",None) or {})
        diagnostics.update({
            "strategy":strategy.manifest.id,
            "asset":asset.label,
            "symbol":symbol,
            "yahoo_symbol":provenance.get("yahoo_symbol"),
            "provider_interval":provenance.get("interval"),
            "requested_period":provenance.get("period"),
            "data_source":provenance.get("source"),
            "cache_age_seconds":provenance.get("age_seconds"),
            "cache_key":provenance.get("cache_key"),
            "scan_timestamp":scan_ts.isoformat(),
            "error":str(exc),
        })
        exc.diagnostics=diagnostics
        logger.warning("Market-data failure diagnostics | %s",json.dumps(diagnostics,default=str))

    def _record(self,signal,key,status):
        """Persist every detected signal first and return the canonical persisted ID."""
        requested_id=new_signal_id()
        # DatabaseManager may reuse an existing canonical ID for the same signal_key.
        # Always propagate that returned ID so deliveries can never reference a
        # non-existent signal_events row in Supabase.
        return self.database.record_signal_event(requested_id,key,signal,pipeline_status=status)

    def _result(self,symbol,signal,account,reason,**kw): return DispatchResult(symbol,signal,kw.get("trade"),kw.get("message"),kw.get("sent",False),reason,account,kw.get("trade_id"),kw.get("signal_id"))

    def dispatch(self,strategy_id,symbol,signal,*,current_price,now=None,send=True):
        self._check_runtime_guard()
        strategy=self.registry.get(strategy_id); asset=LIVE_ASSET_MAP[symbol]; current=self._now(now); account_name=resolve_account(strategy_id,asset,current,strategy.manifest.account)
        key=signal_key(signal,self.gate,symbol); sid=self._record(signal,key,"GENERATED")
        if not signal.is_directional:
            self.database.update_signal_status(sid,"NON_DIRECTIONAL")
            return self._result(symbol,signal,account_name,signal.reason or "NO_DIRECTIONAL_SIGNAL",signal_id=sid)
        if not self.gate.is_fresh(signal,now=current):
            # Stale is a delivery decision, never a persistence decision. The event
            # was already recorded above and remains visible in dashboard history.
            self.database.update_signal_status(sid,"STALE")
            try:
                self.database.record_delivery(
                    sid, channel="telegram", status="NOT_SENT_STALE",
                    metadata={"signal_key":key,"reason":"STALE_SIGNAL"}
                )
            except Exception as exc:
                # Dashboard history must remain available even if delivery auditing
                # is temporarily unavailable.
                logger.warning("Stale delivery audit skipped for signal %s: %s",sid,exc)
            # Stale signals are no longer pushed to Telegram as individual warnings.
            # The NOT_SENT_STALE delivery row above is the durable audit record and
            # is what the dashboard reports; pushing one bubble per stale signal
            # (25 assets x frequent sweeps) was the dominant source of Telegram noise.
            return self._result(symbol,signal,account_name,"STALE_SIGNAL",signal_id=sid)
        with self._lock:
            count=self.database.signal_count(key)
            if count>=2:
                self.database.update_signal_status(sid,"DUPLICATE_LIMIT"); return self._result(symbol,signal,account_name,"DUPLICATE_SIGNAL_LIMIT",signal_id=sid)
            if count==1:
                self.database.update_signal_status(sid,"REMINDER_PENDING"); return self._result(symbol,signal,account_name,"REMINDER_PENDING",signal_id=sid)
            account=self.accounts[account_name]
            if not can_open_trade(account):
                self.database.update_signal_status(sid,"ACCOUNT_LIMIT"); return self._result(symbol,signal,account_name,"ACCOUNT_DAILY_LIMIT",signal_id=sid)
            max_per_asset = (strategy.manifest.parameters.get("max_trades_per_asset") or {}).get("default")
            if max_per_asset is not None and self.database.count_trades_today(account_name, symbol, current.date().isoformat()) >= int(max_per_asset):
                self.database.update_signal_status(sid,"ASSET_DAILY_LIMIT"); return self._result(symbol,signal,account_name,"ASSET_DAILY_LIMIT",signal_id=sid)
            plan_tuple=strategy.build_trade_plan(signal,entry=current_price)
            if not plan_tuple:
                self.database.update_signal_status(sid,"NO_TRADE_PLAN"); return self._result(symbol,signal,account_name,"NO_TRADE_PLAN",signal_id=sid)
            entry,sl,tp=plan_tuple; fx=1.0 if asset.currency=="INR" else USD_TO_INR
            qty=quantity_for_risk(entry,sl,account=account,fx_rate=fx)
            plan=TradePlan(strategy.manifest.name,signal.direction,signal.timestamp,float(entry),float(sl),float(tp),timeframe=signal.timeframe,strategy_version=signal.version,metadata=signal.metadata,trailing_policy=strategy.trailing_policy(),fx_rate=fx)
            trade=PaperTrade(plan=plan,account=account_name,quantity=qty)
            age=max(0,int(self.gate.age_hours(signal,now=current)*60))
            message=render_signal_message(signal,symbol=symbol,asset=asset.label,market=asset.market,timeframe=signal.timeframe,entry=entry,stop_loss=sl,take_profit=tp,quantity=qty,risk=trade.planned_risk,account=account_name,freshness="FRESH",age_str=f"{age} min ago")
            self.database.update_signal_status(sid,"READY")
            if not send:return self._result(symbol,signal,account_name,"READY_TO_SEND",trade=trade,message=message,signal_id=sid)
            self._check_runtime_guard()
            delivered=self.notifier.deliver(signal_id=sid,message=message,metadata={"signal_key":key,"strategy":strategy.manifest.id,"symbol":symbol})
            if not delivered:
                self.database.update_signal_status(sid,"DELIVERY_FAILED")
                return self._result(symbol,signal,account_name,"TELEGRAM_FAILED",trade=trade,message=message,signal_id=sid)
            # Telegram has accepted the message. Persist send-state immediately so a later
            # trade/account persistence failure can never make this signal look unsent.
            self.database.record_signal_send(
                key,current.isoformat(),(current+pd.Timedelta(hours=1)).isoformat(),
                message.text,{"signal_id":sid,"message_type":message.message_type}
            )
            self.database.update_signal_status(sid,"DELIVERED")

            trade_id=f"{account_name}_{symbol}_{int(current.timestamp()*1000)}"
            row={"id":trade_id,"status":"OPEN","signal_id":sid,"symbol":symbol,"label":asset.label,"market":asset.market,"asset_type":asset.asset_type,"group":asset.group,"timeframe":signal.timeframe,"account":account_name,"strategy":plan.strategy,"strategy_id":strategy.manifest.id,"strategy_version":plan.strategy_version,"type":signal.direction,"entry":entry,"sl":sl,"tp":tp,"qty":qty,"risk_per_unit":plan.risk_per_unit,"risk_per_unit_inr":plan.risk_per_unit_inr,"fx_rate":plan.fx_rate,"currency":asset.currency,"planned_risk":trade.planned_risk,"signal_ts":signal.timestamp.isoformat(),"opened_at":current.isoformat(),"trailing_policy":plan.trailing_policy}
            try:
                outcome, account_row = self.database.open_trade_and_update_account(
                    trade_id, row, current.isoformat(), account_name=account_name,
                    planned_risk=trade.planned_risk, reset_date=current.date().isoformat(),
                    daily_trade_limit=account.daily_trade_limit,
                    max_daily_planned_risk=account.max_daily_planned_risk,
                )
                if outcome == "LIMIT":
                    self.database.update_signal_status(sid,"SENT_ACCOUNT_LIMIT_RACE")
                    return self._result(symbol,signal,account_name,"SENT_ACCOUNT_LIMIT_RACE",trade=trade,message=message,sent=True,signal_id=sid)
                if account_row is None:
                    raise DatabaseError(f"Account {account_name!r} missing after trade reservation")
                self.accounts[account_name]=AccountState(
                    account_name, float(account_row["starting_balance"]),
                    float(account_row["balance"]), float(account_row["planned_risk_used"]),
                    int(account_row["trades_today"]),
                )
            except Exception as exc:
                # Delivery is already durable; never convert a sent signal into an unsent/error signal.
                logger.exception("Post-delivery persistence failed for signal %s: %s",sid,exc)
                return self._result(symbol,signal,account_name,"SENT_PERSISTENCE_FAILED",trade=trade,message=message,sent=True,trade_id=trade_id,signal_id=sid)

            return self._result(symbol,signal,account_name,"SENT_AND_ACCEPTED",trade=trade,message=message,sent=True,trade_id=trade_id,signal_id=sid)

    def current_price(self,symbol,*,priority=5):
        asset=LIVE_ASSET_MAP[symbol]
        try:
            frame=self.engine.provider.fetch(asset.yahoo_symbol,period="1d",interval="1m",validate_hourly=False,priority=priority)
            if frame.empty:
                return None
            close=frame["close"]
            # Guard the scalar contract even for legacy/custom providers that may
            # still hand back duplicate column labels.
            if isinstance(close,pd.DataFrame):
                close=close.iloc[:,0]
            value=close.iloc[-1]
            if isinstance(value,pd.Series):
                value=value.iloc[0]
            return float(value)
        except DatabaseError:
            raise
        except Exception as exc:
            logger.warning("Current price lookup failed for %s: %s",symbol,exc)
            return None

    def scan_and_dispatch(self,strategy_id,*,now=None,period="30d",send=True):
        strategy=self.registry.get(strategy_id); current=self._now(now); results=[]
        # assets_for_strategy() is the manifest unioned with any asset the
        # operator assigned to this strategy from the dashboard, so an added
        # asset is actually scanned instead of only appearing in the universe.
        closed_assets = 0
        for asset in assets_for_strategy(strategy_id):
            self._check_runtime_guard()
            session = market_session_status(asset, current.to_pydatetime())
            if not session.is_open:
                closed_assets += 1
                logger.info(
                    "Market closed; scan skipped | strategy=%s symbol=%s market=%s reason=%s at=%s",
                    strategy_id, asset.symbol, session.market, session.reason, current.isoformat(),
                )
                continue
            try:
                pause = self.news_gate.check(asset,current) if self.news_gate else None
                if pause:
                    signal=Signal(strategy.manifest.name,strategy.manifest.version,asset.symbol,"NO_SIGNAL",current,strategy.manifest.timeframes[0],"PAUSED_BY_NEWS",metadata=pause)
                    key=signal_key(signal,self.gate,asset.symbol); sid=self._record(signal,key,"PAUSED_BY_NEWS")
                    results.append(self._result(asset.symbol,signal,resolve_account(strategy_id,asset,current,strategy.manifest.account),"PAUSED_BY_NEWS",signal_id=sid))
                    continue
                signal,_=self.scan_symbol(strategy_id,asset.symbol,now=current,period=period)
                price=self.current_price(asset.symbol) if signal.is_directional else 0.0
                if signal.is_directional:
                    metadata=dict(signal.metadata or {})
                    # A strategy-confirmed entry is authoritative enough to preserve a valid signal
                    # when the separate best-effort 1-minute quote lookup is unavailable.
                    resolved_price=price if price is not None else signal.entry
                    metadata.update({"current_price":price,"entry_source":"LIVE_QUOTE" if price is not None else "SIGNAL_ENTRY_FALLBACK"})
                    if resolved_price is None:
                        metadata["current_price_error"]="CURRENT_PRICE_AND_SIGNAL_ENTRY_UNAVAILABLE"
                        signal=Signal(signal.strategy,signal.version,signal.symbol,"NO_SIGNAL",signal.timestamp,signal.timeframe,"MARKET_DATA_ERROR",metadata=metadata)
                    else:
                        signal=Signal(signal.strategy,signal.version,signal.symbol,signal.direction,signal.timestamp,signal.timeframe,signal.reason,signal.entry,signal.stop_loss,signal.take_profit,metadata)
                        price=float(resolved_price)
                results.append(self.dispatch(strategy_id,asset.symbol,signal,current_price=price or 0.0,now=current,send=send))
            except (RuntimeLeadershipError,DatabaseError):
                raise
            except Exception as exc:
                signal=Signal(strategy.manifest.name,strategy.manifest.version,asset.symbol,"NO_SIGNAL",current,strategy.manifest.timeframes[0],"MARKET_DATA_ERROR",metadata={"error":str(exc)} if not getattr(exc,"diagnostics",None) else {"error":str(exc),"diagnostics":exc.diagnostics})
                key=signal_key(signal,self.gate,asset.symbol); sid=self._record(signal,key,"ERROR")
                results.append(self._result(asset.symbol,signal,resolve_account(strategy_id,asset,current,strategy.manifest.account),f"MARKET_DATA_ERROR: {exc}",signal_id=sid))
        if closed_assets:
            logger.info(
                "Market-session gate summary | strategy=%s scanned=%d skipped_closed=%d",
                strategy_id, len(results), closed_assets,
            )
        return results
