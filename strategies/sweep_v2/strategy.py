"""Sweep 4H strategy: canonical classification, no lifecycle ownership."""
from __future__ import annotations

from bisect import bisect_right

import pandas as pd

from config import LIVE_ASSET_MAP, LIVE_SYMBOLS
from strategies.base import Signal, Strategy, StrategyManifest
from sweep_engine import build_closed_candles


class SweepV2Strategy(Strategy):
    manifest=StrategyManifest(id="sweep_v2",name="Sweep 4H",version="2.1.0",description="Strict two-sided sweep followed by final-close classification with durable diagnostics.",assets=LIVE_SYMBOLS,timeframes=("1h","4h"),schedule="canonical_sweep_schedule",account="sweep_4h",capabilities=("signal","strategy_sl","risk_reward_tp","scheduled_scan","backtest"),parameters={"timeframe":{"type":"strategy","default":"asset_schedule"},"risk_reward":{"type":"number","default":2.0,"min":1.0,"max":10.0,"editable":False}})

    def data_request(self,symbol,*,period="30d"):
        asset=LIVE_ASSET_MAP[symbol]; return ("1h" if asset.market=="NSE" else "30m"),period

    def prepare_candles(self,symbol,candles,*,now):
        closed,_,_=build_closed_candles(candles,symbol,now=now,lookback_days=7); return closed

    def generate_signal(self,symbol,candles,*,now):
        asset=LIVE_ASSET_MAP[symbol]; timeframe=asset.sweep_timeframe; timestamp=candles.index[-1] if len(candles) else pd.Timestamp(now)
        if len(candles)<2:
            return Signal(self.manifest.name,self.manifest.version,symbol,"NO_SIGNAL",timestamp,timeframe,"INSUFFICIENT_CANDLES",metadata={"candle_count":len(candles)})
        previous,current=candles.iloc[-2],candles.iloc[-1]
        high_swept=float(current["high"])>float(previous["high"]); low_swept=float(current["low"])<float(previous["low"])
        diagnostics={"candle_start":pd.Timestamp(timestamp).isoformat(),"previous":{k:float(previous[k]) for k in ("open","high","low","close")},"current":{k:float(current[k]) for k in ("open","high","low","close")},"high_swept":high_swept,"low_swept":low_swept}
        if not (high_swept and low_swept):
            reason="ONE_SIDED_SWEEP" if high_swept or low_swept else "NO_SWEEP"
            diagnostics["classification"]="NO_SIGNAL"
            return Signal(self.manifest.name,self.manifest.version,symbol,"NO_SIGNAL",timestamp,timeframe,reason,metadata=diagnostics)
        entry=float(current["close"])
        if entry>float(previous["high"]):
            direction,reason,stop_loss="BUY","BULLISH",float(current["low"]); take_profit=entry+2*(entry-stop_loss)
        elif entry<float(previous["low"]):
            direction,reason,stop_loss="SELL","BEARISH",float(current["high"]); take_profit=entry-2*(stop_loss-entry)
        else:
            direction,reason,stop_loss,take_profit="NEUTRAL","NEUTRAL",None,None
        diagnostics["classification"]=direction
        return Signal(self.manifest.name,self.manifest.version,symbol,direction,timestamp,timeframe,reason,entry,stop_loss,take_profit,diagnostics)

    def backtest_signals(self, symbol, candles):
        """Build all completed sweep bars once in O(N) instead of O(N^2) per-bar slicing."""
        if candles is None or candles.empty:
            return []
        f = candles.copy().sort_index()
        asset = LIVE_ASSET_MAP[symbol]
        span_days = max(7, int((f.index[-1] - f.index[0]).total_seconds() // 86400) + 2)
        bars, _, _ = build_closed_candles(
            f, symbol, now=f.index[-1] + pd.Timedelta(days=1), lookback_days=span_days,
        )
        timeframe = asset.sweep_timeframe
        if bars.empty:
            return [
                Signal(self.manifest.name, self.manifest.version, symbol, "NO_SIGNAL",
                       ts, timeframe, "INSUFFICIENT_CANDLES", metadata={"candle_count": 0})
                for ts in f.index
            ]
        bar_ends = [
            start + (pd.Timedelta(hours=4 if start.hour == 9 else 2) if asset.asset_type == "equity"
                     else pd.Timedelta(hours=1 if timeframe == "1H" else 4))
            for start in bars.index
        ]
        pair_signals = [None]
        for k in range(1, len(bars)):
            pair_signals.append(self.generate_signal(symbol, bars.iloc[k - 1:k + 1], now=bar_ends[k]))
        result = []
        for ts in f.index:
            n_closed = bisect_right(bar_ends, ts)
            if n_closed < 2:
                result.append(Signal(
                    self.manifest.name, self.manifest.version, symbol, "NO_SIGNAL",
                    ts, timeframe, "INSUFFICIENT_CANDLES", metadata={"candle_count": n_closed},
                ))
            else:
                result.append(pair_signals[n_closed - 1])
        return result

def create_strategy(): return SweepV2Strategy()
