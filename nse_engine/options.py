"""Atomic, streaming NSE/BSE historical options backtester.

Streams one (expiry, trading_day) Parquet chunk at a time via DuckDB.
Enforces:
- Next-bar open fills (signal at t, fill at t+1 open + slippage)
- Worst-case SL-before-TP intrabar tie-break
- Atomic multi-leg entry (rejects incomplete/unsynced structures)
- Contract-aware lot sizes & effective-dated cost breakdown
- Underlying index European expiry settlement (never final option candle)
- 3-state MISSING/ZERO/POSITIVE OI & volume reporting
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from fsm_states import ExitReason, LegRiskState, transition_leg_risk
from nse_data.catalog import (
    DATASET_PROVENANCE,
    SETTLEMENT_FALLBACK_NOTE,
    SETTLEMENT_IS_PROXY,
    SETTLEMENT_PROXY_NOTE,
    SETTLEMENT_RULE,
    list_option_contracts,
    load_day_option_bars,
    load_spot_bars,
)
from nse_engine.contract_specs import STRIKE_STEP, get_contract_lot_size
from nse_engine.cost_model import BrokeragePlan, calculate_options_costs
from nse_engine.execution import classify_liquidity, estimate_bs_iv_delta, evaluate_intrabar_exit
from nse_engine.margin import MARGIN_MODEL_DISCLAIMER, estimate_portfolio_margin
from nse_engine.settlement import settle_option_at_expiry

_STATE_KEY = {"MISSING": "missing", "ZERO": "zero", "POSITIVE": "pos"}


def _compute_metrics(trades: list[dict[str, Any]], settlements: list[dict[str, Any]], capital: float) -> dict[str, Any]:
    """Compute metrics with explicit trade-level and day-level conventions.

    ``wins``/``losses``/``win_rate``/``expectancy_inr``/``avg_win_inr``/
    ``avg_loss_inr``/``profit_factor`` are **per closed record** (trade or settled leg).
    ``day_*`` keys are the **per trading day** view used by the drawdown and breakdown
    sections. The two conventions are reported separately and never mixed.
    """
    ok_settlements = [s for s in settlements if s.get("ok")]
    combined = trades + ok_settlements
    all_pnls = [float(t["net_pnl"]) for t in combined]
    settlement_failures = sum(1 for s in settlements if not s.get("ok"))
    base_counts = {
        "settled_legs": len(ok_settlements),
        "settlement_failures": settlement_failures,
    }
    if not all_pnls:
        return {
            "total_trades": 0, "trades": 0, "days_traded": 0, "settlement_events": len(settlements),
            **base_counts,
            "wins": 0, "losses": 0, "win_rate": 0.0, "win_rate_pct": 0.0, "trade_win_rate_pct": 0.0,
            "day_win_rate_pct": 0.0,
            "net_pnl": 0.0, "net_pnl_inr": 0.0, "gross_pnl": 0.0,
            "total_costs": 0.0, "total_costs_inr": 0.0,
            "roi_pct": 0.0, "return_pct": 0.0,
            "max_drawdown": 0.0, "max_dd_pct": 0.0, "profit_factor": 0.0,
            "expectancy_inr": 0.0, "avg_win_inr": 0.0, "avg_loss_inr": 0.0,
            "expectancy_per_day_inr": 0.0, "avg_day_win_inr": 0.0, "avg_day_loss_inr": 0.0,
        }
    by_day: dict[str, float] = defaultdict(float)
    for rec in combined:
        by_day[str(rec.get("date", ""))] += float(rec["net_pnl"])
    day_pnls = list(by_day.values())
    day_wins = [p for p in day_pnls if p > 0]
    day_losses = [p for p in day_pnls if p <= 0]
    wins = sum(1 for p in all_pnls if p > 0)
    losses = sum(1 for p in all_pnls if p <= 0)
    gross = sum(float(t["gross_pnl"]) for t in combined)
    costs = sum(float(t["costs"]) for t in combined)
    net = sum(all_pnls)
    eq, peak, max_dd = capital, capital, 0.0
    for p in day_pnls:
        eq += p
        if eq > peak:
            peak = eq
        max_dd = max(max_dd, peak - eq)
    gp = sum(p for p in all_pnls if p > 0)
    gl = abs(sum(p for p in all_pnls if p < 0))
    trade_wr = round(wins / max(1, len(all_pnls)) * 100, 1)
    day_wr = round(len(day_wins) / max(1, len(day_pnls)) * 100, 1)
    roi = round(net / max(1.0, capital) * 100, 2)
    return {
        "total_trades": len(trades),
        "trades": len(trades),
        "days_traded": len(day_pnls),
        "settlement_events": len(settlements),
        **base_counts,
        "wins": wins,
        "losses": losses,
        "win_rate": trade_wr,
        "win_rate_pct": trade_wr,
        "trade_win_rate_pct": trade_wr,
        "day_win_rate_pct": day_wr,
        "gross_pnl": round(gross, 2),
        "total_costs": round(costs, 2),
        "total_costs_inr": round(costs, 2),
        "net_pnl": round(net, 2),
        "net_pnl_inr": round(net, 2),
        "roi_pct": roi,
        "return_pct": roi,
        "max_drawdown": round(max_dd, 2),
        "max_dd_pct": round(max_dd / max(1.0, capital) * 100, 2),
        "profit_factor": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
        "expectancy_inr": round(net / max(1, len(all_pnls)), 2),
        "avg_win_inr": round(gp / wins, 2) if wins else 0.0,
        "avg_loss_inr": round(sum(p for p in all_pnls if p <= 0) / losses, 2) if losses else 0.0,
        "expectancy_per_day_inr": round(net / max(1, len(day_pnls)), 2),
        "avg_day_win_inr": round(sum(day_wins) / len(day_wins), 2) if day_wins else 0.0,
        "avg_day_loss_inr": round(sum(day_losses) / len(day_losses), 2) if day_losses else 0.0,
    }


def _breakdowns(combined: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_day: dict[str, float] = defaultdict(float)
    for rec in combined:
        by_day[str(rec.get("date", ""))] += float(rec["net_pnl"])
    wd_map: dict[int, list[float]] = defaultdict(list)
    mo_map: dict[str, list[float]] = defaultdict(list)
    for d, pnl in by_day.items():
        if len(d) == 10:
            wd_map[datetime.fromisoformat(d).weekday()].append(pnl)
            mo_map[d[:7]].append(pnl)
    wd_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    wd_out = [
        {
            "label": wd_names[k],
            "days": len(v),
            "win_rate_pct": round(sum(1 for x in v if x > 0) / len(v) * 100, 1),
            "net_pnl": round(sum(v), 2),
        }
        for k, v in sorted(wd_map.items())
    ]
    mo_out = [
        {
            "label": k,
            "days": len(v),
            "win_rate_pct": round(sum(1 for x in v if x > 0) / len(v) * 100, 1),
            "net_pnl": round(sum(v), 2),
        }
        for k, v in sorted(mo_map.items())
    ]
    return wd_out, mo_out


def _select_expiry(expiries: list[dict[str, Any]], day: str, expiry_filter: str) -> dict[str, Any] | None:
    cands = [e for e in expiries if e["expiry"] >= day and e["min_day"] <= day <= e["max_day"]]
    if not cands:
        return None
    cands.sort(key=lambda e: e["expiry"])
    if expiry_filter == "0dte":
        return next((e for e in cands if e["expiry"] == day), None)
    if expiry_filter == "monthly":
        # Last expiry of the trade day's YYYY-MM; otherwise the last expiry of the
        # next month that actually has data. Never the arbitrary farthest expiry.
        ym = day[:7]
        m_cands = [e for e in cands if e["expiry"][:7] == ym]
        if m_cands:
            return m_cands[-1]
        later = [e for e in cands if e["expiry"][:7] > ym]
        if later:
            nxt_ym = later[0]["expiry"][:7]
            return [e for e in later if e["expiry"][:7] == nxt_ym][-1]
        return cands[-1]
    return cands[0]  # weekly / nearest


def run_options_backtest(
    cfg: dict[str, Any],
    *,
    fno_dir: str | None = None,
    catalog_path: str | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    symbol = str(cfg.get("symbol") or "NIFTY").strip().upper()
    if symbol not in STRIKE_STEP:
        raise ValueError(f"Unsupported index: {symbol}")
    start = str(cfg.get("start") or "2025-01-01")[:10]
    end = str(cfg.get("end") or "2026-07-02")[:10]
    entry_time = str(cfg.get("entry_time") or "09:20")[:5]
    exit_time = str(cfg.get("exit_time") or "15:15")[:5]
    expiry_filter = str(cfg.get("expiry_filter") or "all").lower()
    slippage_pct = max(0.0, float(cfg.get("slippage_pct") if cfg.get("slippage_pct") is not None else 0.5)) / 100.0
    include_costs = bool(cfg.get("include_costs", True))
    capital = float(cfg.get("capital") or 200000.0)
    move_sl_cost = bool(cfg.get("move_sl_cost", False))
    tsl_pct = max(0.0, float(cfg.get("tsl_pct") or 0.0)) / 100.0
    mtm_sl = max(0.0, float(cfg.get("mtm_sl") or 0.0))
    mtm_tp = max(0.0, float(cfg.get("mtm_tp") or 0.0))
    legs = list(cfg.get("legs") or [])
    if not legs:
        raise ValueError("At least one option leg is required.")

    brokerage_rate = float(cfg.get("brokerage_per_order") if cfg.get("brokerage_per_order") is not None else 20.0)
    brokerage_plan = BrokeragePlan(
        broker_name=str(cfg.get("broker_name") or "Default Discount Flat (Assumed)"),
        model=str(cfg.get("brokerage_model") or "flat_per_order"),
        rate=brokerage_rate,
        is_default_assumption=(cfg.get("brokerage_per_order") is None),
    )

    spot_bars = load_spot_bars(symbol, start, end, fno_dir=fno_dir)
    if not spot_bars:
        raise ValueError(f"No spot data for {symbol} between {start} and {end}")

    spot_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in spot_bars:
        spot_by_day[b["day"]].append(b)

    expiries = list_option_contracts(symbol, fno_dir=fno_dir, catalog_path=catalog_path)["expiries"]
    step = STRIKE_STEP[symbol]

    trades: list[dict[str, Any]] = []
    settlements: list[dict[str, Any]] = []
    rejected_structures: list[dict[str, Any]] = []
    unsettled_legs: list[dict[str, Any]] = []
    liq_stats = {"vol_missing": 0, "vol_zero": 0, "vol_pos": 0, "oi_missing": 0, "oi_zero": 0, "oi_pos": 0}
    days_sorted = sorted(spot_by_day.keys())
    realized_equity = capital
    peak_margin_used = 0.0
    margin_rejections = 0

    for idx_day, day in enumerate(days_sorted):
        if progress_cb and idx_day % 10 == 0:
            progress_cb(idx_day, len(days_sorted))

        day_spot = spot_by_day[day]
        # Next-bar execution: signal evaluated at entry_time -> fill at next bar open
        sig_idx = next((i for i, b in enumerate(day_spot) if b["hm"] >= entry_time), None)
        if sig_idx is None or sig_idx + 1 >= len(day_spot):
            continue
        fill_bar = day_spot[sig_idx + 1]
        if fill_bar["hm"] > exit_time:
            continue

        exp_info = _select_expiry(expiries, day, expiry_filter)
        if exp_info is None:
            rejected_structures.append({"date": day, "reason": "NO_MATCHING_EXPIRY"})
            continue

        expiry = exp_info["expiry"]
        lot_sz, lot_spec = get_contract_lot_size(symbol, expiry, day)
        spot_signal_close = float(day_spot[sig_idx]["close"])
        atm = int(round(spot_signal_close / step) * step)

        needed_strikes = sorted({atm + int(lg.get("offset") or 0) for lg in legs})
        day_opt = load_day_option_bars(symbol, expiry, day, strikes=needed_strikes, fno_dir=fno_dir)
        by_key: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
        for ob in day_opt:
            by_key[(ob["strike"], ob["option_type"])].append(ob)

        # Atomic multi-leg validation at fill_bar["hm"] (t+1)
        fill_hm = fill_bar["hm"]
        candidate_legs: list[dict[str, Any]] = []
        reject_reason = None

        for lg in legs:
            side = str(lg.get("side") or "SELL").upper()
            otype = str(lg.get("option_type") or "CE").upper()
            offset = int(lg.get("offset") or 0)
            lots = max(1, int(lg.get("lots") or 1))
            sl_pct = float(lg.get("sl_pct") or 0.0) / 100.0
            tp_pct = float(lg.get("tp_pct") or 0.0) / 100.0
            strike = atm + offset
            series = by_key.get((strike, otype), [])
            # Find exact synchronized entry bar at fill_hm (or immediate next bar <= exit_time)
            entry_pos = next((i for i, ob in enumerate(series) if ob["hm"] == fill_hm), None)
            if entry_pos is None or entry_pos + 1 >= len(series):
                reject_reason = f"REJECTED_MISSING_LEG:{strike}{otype}"
                break
            eb = series[entry_pos]
            liq = classify_liquidity(eb["volume"], eb["open_interest"])
            liq_stats[f"vol_{_STATE_KEY[liq['volume_state']]}"] += 1
            liq_stats[f"oi_{_STATE_KEY[liq['oi_state']]}"] += 1

            raw_en = float(eb["open"])
            if raw_en <= 0.5:
                reject_reason = f"REJECTED_ILLIQUID_PRICE:{strike}{otype}"
                break

            en_px = raw_en * (1.0 + slippage_pct) if side == "BUY" else raw_en * (1.0 - slippage_pct)
            sl_lvl = (en_px * (1.0 - sl_pct) if side == "BUY" else en_px * (1.0 + sl_pct)) if sl_pct > 0 else None
            tp_lvl = (en_px * (1.0 + tp_pct) if side == "BUY" else en_px * (1.0 - tp_pct)) if tp_pct > 0 else None

            dte_days = max(1, (datetime.fromisoformat(expiry) - datetime.fromisoformat(day)).days)
            est_greeks = estimate_bs_iv_delta(
                option_px=raw_en, spot_px=float(fill_bar["open"]),
                strike=strike, t_years=dte_days / 365.0, option_type=otype,
            )

            bars_after = {b["hm"]: b for b in series[entry_pos + 1:] if b["hm"] <= exit_time}
            candidate_legs.append({
                "side": side, "otype": otype, "strike": strike, "qty": lot_sz * lots,
                "lot_spec": lot_spec, "en_px": en_px, "en_tm": eb["hm"],
                "sl_lvl": sl_lvl, "tp_lvl": tp_lvl, "best_px": en_px,
                "state": LegRiskState.ACTIVE, "bars": bars_after,
                "last_close": float(eb["close"]), "last_tm": eb["hm"],
                "ex_px": None, "ex_tm": None, "reason": None,
                "est_greeks": est_greeks, "liquidity": liq,
            })

        if reject_reason or len(candidate_legs) != len(legs):
            rejected_structures.append({"date": day, "expiry": expiry, "reason": reject_reason or "REJECTED_INCOMPLETE_STRUCTURE"})
            continue

        margin_info = estimate_portfolio_margin(candidate_legs, spot_px=float(fill_bar["open"]), symbol=symbol)
        req_margin = float(margin_info["required_margin"])
        if req_margin > realized_equity:
            margin_rejections += 1
            rejected_structures.append({
                "date": day,
                "expiry": expiry,
                "reason": "REJECTED_INSUFFICIENT_MARGIN",
                "required_margin": req_margin,
                "available_capital": round(realized_equity, 2),
            })
            continue
        peak_margin_used = max(peak_margin_used, req_margin)

        all_times = sorted({tm for lg in candidate_legs for tm in lg["bars"]})
        for tm in all_times:
            any_sl = False
            for lg in candidate_legs:
                if lg["state"] is LegRiskState.EXITED:
                    continue
                bar = lg["bars"].get(tm)
                if not bar:
                    continue
                lg["last_close"] = float(bar["close"])
                lg["last_tm"] = tm

                if tsl_pct > 0:
                    if lg["side"] == "BUY":
                        lg["best_px"] = max(lg["best_px"], float(bar["high"]))
                        tsl_lvl = lg["best_px"] * (1.0 - tsl_pct)
                        lg["sl_lvl"] = max(lg["sl_lvl"] or 0.0, tsl_lvl)
                    else:
                        lg["best_px"] = min(lg["best_px"], float(bar["low"]))
                        tsl_lvl = lg["best_px"] * (1.0 + tsl_pct)
                        lg["sl_lvl"] = min(lg["sl_lvl"], tsl_lvl) if lg["sl_lvl"] else tsl_lvl

                hit_reason, hit_px = evaluate_intrabar_exit(
                    side=lg["side"], bar_high=float(bar["high"]), bar_low=float(bar["low"]),
                    sl_lvl=lg["sl_lvl"], tp_lvl=lg["tp_lvl"],
                )
                if hit_reason is not None and hit_px is not None:
                    ex_px = hit_px * (1.0 - slippage_pct) if lg["side"] == "BUY" else hit_px * (1.0 + slippage_pct)
                    lg["ex_px"], lg["ex_tm"], lg["reason"] = ex_px, tm, hit_reason
                    lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                    if hit_reason == ExitReason.SL_HIT.value:
                        any_sl = True

            if move_sl_cost and any_sl:
                for lg in candidate_legs:
                    if lg["state"] is LegRiskState.ACTIVE and lg["sl_lvl"] is not None:
                        lg["sl_lvl"] = max(lg["sl_lvl"], lg["en_px"]) if lg["side"] == "BUY" else min(lg["sl_lvl"], lg["en_px"])

            if mtm_sl > 0 or mtm_tp > 0:
                tot_mtm = 0.0
                for lg in candidate_legs:
                    cur = lg["ex_px"] if lg["state"] is LegRiskState.EXITED else lg["last_close"]
                    tot_mtm += ((cur - lg["en_px"]) if lg["side"] == "BUY" else (lg["en_px"] - cur)) * lg["qty"]
                if (mtm_sl > 0 and tot_mtm <= -mtm_sl) or (mtm_tp > 0 and tot_mtm >= mtm_tp):
                    mtm_reason = ExitReason.MTM_SL.value if (mtm_sl > 0 and tot_mtm <= -mtm_sl) else ExitReason.MTM_TP.value
                    for lg in candidate_legs:
                        if lg["state"] is LegRiskState.ACTIVE:
                            px = lg["last_close"] * (1.0 - slippage_pct) if lg["side"] == "BUY" else lg["last_close"] * (1.0 + slippage_pct)
                            lg["ex_px"], lg["ex_tm"], lg["reason"] = px, tm, mtm_reason
                            lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)
                    break

            if all(lg["state"] is LegRiskState.EXITED for lg in candidate_legs):
                break

        for lg in candidate_legs:
            if lg["state"] is LegRiskState.ACTIVE:
                # On expiry day with exit_time >= 15:25, settle via official underlying index close!
                if day == expiry and exit_time >= "15:25":
                    settle_rec = settle_option_at_expiry(
                        symbol=symbol, expiry_date=expiry, strike=lg["strike"], option_type=lg["otype"],
                        side=lg["side"], entry_px=lg["en_px"], qty=lg["qty"],
                        brokerage_plan=brokerage_plan if include_costs else BrokeragePlan(rate=0.0, is_default_assumption=False),
                        fno_dir=fno_dir,
                    )
                    settle_rec["date"] = day
                    settle_rec["margin_required"] = req_margin
                    if settle_rec.get("ok"):
                        realized_equity += float(settle_rec["net_pnl"])
                    else:
                        # Never fabricate a settlement price or silently drop the leg.
                        unsettled_legs.append({
                            "date": day,
                            "expiry": expiry,
                            "leg": f"{lg['strike']}{lg['otype']}",
                            "side": lg["side"],
                            "qty": lg["qty"],
                            "entry_px": round(lg["en_px"], 2),
                            "reason": settle_rec.get("reason") or settle_rec.get("status"),
                        })
                        rejected_structures.append({
                            "date": day,
                            "expiry": expiry,
                            "reason": f"SETTLEMENT_VALUE_UNAVAILABLE:{lg['strike']}{lg['otype']}",
                            "settlement_reason": settle_rec.get("reason"),
                            "settlement_rule": settle_rec.get("settlement_rule"),
                        })
                    settlements.append(settle_rec)
                    continue
                px = lg["last_close"] * (1.0 - slippage_pct) if lg["side"] == "BUY" else lg["last_close"] * (1.0 + slippage_pct)
                lg["ex_px"], lg["ex_tm"], lg["reason"] = px, lg["last_tm"], ExitReason.EOD_EXIT.value
                lg["state"] = transition_leg_risk(lg["state"], LegRiskState.EXITED)

            ex_px = float(lg["ex_px"])
            gross = ((ex_px - lg["en_px"]) if lg["side"] == "BUY" else (lg["en_px"] - ex_px)) * lg["qty"]
            tb = lg["en_px"] * lg["qty"] if lg["side"] == "BUY" else ex_px * lg["qty"]
            ts = ex_px * lg["qty"] if lg["side"] == "BUY" else lg["en_px"] * lg["qty"]
            cb = calculate_options_costs(
                tb, ts, trade_date=day, symbol=symbol, orders=2,
                brokerage_plan=brokerage_plan,
            ) if include_costs else {"total_cost": 0.0, "brokerage": 0.0, "total_statutory": 0.0}
            net_tr = round(gross - cb["total_cost"], 2)
            realized_equity += net_tr
            trades.append({
                "date": day,
                "expiry": expiry,
                "leg": f"{lg['strike']}{lg['otype']}",
                "strike": lg["strike"],
                "option_type": lg["otype"],
                "side": lg["side"],
                "qty": lg["qty"],
                "lot_size": lg["lot_spec"]["lot_size"],
                "lot_circular": lg["lot_spec"]["circular"],
                "entry_time": lg["en_tm"],
                "exit_time": lg["ex_tm"],
                "entry_px": round(lg["en_px"], 2),
                "exit_px": round(ex_px, 2),
                "gross_pnl": round(gross, 2),
                "costs": cb["total_cost"],
                "cost_breakdown": cb,
                "net_pnl": net_tr,
                "reason": lg["reason"],
                "margin_required": req_margin,
                "estimated_iv": lg["est_greeks"]["estimated_iv"],
                "estimated_delta": lg["est_greeks"]["estimated_delta"],
                "liquidity": lg["liquidity"],
            })

    if progress_cb:
        progress_cb(len(days_sorted), len(days_sorted))

    metrics = _compute_metrics(trades, settlements, capital)
    combined = trades + [s for s in settlements if s.get("ok")]
    wd_breakdown, mo_breakdown = _breakdowns(combined)
    trade_net = round(sum(float(t["net_pnl"]) for t in trades), 2)
    settle_net = round(sum(float(s["net_pnl"]) for s in settlements if s.get("ok")), 2)
    combined_net = round(trade_net + settle_net, 2)
    capital_delta = round(realized_equity - capital, 2)
    reconciliation = {
        "trade_net_pnl": trade_net,
        "settlement_net_pnl": settle_net,
        "combined_net_pnl": combined_net,
        "metrics_net_pnl": metrics["net_pnl"],
        "capital_delta": capital_delta,
        "unsettled_legs": len(unsettled_legs),
        "reconciles": (
            abs(combined_net - capital_delta) < 0.01
            and abs(combined_net - float(metrics["net_pnl"])) < 0.01
        ),
    }
    eq_curve = [{"time": start, "equity": round(capital, 2)}]
    running = capital
    for rec in sorted(combined, key=lambda x: str(x.get("date", ""))):
        running += float(rec["net_pnl"])
        eq_curve.append({"time": str(rec.get("date")), "equity": round(running, 2)})

    return {
        "ok": True,
        "symbol": symbol,
        "kind": "options",
        "period": f"{start} -> {end}",
        "metrics": metrics,
        "trades": trades,
        "settlements": settlements,
        "unsettled_legs": unsettled_legs,
        "reconciliation": reconciliation,
        "settlement_disclosure": {
            "settlement_rule": SETTLEMENT_RULE,
            "is_proxy": SETTLEMENT_IS_PROXY,
            "official_exchange_settlement_available": False,
            "note": SETTLEMENT_PROXY_NOTE,
            "fallback_note": SETTLEMENT_FALLBACK_NOTE,
            "settled_legs": metrics["settled_legs"],
            "settlement_failures": metrics["settlement_failures"],
            "fallback_legs": sum(
                1 for s in settlements if s.get("ok") and s.get("settlement_fallback_used")
            ),
            "override_parameter": "underlying_settle_override",
        },
        "rejected_structures": rejected_structures,
        "weekday_breakdown": wd_breakdown,
        "monthly_breakdown": mo_breakdown,
        "equity_curve": eq_curve,
        "provenance": dict(DATASET_PROVENANCE),
        "coverage_report": {
            "requested_start": start,
            "requested_end": end,
            "spot_days_covered": len(days_sorted),
            "rejected_structure_count": len(rejected_structures),
            "unsettled_leg_count": len(unsettled_legs),
            "dataset_note": "Historical dataset ends Jul/Aug 2026 (non-current); sparse far-OTM strikes may trigger atomic rejections.",
        },
        "data_quality_and_liquidity": {
            "entry_leg_liquidity_counts": liq_stats,
            "spot_volume_filter_applied": False,
            "note": "Index spot carries 0 volume; 3-state MISSING/ZERO/POSITIVE recorded per option leg.",
        },
        "margin_summary": {
            "starting_capital": round(capital, 2),
            "ending_available_capital": round(realized_equity, 2),
            "peak_margin_used": round(peak_margin_used, 2),
            "margin_rejections": margin_rejections,
            "settlement_failures": metrics["settlement_failures"],
            "margin_release_semantics": (
                "MARGIN_CHECKED_ONCE_AT_ENTRY_AND_RELEASED_ON_FULL_POSITION_CLOSE: no mid-day "
                "re-margin, no partial-leg margin release, no historical SPAN parameter files."
            ),
            "is_approximation": True,
            "margin_model": "APPROXIMATE_SPAN_EXPOSURE_NO_HISTORICAL_SPAN_DATA",
            "disclaimer": MARGIN_MODEL_DISCLAIMER,
        },
        "candles": [
            {"time": b["ts"], "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"]}
            for b in spot_bars[-1500:]
        ],
    }
