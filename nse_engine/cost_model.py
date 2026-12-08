"""Effective-dated NSE/BSE derivatives transaction cost & brokerage model.

Separates configurable brokerage from effective-dated statutory charges
(STT, Exchange Txn, SEBI Fee, Stamp Duty, 18% GST).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from nse_engine.contract_specs import EXCHANGE_FOR_SYMBOL


@dataclass(frozen=True)
class BrokeragePlan:
    broker_name: str = "Default Discount Flat (Assumed)"
    model: str = "flat_per_order"  # "flat_per_order" or "pct_turnover"
    rate: float = 20.0
    is_default_assumption: bool = True

    def compute(self, turnover_buy: float, turnover_sell: float, orders: int = 2) -> float:
        if self.model == "pct_turnover":
            return max(0.0, (turnover_buy + turnover_sell) * float(self.rate))
        return max(0.0, float(orders) * float(self.rate))


def get_statutory_schedule(trade_date: str, exchange: str = "NSE") -> dict[str, Any]:
    """Return effective-dated statutory rates for trade_date (YYYY-MM-DD)."""
    td = (trade_date or "2026-01-01").strip()[:10]
    ex = exchange.strip().upper()

    # STT historical regimes:
    # - Pre-2024-10-01: Options sell 0.0625%, Exercise (buyer) 0.125%, Futures sell 0.0125%
    # - 2024-10-01 .. 2026-03-31: Options sell 0.10%, Exercise (buyer) 0.125%, Futures sell 0.02%
    # - 2026-04-01+: Options sell 0.15%, Exercise (buyer) 0.15%, Futures sell 0.05%
    if td >= "2026-04-01":
        stt_opt_sell = 0.0015
        stt_opt_exercise = 0.0015
        stt_fut_sell = 0.0005
        regime = "FINANCE_ACT_2026_04"
    elif td >= "2024-10-01":
        stt_opt_sell = 0.0010
        stt_opt_exercise = 0.00125
        stt_fut_sell = 0.0002
        regime = "FINANCE_ACT_2024_10"
    else:
        stt_opt_sell = 0.000625
        stt_opt_exercise = 0.00125
        stt_fut_sell = 0.000125
        regime = "PRE_OCT_2024"

    # Exchange transaction charges (NSE vs BSE)
    if ex == "BSE":
        if td >= "2024-10-01":
            exch_opt = 0.000325  # Verified flat Rs 3,250/Cr post SEBI True-to-Label circular
            exch_fee_verified = True
            exch_fee_note = "VERIFIED_BSE_TRUE_TO_LABEL_FLAT_3250_PER_CR"
        else:
            exch_opt = 0.00037  # Pre-Oct 2024 BSE used monthly broker turnover slabs (Rs 500-4950/Cr)
            exch_fee_verified = False
            exch_fee_note = "UNVERIFIED_SLAB_APPROXIMATION: pre-Oct 2024 BSE used broker monthly turnover slabs"
        exch_fut = 0.0000173 if td >= "2024-10-01" else 0.0000188
    else:
        exch_opt = 0.0003503 if td >= "2024-10-01" else 0.000495
        exch_fee_verified = True
        exch_fee_note = "VERIFIED_NSE_PREMIUM_TURNOVER_RATE"
        exch_fut = 0.0000173 if td >= "2024-10-01" else 0.0000188

    return {
        "regime": regime,
        "exchange": ex,
        "trade_date": td,
        "stt_opt_sell": stt_opt_sell,
        "stt_opt_exercise": stt_opt_exercise,
        "stt_fut_sell": stt_fut_sell,
        "exch_opt": exch_opt,
        "exch_fut": exch_fut,
        "exch_fee_verified": exch_fee_verified,
        "exch_fee_note": exch_fee_note,
        "sebi_fee": 0.000001,  # Rs 10 / crore
        "stamp_opt_buy": 0.00003,
        "stamp_fut_buy": 0.00002,
        "gst_rate": 0.18,
    }


def calculate_options_costs(
    turnover_buy: float,
    turnover_sell: float,
    *,
    trade_date: str = "2026-01-01",
    symbol: str = "NIFTY",
    orders: int = 2,
    is_expiry_exercise: bool = False,
    settlement_value_turnover: float = 0.0,
    brokerage_plan: BrokeragePlan | None = None,
) -> dict[str, Any]:
    plan = brokerage_plan or BrokeragePlan()
    ex = EXCHANGE_FOR_SYMBOL.get(symbol.strip().upper(), "NSE")
    sched = get_statutory_schedule(trade_date, ex)

    tb = max(0.0, float(turnover_buy))
    ts = max(0.0, float(turnover_sell))
    tot = tb + ts

    brokerage = plan.compute(tb, ts, orders=orders)
    if is_expiry_exercise and settlement_value_turnover > 0:
        stt = float(settlement_value_turnover) * sched["stt_opt_exercise"]
    else:
        stt = ts * sched["stt_opt_sell"]
    exch = tot * sched["exch_opt"]
    sebi = tot * sched["sebi_fee"]
    stamp = tb * sched["stamp_opt_buy"]
    gst = (brokerage + exch + sebi) * sched["gst_rate"]
    statutory = stt + exch + sebi + stamp + gst
    total = brokerage + statutory

    return {
        "brokerage": round(brokerage, 2),
        "stt": round(stt, 2),
        "exchange_txn": round(exch, 2),
        "sebi_fee": round(sebi, 2),
        "stamp_duty": round(stamp, 2),
        "gst": round(gst, 2),
        "total_statutory": round(statutory, 2),
        "total_cost": round(total, 2),
        "regime": sched["regime"],
        "exchange": ex,
        "exch_fee_verified": sched["exch_fee_verified"],
        "exch_fee_note": sched["exch_fee_note"],
        "brokerage_plan": asdict(plan),
    }


def calculate_futures_costs(
    turnover_buy: float,
    turnover_sell: float,
    *,
    trade_date: str = "2026-01-01",
    symbol: str = "NIFTY",
    orders: int = 2,
    brokerage_plan: BrokeragePlan | None = None,
) -> dict[str, Any]:
    plan = brokerage_plan or BrokeragePlan()
    ex = EXCHANGE_FOR_SYMBOL.get(symbol.strip().upper(), "NSE")
    sched = get_statutory_schedule(trade_date, ex)

    tb = max(0.0, float(turnover_buy))
    ts = max(0.0, float(turnover_sell))
    tot = tb + ts

    brokerage = plan.compute(tb, ts, orders=orders)
    stt = ts * sched["stt_fut_sell"]
    exch = tot * sched["exch_fut"]
    sebi = tot * sched["sebi_fee"]
    stamp = tb * sched["stamp_fut_buy"]
    gst = (brokerage + exch + sebi) * sched["gst_rate"]
    statutory = stt + exch + sebi + stamp + gst
    total = brokerage + statutory

    return {
        "brokerage": round(brokerage, 2),
        "stt": round(stt, 2),
        "exchange_txn": round(exch, 2),
        "sebi_fee": round(sebi, 2),
        "stamp_duty": round(stamp, 2),
        "gst": round(gst, 2),
        "total_statutory": round(statutory, 2),
        "total_cost": round(total, 2),
        "regime": sched["regime"],
        "exchange": ex,
        "exch_fee_verified": sched["exch_fee_verified"],
        "exch_fee_note": sched["exch_fee_note"],
        "brokerage_plan": asdict(plan),
    }
