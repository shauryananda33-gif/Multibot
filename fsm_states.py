"""Explicit Finite State Machines (FSMs) and transition guards for MULTIBOT2."""
from __future__ import annotations

from enum import Enum


class DayPosState(str, Enum):
    FLAT = "FLAT"
    LONG = "LONG"
    SHORT = "SHORT"
    EXITED_DAY = "EXITED_DAY"


_DAY_POS_TRANSITIONS: dict[DayPosState, frozenset[DayPosState]] = {
    DayPosState.FLAT: frozenset({DayPosState.LONG, DayPosState.SHORT}),
    DayPosState.LONG: frozenset({DayPosState.EXITED_DAY}),
    DayPosState.SHORT: frozenset({DayPosState.EXITED_DAY}),
    DayPosState.EXITED_DAY: frozenset(),
}


def transition_day_pos(current: DayPosState, target: DayPosState) -> DayPosState:
    """Enforce legal intraday position transitions."""
    if target not in _DAY_POS_TRANSITIONS[current]:
        raise ValueError(f"Illegal DayPosState transition: {current.value} -> {target.value}")
    return target


class LegRiskState(str, Enum):
    ACTIVE = "ACTIVE"
    TRAILING = "TRAILING"
    COST_LOCKED = "COST_LOCKED"
    EXITED = "EXITED"


_LEG_RISK_TRANSITIONS: dict[LegRiskState, frozenset[LegRiskState]] = {
    LegRiskState.ACTIVE: frozenset({LegRiskState.TRAILING, LegRiskState.COST_LOCKED, LegRiskState.EXITED}),
    LegRiskState.TRAILING: frozenset({LegRiskState.TRAILING, LegRiskState.COST_LOCKED, LegRiskState.EXITED}),
    LegRiskState.COST_LOCKED: frozenset({LegRiskState.COST_LOCKED, LegRiskState.EXITED}),
    LegRiskState.EXITED: frozenset(),
}


def transition_leg_risk(current: LegRiskState, target: LegRiskState) -> LegRiskState:
    """Enforce legal option leg risk-management transitions."""
    if target not in _LEG_RISK_TRANSITIONS[current]:
        raise ValueError(f"Illegal LegRiskState transition: {current.value} -> {target.value}")
    return target


class TradeStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


_TRADE_TRANSITIONS: dict[TradeStatus, frozenset[TradeStatus]] = {
    TradeStatus.OPEN: frozenset({TradeStatus.CLOSED}),
    TradeStatus.CLOSED: frozenset(),
}


def transition_trade_status(current: str | TradeStatus, target: TradeStatus) -> TradeStatus:
    """Enforce legal trade status transitions."""
    cur = current if isinstance(current, TradeStatus) else TradeStatus(str(current).upper())
    if target not in _TRADE_TRANSITIONS[cur]:
        raise ValueError(f"Illegal TradeStatus transition: {cur.value} -> {target.value}")
    return target


class ExitReason(str, Enum):
    SL_HIT = "SL_HIT"
    TSL_HIT = "TSL_HIT"
    COST_SL_HIT = "COST_SL_HIT"
    TP_HIT = "TP_HIT"
    MTM_SL = "MTM_SL"
    MTM_TP = "MTM_TP"
    EOD_EXIT = "EOD_EXIT"
    STOP_LOSS = "STOP_LOSS"
    TAKE_PROFIT = "TAKE_PROFIT"
    STOP_LOSS_GAP = "STOP_LOSS_GAP"
    TAKE_PROFIT_GAP = "TAKE_PROFIT_GAP"
    END_OF_DATA = "END_OF_DATA"
