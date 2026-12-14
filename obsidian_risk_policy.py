"""Deterministic, paper-only risk and horizon policy for Obsidian.

These helpers are deliberately side-effect free. They do not place orders and
must be wired into the practice worker before they affect any paper position.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

PAPER_STARTING_BALANCE = 100.0
MAX_ALLOCATION_FRACTION = 0.10
MIN_TRADE_NOTIONAL_USD = 10.0  # Paper simulation only; preserve the risk budget on smaller balances.
MAX_TRADE_NOTIONAL_USD = 50.0
NORMAL_RISK_FRACTION = 0.01
SCALP_RISK_FRACTION = 0.005
DAILY_LOSS_FRACTION = 0.03
TARGET_R_MULTIPLE = 1.5
ROUND_TRIP_COST_PCT = 0.30
SUPPORTED_HORIZONS_MINUTES = (5, 15, 60, 240, 720, 1440)


@dataclass(frozen=True)
class PositionPlan:
    quantity: float
    notional: float
    risk_budget: float
    estimated_stop_loss: float
    stop_price: float
    target_price: float
    stop_distance_pct: float
    target_distance_pct: float


def valid_horizon(timeframe_minutes: int) -> bool:
    """Only allow explicit, tested horizon values; never silently coerce."""
    try:
        return int(timeframe_minutes) in SUPPORTED_HORIZONS_MINUTES
    except (TypeError, ValueError):
        return False


def position_plan(
    equity: float,
    entry_price: float,
    stop_distance_pct: float,
    direction: str,
    *,
    strategy: str = "primary",
    fee_pct: float = ROUND_TRIP_COST_PCT,
) -> Optional[PositionPlan]:
    """Size a paper position from net risk budget and stop distance.

    Allocation cap and loss budget are independent constraints. Fees are
    included in both stop-risk and target-distance estimates.
    """
    try:
        equity = float(equity)
        entry = float(entry_price)
        stop_pct = float(stop_distance_pct)
        fee = float(fee_pct)
    except (TypeError, ValueError):
        return None
    side = str(direction).upper()
    if equity <= 0 or entry <= 0 or stop_pct <= 0 or fee < 0 or side not in {"UP", "DOWN"}:
        return None

    risk_fraction = SCALP_RISK_FRACTION if str(strategy).lower() in {"scalp", "snipe"} else NORMAL_RISK_FRACTION
    risk_budget = equity * risk_fraction
    allocation_cap = equity * MAX_ALLOCATION_FRACTION
    total_stop_fraction = (stop_pct + fee) / 100.0
    # Keep paper entries below the $50 cap while respecting both independent
    # allocation and loss-budget limits. The $1 floor is simulation-only: a
    # fixed $10 minimum made otherwise-valid low-equity paper plans impossible.
    # Never round a position upward to the floor because that could exceed risk.
    notional = min(MAX_TRADE_NOTIONAL_USD, allocation_cap, risk_budget / total_stop_fraction)
    if notional < MIN_TRADE_NOTIONAL_USD:
        return None
    quantity = notional / entry
    target_pct = TARGET_R_MULTIPLE * stop_pct + (TARGET_R_MULTIPLE + 1.0) * fee
    if side == "UP":
        stop_price = entry * (1.0 - stop_pct / 100.0)
        target_price = entry * (1.0 + target_pct / 100.0)
    else:
        stop_price = entry * (1.0 + stop_pct / 100.0)
        target_price = entry * (1.0 - target_pct / 100.0)
    estimated_stop_loss = notional * total_stop_fraction
    return PositionPlan(
        quantity=quantity,
        notional=notional,
        risk_budget=risk_budget,
        estimated_stop_loss=estimated_stop_loss,
        stop_price=stop_price,
        target_price=target_price,
        stop_distance_pct=stop_pct,
        target_distance_pct=target_pct,
    )


def daily_loss_limit_hit(start_of_day_equity: float, realized_net_pnl: float) -> bool:
    """Block new entries once realized daily loss reaches 3% of day-start equity."""
    try:
        start = float(start_of_day_equity)
        pnl = float(realized_net_pnl)
    except (TypeError, ValueError):
        return True
    if start <= 0:
        return True
    return pnl <= -(start * DAILY_LOSS_FRACTION)


def reentry_allowed(previous_exit_at, fresh_evidence_at, *, min_freshness_seconds: int = 0) -> bool:
    """Require evidence timestamped strictly after the prior exit."""
    if previous_exit_at is None or fresh_evidence_at is None:
        return previous_exit_at is None
    try:
        age = (fresh_evidence_at - previous_exit_at).total_seconds()
    except (AttributeError, TypeError):
        return False
    return age > max(0, int(min_freshness_seconds))


def select_best_candidate(candidates):
    """Choose the best already-qualified candidate; never create a trade."""
    qualified = [
        item for item in candidates
        if isinstance(item, dict)
        and valid_horizon(item.get("timeframe_minutes"))
        and item.get("direction") in {"UP", "DOWN"}
        and item.get("safety_veto") is not True
        and item.get("confirmed") is True
    ]
    if not qualified:
        return None
    return max(
        qualified,
        key=lambda item: (
            float(item.get("risk_adjusted_score") or 0),
            float(item.get("evidence_score") or 0),
        ),
    )
