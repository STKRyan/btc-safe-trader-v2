"""Evidence-aware guidance for simulated positions; never a promise of returns."""
from __future__ import annotations


def build_position_guidance(
    *,
    direction: str,
    entry_price: float,
    mark_price: float,
    stop_price: float,
    target_price: float,
    strategy: str = "hold",
    peak_return_pct: float = 0.0,
    trail_active: bool = False,
    estimated_cost_pct: float = 0.30,
) -> dict:
    """Describe the current paper-position state using observable price/risk levels."""
    try:
        entry = float(entry_price)
        mark = float(mark_price)
        stop = float(stop_price)
        target = float(target_price)
        peak = float(peak_return_pct or 0.0)
        cost = max(0.0, float(estimated_cost_pct))
    except (TypeError, ValueError):
        return {"action": "WAIT", "label": "PRICE DATA UNAVAILABLE",
                "reason": "A valid entry, mark, stop and target are required.",
                "evidence": "UNAVAILABLE"}
    if entry <= 0 or mark <= 0 or stop <= 0 or target <= 0 or direction not in ("UP", "DOWN"):
        return {"action": "WAIT", "label": "PRICE DATA UNAVAILABLE",
                "reason": "A valid entry, mark, stop and target are required.",
                "evidence": "UNAVAILABLE"}

    if direction == "UP":
        gross = (mark / entry - 1.0) * 100.0
        stop_gross = (stop / entry - 1.0) * 100.0
        target_gross = (target / entry - 1.0) * 100.0
        near_stop = mark <= stop * 1.003
        target_reached = mark >= target
    else:
        gross = (entry / mark - 1.0) * 100.0
        stop_gross = (entry / stop - 1.0) * 100.0
        target_gross = (entry / target - 1.0) * 100.0
        near_stop = mark >= stop * 0.997
        target_reached = mark <= target
    net = gross - cost
    stop_net = stop_gross - cost
    target_net = target_gross - cost

    if target_reached:
        return {"action": "TAKE_PROFIT", "label": "TARGET REACHED",
                "reason": "The simulated target price has been reached. Review the recorded exit.",
                "current_net_pct": round(net, 4), "stop_net_pct": round(stop_net, 4),
                "target_net_pct": round(target_net, 4), "peak_return_pct": round(max(peak, net), 4),
                "evidence": "PRICE TARGET"}
    if near_stop:
        return {"action": "EXIT", "label": "PROTECTION LEVEL NEAR",
                "reason": "Price is at or very near the paper stop. Staying exposed risks a stop-out.",
                "current_net_pct": round(net, 4), "stop_net_pct": round(stop_net, 4),
                "target_net_pct": round(target_net, 4), "peak_return_pct": round(max(peak, net), 4),
                "evidence": "PRICE / STOP"}

    is_scalp = strategy == "scalp"
    if is_scalp and trail_active:
        return {"action": "STAY_IN", "label": "TRAILING PROTECTION ACTIVE",
                "reason": "The scalp has moved into profit. The trailing stop is the line that must hold; exit if it is hit.",
                "current_net_pct": round(net, 4), "stop_net_pct": round(stop_net, 4),
                "target_net_pct": round(target_net, 4), "peak_return_pct": round(max(peak, net), 4),
                "evidence": "TRAILING PRICE PROTECTION"}
    if is_scalp and max(peak, net) >= 1.0:
        return {"action": "PROTECT", "label": "PROTECT GAINS",
                "reason": "The scalp has reached its first +1% net review level. Keep the trade only with a protective trailing stop; the stretch target is not guaranteed.",
                "current_net_pct": round(net, 4), "stop_net_pct": round(stop_net, 4),
                "target_net_pct": round(target_net, 4), "peak_return_pct": round(max(peak, net), 4),
                "evidence": "FIRST PROFIT REVIEW"}
    return {"action": "STAY_IN", "label": "RISK LIMITS STILL INTACT",
            "reason": "The current mark remains between the simulated stop and target. Reassess if the market changes; this is not a profit guarantee.",
            "current_net_pct": round(net, 4), "stop_net_pct": round(stop_net, 4),
            "target_net_pct": round(target_net, 4), "peak_return_pct": round(max(peak, net), 4),
            "evidence": "CURRENT PRICE VS. PLAN"}


def update_scalp_trailing_stop(
    *, direction: str, entry_price: float, mark_price: float,
    stop_price: float, peak_return_pct: float = 0.0,
    trail_active: bool = False, estimated_cost_pct: float = 0.30,
) -> dict:
    """Arm at +1% net and ratchet a protective stop without ever loosening it."""
    entry = float(entry_price)
    mark = float(mark_price)
    old_stop = float(stop_price)
    cost = max(0.0, float(estimated_cost_pct))
    if entry <= 0 or mark <= 0 or direction not in ("UP", "DOWN"):
        raise ValueError("Valid direction, entry and mark prices are required")
    gross = ((mark / entry - 1.0) * 100.0 if direction == "UP"
             else (entry / mark - 1.0) * 100.0)
    net = gross - cost
    peak = max(float(peak_return_pct or 0.0), net)
    active = bool(trail_active) or peak >= 1.0
    gap = None
    floor = None
    new_stop = old_stop
    if active:
        gap = max(0.25, peak * 0.35)
        floor = peak - gap
        gross_floor = floor + cost
        candidate = (entry * (1.0 + gross_floor / 100.0) if direction == "UP"
                     else entry / (1.0 + gross_floor / 100.0))
        new_stop = max(old_stop, candidate) if direction == "UP" else min(old_stop, candidate)
    return {
        "peak_return_pct": round(peak, 5),
        "trail_active": active,
        "trail_gap_pct": round(gap, 5) if gap is not None else None,
        "protected_net_floor_pct": round(floor, 5) if floor is not None else None,
        "stop_price": new_stop,
    }
