"""15-min Opening Range Breakout (ORB) + EMA20 strategy for NSE Indices (1m/5m)."""
from __future__ import annotations
import pandas as pd
from strategies.base import Signal, Strategy, StrategyManifest


class OrbEmaFnoStrategy(Strategy):
    manifest = StrategyManifest(
        id="orb_ema_fno",
        name="15m ORB + EMA20 (F&O)",
        version="1.0.0",
        description="15-minute Opening Range Breakout aligned with 20-EMA, 1:2 RR (0.35% SL / 0.70% TP).",
        assets=("^NSEI", "^NSEBANK"),
        timeframes=("5m", "1m"),
        schedule="nse_5m",
        parameters={
            "sl_pct": {"default": 0.0035, "min": 0.001, "max": 0.02},
            "tp_pct": {"default": 0.0070, "min": 0.002, "max": 0.05},
            "ema_len": {"default": 20, "min": 5, "max": 100},
        },
        account="nifty",
    )

    def generate_signal(self, symbol: str, candles: pd.DataFrame, *, now: pd.Timestamp) -> Signal:
        if candles is None or len(candles) < 25:
            return Signal(self.manifest.name, self.manifest.version, symbol, "NO_SIGNAL", now, "5m", "WARMUP")
        df = candles.sort_index().copy()
        if df.index.tz is None:
            df.index = df.index.tz_localize("Asia/Kolkata")
        else:
            df.index = df.index.tz_convert("Asia/Kolkata")

        last_ts = df.index[-1]
        hm = last_ts.strftime("%H:%M")
        if hm < "09:30" or hm > "15:10":
            return Signal(self.manifest.name, self.manifest.version, symbol, "NO_SIGNAL", last_ts, "5m", "OUTSIDE_WINDOW")

        day_df = df[df.index.date == last_ts.date()]
        orb = day_df[day_df.index.strftime("%H:%M") < "09:30"]
        if orb.empty:
            return Signal(self.manifest.name, self.manifest.version, symbol, "NO_SIGNAL", last_ts, "5m", "NO_ORB")

        orb_hi = float(orb["High"].max() if "High" in orb else orb["high"].max())
        orb_lo = float(orb["Low"].min() if "Low" in orb else orb["low"].min())
        close_col = "Close" if "Close" in df else "close"
        ema20 = float(df[close_col].ewm(span=20, adjust=False).mean().iloc[-1])
        close_px = float(df[close_col].iloc[-1])

        if close_px > orb_hi and close_px > ema20:
            return Signal(
                self.manifest.name,
                self.manifest.version,
                symbol,
                "BUY",
                last_ts,
                "5m",
                f"ORB_UP ({close_px:.1f} > {orb_hi:.1f}, EMA20 {ema20:.1f})",
                entry=close_px,
                stop_loss=round(close_px * (1 - 0.0035), 2),
                take_profit=round(close_px * (1 + 0.0070), 2),
            )
        if close_px < orb_lo and close_px < ema20:
            return Signal(
                self.manifest.name,
                self.manifest.version,
                symbol,
                "SELL",
                last_ts,
                "5m",
                f"ORB_DN ({close_px:.1f} < {orb_lo:.1f}, EMA20 {ema20:.1f})",
                entry=close_px,
                stop_loss=round(close_px * (1 + 0.0035), 2),
                take_profit=round(close_px * (1 - 0.0070), 2),
            )
        return Signal(self.manifest.name, self.manifest.version, symbol, "NO_SIGNAL", last_ts, "5m", "INSIDE_RANGE")


def create_strategy() -> Strategy:
    return OrbEmaFnoStrategy()
