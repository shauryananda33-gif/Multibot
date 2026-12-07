"""StockMock + OpenAlgo style NSE/BSE Indices Strategy Builder & Tester backed by local Parquet."""
from __future__ import annotations

import glob
import json
import os
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from config import DATA_DIR
from fsm_states import DayPosState, ExitReason, LegRiskState, transition_day_pos, transition_leg_risk
from nse_costs import get_lot_size, nse_futures_cost, nse_options_cost

FNO_DATA_DIR = str(DATA_DIR / "fno")
SAVED_STRATEGIES_PATH = str(DATA_DIR / "builder_strategies.json")

STRIKE_STEP: dict[str, int] = {
    "NIFTY": 50,
    "BANKNIFTY": 100,
    "SENSEX": 100,
}

DEFAULT_SLIPPAGE_PTS: dict[str, float] = {
    "NIFTY": 2.0,
    "BANKNIFTY": 5.0,
    "SENSEX": 5.0,
}

PREBUILT_STRATEGIES: list[dict[str, Any]] = [
    {
        "id": "short_straddle_920",
        "name": "9:20 Short Straddle",
        "kind": "options",
        "description": "Sell ATM CE + ATM PE at 09:20 IST with 25% leg SL, EOD exit 15:15.",
        "entry_time": "09:20",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "SELL", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 25.0, "tp_pct": 0.0},
            {"side": "SELL", "option_type": "PE", "offset": 0, "lots": 1, "sl_pct": 25.0, "tp_pct": 0.0},
        ],
    },
    {
        "id": "short_strangle",
        "name": "Short Strangle (±200)",
        "kind": "options",
        "description": "Sell OTM +200 CE & -200 PE at 09:20 IST with 30% leg SL.",
        "entry_time": "09:20",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "SELL", "option_type": "CE", "offset": 200, "lots": 1, "sl_pct": 30.0, "tp_pct": 0.0},
            {"side": "SELL", "option_type": "PE", "offset": -200, "lots": 1, "sl_pct": 30.0, "tp_pct": 0.0},
        ],
    },
    {
        "id": "iron_condor",
        "name": "Iron Condor (±200 / ±500)",
        "kind": "options",
        "description": "Defined-risk condor: Sell ±200 CE/PE, Buy ±500 wings, 35% SL on short legs.",
        "entry_time": "09:20",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "SELL", "option_type": "CE", "offset": 200, "lots": 1, "sl_pct": 35.0, "tp_pct": 0.0},
            {"side": "SELL", "option_type": "PE", "offset": -200, "lots": 1, "sl_pct": 35.0, "tp_pct": 0.0},
            {"side": "BUY", "option_type": "CE", "offset": 500, "lots": 1, "sl_pct": 0.0, "tp_pct": 0.0},
            {"side": "BUY", "option_type": "PE", "offset": -500, "lots": 1, "sl_pct": 0.0, "tp_pct": 0.0},
        ],
    },
    {
        "id": "bull_call_spread",
        "name": "Bull Call Spread (ATM / +200)",
        "kind": "options",
        "description": "Debit spread: Buy ATM CE + Sell +200 OTM CE at 09:30 IST.",
        "entry_time": "09:30",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.5,
        "legs": [
            {"side": "BUY", "option_type": "CE", "offset": 0, "lots": 1, "sl_pct": 35.0, "tp_pct": 60.0},
            {"side": "SELL", "option_type": "CE", "offset": 200, "lots": 1, "sl_pct": 35.0, "tp_pct": 60.0},
        ],
    },
    {
        "id": "orb_ema_15m",
        "name": "15m ORB + EMA20 (Futures)",
        "kind": "futures",
        "description": "15m Opening Range (09:15-09:30) breakout aligned with EMA20, 0.35% SL / 0.70% TP.",
        "entry_time": "09:30",
        "exit_time": "15:15",
        "expiry_filter": "all",
        "slippage_pct": 0.01,
        "sl_pct": 0.35,
        "tp_pct": 0.70,
        "legs": [
            {"side": "BUY", "option_type": "FUT", "offset": 0, "lots": 1, "sl_pct": 0.35, "tp_pct": 0.70},
        ],
    },
]


def load_saved_strategies() -> list[dict[str, Any]]:
    if not os.path.exists(SAVED_STRATEGIES_PATH):
        return []
    try:
        with open(SAVED_STRATEGIES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_custom_strategy(payload: dict[str, Any]) -> dict[str, Any]:
    os.makedirs(os.path.dirname(SAVED_STRATEGIES_PATH), exist_ok=True)
    items = load_saved_strategies()
    sid = str(payload.get("id") or f"custom_{int(datetime.utcnow().timestamp())}").strip()
    entry = {
        "id": sid,
        "name": str(payload.get("name") or sid),
        "kind": str(payload.get("kind") or "options"),
        "description": str(payload.get("description") or "Custom multi-leg strategy"),
        "entry_time": str(payload.get("entry_time") or "09:20"),
        "exit_time": str(payload.get("exit_time") or "15:15"),
        "expiry_filter": str(payload.get("expiry_filter") or "all"),
        "slippage_pct": float(payload.get("slippage_pct") or 0.5),
        "move_sl_cost": bool(payload.get("move_sl_cost", False)),
        "tsl_pct": float(payload.get("tsl_pct") or 0.0),
        "mtm_sl": float(payload.get("mtm_sl") or 0.0),
        "mtm_tp": float(payload.get("mtm_tp") or 0.0),
        "legs": list(payload.get("legs") or []),
        "custom": True,
    }
    items = [x for x in items if x.get("id") != sid]
    items.append(entry)
    with open(SAVED_STRATEGIES_PATH, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)
    return entry


def get_builder_metadata() -> dict[str, Any]:
    indices = {}
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        p = f"{FNO_DATA_DIR}/index/{sym}.parquet"
        opt_files = sorted(glob.glob(f"{FNO_DATA_DIR}/options/{sym}/*.parquet"))
        if os.path.exists(p):
            df = pd.read_parquet(p, columns=["trading_day"])
            days = df["trading_day"].astype(str)
            indices[sym] = {
                "lot_size": get_lot_size(sym),
                "strike_step": STRIKE_STEP[sym],
                "min_date": str(days.min()),
                "max_date": str(days.max()),
                "option_expiries": len(opt_files),
            }
    return {
        "ok": True,
        "indices": indices,
        "prebuilt": PREBUILT_STRATEGIES,
        "saved": load_saved_strategies(),
    }


def _load_spot(symbol: str, start: str | None, end: str | None) -> pd.DataFrame:
    p = f"{FNO_DATA_DIR}/index/{symbol}.parquet"
    if not os.path.exists(p):
        raise FileNotFoundError(f"Missing spot parquet for {symbol}")
    df = pd.read_parquet(p)
    df["ts"] = pd.to_datetime(df["timestamp"])
    df = df.sort_values("ts")
    df["t"] = df["ts"].dt.strftime("%H:%M")
    df["day"] = df["trading_day"].astype(str)
    # Filter NSE/BSE regular session (drops 09:07-09:14 pre-open ticks)
    df = df[(df["t"] >= "09:15") & (df["t"] <= "15:29")]
    if start:
        df = df[df["day"] >= start]
    if end:
        df = df[df["day"] <= end]
    return df.reset_index(drop=True)


def _compute_metrics(trades_df: pd.DataFrame, capital: float) -> dict[str, Any]:
    if trades_df.empty:
        return {
            "trades": 0, "win_rate_pct": 0.0, "net_pnl_inr": 0.0, "gross_pnl_inr": 0.0,
            "total_costs_inr": 0.0, "return_pct": 0.0, "max_dd_pct": 0.0,
            "profit_factor": 0.0, "expectancy_inr": 0.0, "avg_win_inr": 0.0,
            "avg_loss_inr": 0.0, "max_win_inr": 0.0, "max_loss_inr": 0.0,
        }
    daily = trades_df.groupby("date", sort=True)["net_pnl"].sum()
    eq = capital + daily.cumsum()
    peak = eq.cummax()
    dd = float(((eq - peak) / peak * 100.0).min())
    s = daily
    wins = s[s > 0]
    losses = s[s <= 0]
    gw = float(wins.sum())
    gl = abs(float(losses.sum()))
    pf = round(gw / gl, 2) if gl > 0 else (999.99 if gw > 0 else 0.0)
    return {
        "trades": int(len(trades_df)),
        "days_traded": int(len(daily)),
        "win_rate_pct": round(float(len(wins)) / len(daily) * 100.0, 1),
        "net_pnl_inr": round(float(trades_df["net_pnl"].sum()), 2),
        "gross_pnl_inr": round(float(trades_df["gross_pnl"].sum()), 2),
        "total_costs_inr": round(float(trades_df["costs"].sum()), 2),
        "return_pct": round((float(eq.iloc[-1]) - capital) / capital * 100.0, 2),
        "max_dd_pct": round(dd, 2),
        "profit_factor": pf,
        "expectancy_inr": round(float(s.mean()), 2),
        "avg_win_inr": round(float(wins.mean()), 2) if len(wins) else 0.0,
        "avg_loss_inr": round(float(losses.mean()), 2) if len(losses) else 0.0,
        "max_win_inr": round(float(s.max()), 2),
        "max_loss_inr": round(float(s.min()), 2),
    }


def _build_payoff_preview(legs: list[dict[str, Any]], spot_ref: float, step: int, lot_sz: int) -> list[dict[str, float]]:
    if not legs or spot_ref <= 0:
        return []
    atm = round(spot_ref / step) * step
    # Synthetic entry premium estimate (approx ~0.8% ATM, decaying OTM) so payoff tent renders even before full chain load
    pts = np.linspace(atm - 8 * step, atm + 8 * step, 33)
    out = []
    for s in pts:
        total = 0.0
        for leg in legs:
            otype = str(leg.get("option_type", "CE")).upper()
            side = 1 if str(leg.get("side", "SELL")).upper() == "BUY" else -1
            lots = int(leg.get("lots") or 1)
            offset = int(leg.get("offset") or 0)
            strike = atm + offset
            if otype == "FUT":
                total += side * (s - spot_ref) * lot_sz * lots
            else:
                est_prem = max(15.0, spot_ref * 0.0075 - abs(offset) * 0.35)
                intrinsic = max(0.0, s - strike) if otype == "CE" else max(0.0, strike - s)
                total += side * (intrinsic - est_prem) * lot_sz * lots
        out.append({"spot": round(float(s), 1), "pnl": round(float(total), 2)})
    return out


def run_builder_backtest(cfg: dict[str, Any]) -> dict[str, Any]:
    symbol = str(cfg.get("symbol") or "NIFTY").upper()
    if symbol not in STRIKE_STEP:
        raise ValueError(f"Unsupported index: {symbol}")
    kind = str(cfg.get("kind") or "options").lower()
    start = cfg.get("start") or "2025-01-01"
    end = cfg.get("end") or "2026-07-02"
    entry_time = str(cfg.get("entry_time") or "09:20")
    exit_time = str(cfg.get("exit_time") or "15:15")
    expiry_filter = str(cfg.get("expiry_filter") or "all")
    slippage_pct = float(cfg.get("slippage_pct") if cfg.get("slippage_pct") is not None else 0.5)
    include_costs = bool(cfg.get("include_costs", True))
    capital = float(cfg.get("capital") or 200000.0)
    move_sl_cost = bool(cfg.get("move_sl_cost", False))
    tsl_pct = max(0.0, float(cfg.get("tsl_pct") or 0.0)) / 100.0
    mtm_sl = max(0.0, float(cfg.get("mtm_sl") or 0.0))
    mtm_tp = max(0.0, float(cfg.get("mtm_tp") or 0.0))
    legs = list(cfg.get("legs") or [])

    lot_sz = get_lot_size(symbol)
    step = STRIKE_STEP[symbol]
    spot = _load_spot(symbol, start, end)
    if spot.empty:
        raise ValueError(f"No spot data for {symbol} between {start} and {end}")

    trades: list[dict[str, Any]] = []

    if kind == "futures" or (len(legs) == 1 and str(legs[0].get("option_type", "")).upper() == "FUT"):
        spot["ema20"] = spot["close"].ewm(span=20, adjust=False).mean()
        slip_pts = DEFAULT_SLIPPAGE_PTS[symbol] * (slippage_pct / 0.5 if slippage_pct > 0 else 0.0)
        sl_pct = float(legs[0].get("sl_pct") if legs else cfg.get("sl_pct") or 0.35) / 100.0
        tp_pct = float(legs[0].get("tp_pct") if legs else cfg.get("tp_pct") or 0.70) / 100.0

        for day, d in spot.groupby("day", sort=True):
            orb = d[d["t"] < "09:30"]
            rest = d[(d["t"] >= "09:30") & (d["t"] <= exit_time)]
            if len(orb) < 10 or len(rest) < 15:
                continue
            hi, lo = float(orb["high"].max()), float(orb["low"].min())
            pos, entry, e_time, sl, tp = DayPosState.FLAT, 0.0, "", 0.0, 0.0
            for _, r in rest.iterrows():
                c, h, lo_px, ema, tm = float(r["close"]), float(r["high"]), float(r["low"]), float(r["ema20"]), str(r["t"])
                if pos is DayPosState.FLAT:
                    if c > hi and c > ema:
                        pos = transition_day_pos(pos, DayPosState.LONG)
                        entry, e_time = c + slip_pts, tm
                        sl, tp = entry * (1 - sl_pct), entry * (1 + tp_pct)
                    elif c < lo and c < ema:
                        pos = transition_day_pos(pos, DayPosState.SHORT)
                        entry, e_time = c - slip_pts, tm
                        sl, tp = entry * (1 + sl_pct), entry * (1 - tp_pct)
                elif pos is DayPosState.LONG:
                    if lo_px <= sl or h >= tp:
                        reason = (ExitReason.SL_HIT if lo_px <= sl else ExitReason.TP_HIT).value
                        ex = (sl if reason == ExitReason.SL_HIT.value else tp) - slip_pts
                        gross = (ex - entry) * lot_sz
                        cost = nse_futures_cost(entry * lot_sz, ex * lot_sz) if include_costs else 0.0
                        trades.append({"date": day, "expiry": "FUT", "leg": "FUT", "strike": "-", "side": "BUY", "entry_time": e_time, "exit_time": tm, "entry_px": round(entry, 2), "exit_px": round(ex, 2), "gross_pnl": round(gross, 2), "costs": round(cost, 2), "net_pnl": round(gross - cost, 2), "reason": reason})
                        pos = transition_day_pos(pos, DayPosState.EXITED_DAY); break
                elif pos is DayPosState.SHORT:
                    if h >= sl or lo_px <= tp:
                        reason = (ExitReason.SL_HIT if h >= sl else ExitReason.TP_HIT).value
                        ex = (sl if reason == ExitReason.SL_HIT.value else tp) + slip_pts
                        gross = (entry - ex) * lot_sz
                        cost = nse_futures_cost(ex * lot_sz, entry * lot_sz) if include_costs else 0.0
                        trades.append({"date": day, "expiry": "FUT", "leg": "FUT", "strike": "-", "side": "SELL", "entry_time": e_time, "exit_time": tm, "entry_px": round(entry, 2), "exit_px": round(ex, 2), "gross_pnl": round(gross, 2), "costs": round(cost, 2), "net_pnl": round(gross - cost, 2), "reason": reason})
                        pos = transition_day_pos(pos, DayPosState.EXITED_DAY); break
            if pos in (DayPosState.LONG, DayPosState.SHORT):
                is_long = pos is DayPosState.LONG
                pos = transition_day_pos(pos, DayPosState.EXITED_DAY)
                ex_raw = float(rest.iloc[-1]["close"])
                ex = ex_raw - slip_pts if is_long else ex_raw + slip_pts
                gross = ((ex - entry) if is_long else (entry - ex)) * lot_sz
                cost = (nse_futures_cost(entry * lot_sz, ex * lot_sz) if is_long else nse_futures_cost(ex * lot_sz, entry * lot_sz)) if include_costs else 0.0
                trades.append({"date": day, "expiry": "FUT", "leg": "FUT", "strike": "-", "side": "BUY" if is_long else "SELL", "entry_time": e_time, "exit_time": str(rest.iloc[-1]["t"]), "entry_px": round(entry, 2), "exit_px": round(ex, 2), "gross_pnl": round(gross, 2), "costs": round(cost, 2), "net_pnl": round(gross - cost, 2), "reason": ExitReason.EOD_EXIT.value})
    else:
        # Options multi-leg on local expiry Parquets
        opt_files = sorted(glob.glob(f"{FNO_DATA_DIR}/options/{symbol}/*.parquet"))
        # Pre-compute (expiry_date, filepath, set_of_days) fast via trading_day column only
        exp_index: list[tuple[str, str, set[str]]] = []
        for fp in opt_files:
            ed = os.path.basename(fp).replace(".parquet", "")
            if ed < start:
                continue
            try:
                d_col = pd.read_parquet(fp, columns=["trading_day"])["trading_day"].astype(str)
                exp_index.append((ed, fp, set(d_col.unique())))
            except Exception:
                continue

        spot_by_day = {day: g for day, g in spot.groupby("day", sort=True)}
        slip = slippage_pct / 100.0

        for day, s_day in sorted(spot_by_day.items()):
            sp_entry = s_day[s_day["t"] >= entry_time]
            if sp_entry.empty:
                continue
            spot_px = float(sp_entry.iloc[0]["close"])
            atm = int(round(spot_px / step) * step)

            # Find first expiry >= day that actually contains `day`
            cand = None
            for ed, fp, day_set in exp_index:
                if ed < day or day not in day_set:
                    continue
                dte = (datetime.strptime(ed, "%Y-%m-%d") - datetime.strptime(day, "%Y-%m-%d")).days
                if expiry_filter == "0dte" and dte != 0:
                    continue
                if expiry_filter == "0_2dte" and dte > 2:
                    continue
                cand = (ed, fp)
                break
            if not cand:
                continue
            exp_str, fp = cand

            needed_strikes = sorted({atm + int(leg.get("offset") or 0) for leg in legs})
            odf = pd.read_parquet(fp, filters=[("strike", "in", needed_strikes)])
            if odf.empty:
                continue
            odf["ts"] = pd.to_datetime(odf["timestamp"])
            odf["t"] = odf["ts"].dt.strftime("%H:%M")
            odf["day"] = odf["trading_day"].astype(str)
            day_opt = odf[(odf["day"] == day) & (odf["t"] >= entry_time) & (odf["t"] <= exit_time)]
            if day_opt.empty:
                continue
            # Prepare all valid legs for synchronized bar-by-bar simulation
            active_legs = []
            for leg in legs:
                side = str(leg.get("side", "SELL")).upper()
                otype = str(leg.get("option_type", "CE")).upper()
                offset = int(leg.get("offset") or 0)
                lots = max(1, int(leg.get("lots") or 1))
                sl_pct = float(leg.get("sl_pct") or 0.0) / 100.0
                tp_pct = float(leg.get("tp_pct") or 0.0) / 100.0
                strike = atm + offset
                qty = lot_sz * lots
                l_df = day_opt[(day_opt["strike"] == strike) & (day_opt["option_type"] == otype)].sort_values("ts")
                if len(l_df) < 10 or (l_df["volume"].sum() <= 0):
                    continue
                raw_en = float(l_df.iloc[0]["open"])
                if raw_en <= 0.5:
                    continue
                en_px = raw_en * (1 + slip) if side == "BUY" else raw_en * (1 - slip)
                sl_lvl = (en_px * (1 - sl_pct) if side == "BUY" else en_px * (1 + sl_pct)) if sl_pct > 0 else None
                tp_lvl = (en_px * (1 + tp_pct) if side == "BUY" else en_px * (1 - tp_pct)) if tp_pct > 0 else None
                bars = {str(b["t"]): (float(b["high"]), float(b["low"]), float(b["close"])) for _, b in l_df.iloc[1:].iterrows()}
                active_legs.append({
                    "side": side, "otype": otype, "strike": strike, "qty": qty,
                    "en_px": en_px, "en_tm": str(l_df.iloc[0]["t"]),
                    "sl_lvl": sl_lvl, "tp_lvl": tp_lvl, "best_px": en_px,
                    "state": LegRiskState.ACTIVE, "bars": bars,
                    "last_close": float(l_df.iloc[0]["close"]),
                    "last_tm": str(l_df.iloc[0]["t"]),
                    "ex_px": None, "ex_tm": None, "reason": None, "realized_gross": 0.0,
                })
            if not active_legs:
                continue

            all_times = sorted({tm for lg in active_legs for tm in lg["bars"]})
            realized_day_gross = 0.0
            for tm in all_times:
                any_sl_this_bar = False
                for lg in active_legs:
                    if lg["state"] is LegRiskState.EXITED:
                        continue
                    bar = lg["bars"].get(tm)
                    if not bar:
                        continue
                    hi, lo, cl = bar
                    lg["last_close"], lg["last_tm"] = cl, tm
                    side, sl_lvl, tp_lvl = lg["side"], lg["sl_lvl"], lg["tp_lvl"]

                    if side == "SELL":
                        if sl_lvl is not None and hi >= sl_lvl:
                            r = ExitReason.COST_SL_HIT.value if lg["state"] is LegRiskState.COST_LOCKED else (ExitReason.TSL_HIT.value if lg["state"] is LegRiskState.TRAILING else ExitReason.SL_HIT.value)
                            lg["ex_px"], lg["ex_tm"], lg["reason"] = sl_lvl * (1 + slip), tm, r
                            lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                            lg["realized_gross"] = (lg["en_px"] - lg["ex_px"]) * lg["qty"]
                            realized_day_gross += lg["realized_gross"]
                            any_sl_this_bar = True
                            continue
                        if tp_lvl is not None and lo <= tp_lvl:
                            lg["ex_px"], lg["ex_tm"], lg["reason"] = tp_lvl * (1 + slip), tm, ExitReason.TP_HIT.value
                            lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                            lg["realized_gross"] = (lg["en_px"] - lg["ex_px"]) * lg["qty"]
                            realized_day_gross += lg["realized_gross"]
                            continue
                        if tsl_pct > 0 and lo < lg["best_px"] * (1 - tsl_pct):
                            lg["best_px"] = lo
                            new_sl = lo * (1 + (sl_lvl / lg["en_px"] - 1.0)) if sl_lvl else lo * (1 + tsl_pct)
                            if sl_lvl is None or new_sl < sl_lvl:
                                lg["sl_lvl"] = new_sl
                                if lg["state"] is not LegRiskState.COST_LOCKED:
                                    lg["state"] = transition_leg_risk(lg["state"], LegRiskState.TRAILING)
                    else:
                        if sl_lvl is not None and lo <= sl_lvl:
                            r = ExitReason.COST_SL_HIT.value if lg["state"] is LegRiskState.COST_LOCKED else (ExitReason.TSL_HIT.value if lg["state"] is LegRiskState.TRAILING else ExitReason.SL_HIT.value)
                            lg["ex_px"], lg["ex_tm"], lg["reason"] = sl_lvl * (1 - slip), tm, r
                            lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                            lg["realized_gross"] = (lg["ex_px"] - lg["en_px"]) * lg["qty"]
                            realized_day_gross += lg["realized_gross"]
                            any_sl_this_bar = True
                            continue
                        if tp_lvl is not None and hi >= tp_lvl:
                            lg["ex_px"], lg["ex_tm"], lg["reason"] = tp_lvl * (1 - slip), tm, ExitReason.TP_HIT.value
                            lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                            lg["realized_gross"] = (lg["ex_px"] - lg["en_px"]) * lg["qty"]
                            realized_day_gross += lg["realized_gross"]
                            continue
                        if tsl_pct > 0 and hi > lg["best_px"] * (1 + tsl_pct):
                            lg["best_px"] = hi
                            new_sl = hi * (1 - (1.0 - sl_lvl / lg["en_px"])) if sl_lvl else hi * (1 - tsl_pct)
                            if sl_lvl is None or new_sl > sl_lvl:
                                lg["sl_lvl"] = new_sl
                                if lg["state"] is not LegRiskState.COST_LOCKED:
                                    lg["state"] = transition_leg_risk(lg["state"], LegRiskState.TRAILING)

                # Move SL to Cost on surviving legs when 1 leg hits SL
                if move_sl_cost and any_sl_this_bar:
                    for lg in active_legs:
                        if lg["state"] in (LegRiskState.ACTIVE, LegRiskState.TRAILING):
                            lg["sl_lvl"] = lg["en_px"]
                            lg["state"] = transition_leg_risk(lg["state"], LegRiskState.COST_LOCKED)

                # Combined portfolio MTM Stop-Loss / Target check
                if mtm_sl > 0 or mtm_tp > 0:
                    open_mtm = 0.0
                    has_open = False
                    for lg in active_legs:
                        if lg["state"] is not LegRiskState.EXITED:
                            has_open = True
                            cur_px = lg["last_close"]
                            open_mtm += ((cur_px - lg["en_px"]) if lg["side"] == "BUY" else (lg["en_px"] - cur_px)) * lg["qty"]
                    total_mtm = realized_day_gross + open_mtm
                    if has_open and ((mtm_sl > 0 and total_mtm <= -mtm_sl) or (mtm_tp > 0 and total_mtm >= mtm_tp)):
                        m_reason = ExitReason.MTM_SL.value if (mtm_sl > 0 and total_mtm <= -mtm_sl) else ExitReason.MTM_TP.value
                        for lg in active_legs:
                            if lg["state"] is not LegRiskState.EXITED:
                                lg["ex_px"] = lg["last_close"] * (1 - slip if lg["side"] == "BUY" else 1 + slip)
                                lg["ex_tm"], lg["reason"] = tm, m_reason
                                lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                        break

            # EOD square-off & record all legs
            for lg in active_legs:
                if lg["state"] is not LegRiskState.EXITED:
                    lg["ex_px"] = lg["last_close"] * (1 - slip if lg["side"] == "BUY" else 1 + slip)
                    lg["ex_tm"], lg["reason"] = lg["last_tm"], ExitReason.EOD_EXIT.value
                    lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                en_px, ex_px, qty, side = lg["en_px"], lg["ex_px"], lg["qty"], lg["side"]
                gross = ((ex_px - en_px) if side == "BUY" else (en_px - ex_px)) * qty
                buy_val = (en_px if side == "BUY" else ex_px) * qty
                sell_val = (ex_px if side == "BUY" else en_px) * qty
                cost = nse_options_cost(buy_val, sell_val) if include_costs else 0.0
                trades.append({
                    "date": day, "expiry": exp_str, "leg": f"{lg['strike']} {lg['otype']}",
                    "strike": lg["strike"], "side": side, "entry_time": lg["en_tm"],
                    "exit_time": lg["ex_tm"], "entry_px": round(en_px, 2), "exit_px": round(ex_px, 2),
                    "gross_pnl": round(gross, 2), "costs": round(cost, 2),
                    "net_pnl": round(gross - cost, 2), "reason": lg["reason"],
                })
    tdf = pd.DataFrame(trades)
    metrics = _compute_metrics(tdf, capital)

    equity_curve = []
    weekday_breakdown = []
    monthly_breakdown = []
    if not tdf.empty:
        daily = tdf.groupby("date", sort=True)["net_pnl"].sum().reset_index()
        daily["dt"] = pd.to_datetime(daily["date"])
        daily["equity"] = capital + daily["net_pnl"].cumsum()
        for _, r in daily.iterrows():
            equity_curve.append({"time": int(r["dt"].timestamp()), "equity": round(float(r["equity"]), 2)})

        daily["wd"] = daily["dt"].dt.day_name().str[:3]
        wd_order = ["Mon", "Tue", "Wed", "Thu", "Fri"]
        for wd in wd_order:
            sub = daily[daily["wd"] == wd]["net_pnl"]
            if len(sub):
                weekday_breakdown.append({
                    "label": wd, "days": int(len(sub)),
                    "win_rate_pct": round(float((sub > 0).sum()) / len(sub) * 100.0, 1),
                    "net_pnl": round(float(sub.sum()), 2),
                })

        daily["ym"] = daily["dt"].dt.strftime("%Y-%m")
        for ym, grp in daily.groupby("ym", sort=True):
            sub = grp["net_pnl"]
            monthly_breakdown.append({
                "label": ym, "days": int(len(sub)),
                "win_rate_pct": round(float((sub > 0).sum()) / len(sub) * 100.0, 1),
                "net_pnl": round(float(sub.sum()), 2),
            })

    last_spot = float(spot.iloc[-1]["close"])
    raw_tf = "1m"
    c_src = spot.set_index("ts")[["open", "high", "low", "close"]]
    if len(c_src) > 10000:
        c_src = c_src.resample("5min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        raw_tf = "5m"
    if len(c_src) > 12000:
        c_src = c_src.resample("15min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        raw_tf = "15m"
    spot_candles = [
        {
            "time": int(ts.timestamp()),
            "open": round(float(r["open"]), 2),
            "high": round(float(r["high"]), 2),
            "low": round(float(r["low"]), 2),
            "close": round(float(r["close"]), 2),
        }
        for ts, r in c_src.iterrows()
    ]
    return {
        "ok": True,
        "symbol": symbol,
        "kind": kind,
        "lot_size": lot_sz,
        "period": f"{start} → {end}",
        "metrics": metrics,
        "candles": spot_candles,
        "equity_curve": equity_curve,
        "weekday_breakdown": weekday_breakdown,
        "monthly_breakdown": monthly_breakdown,
        "payoff_preview": _build_payoff_preview(legs, last_spot, step, lot_sz),
        "raw_tf": raw_tf,
        "trades": trades[-2000:],
    }
