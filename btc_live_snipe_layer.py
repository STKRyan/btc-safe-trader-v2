"""Reusable, conservative BTC Live confirmation and streak-protection rules.

This module is intentionally data-only: it never fetches data, writes trades,
or places orders. Callers provide their existing chart, book, and learning data.
"""
from __future__ import annotations


def btc_live_second_opinion(tech, stats=None, primary_side=None, market_flips=0,
                            flip_rate=0.0, learning_pause=False, loss_memory=None):
    """Apply BTC Live's independent momentum/book challenge and flip-risk model."""
    stats = stats or {}
    loss_memory = loss_memory or {}
    move1 = float(tech.get("move1", 0.0) or 0.0)
    move3 = float(tech.get("move3", 0.0) or 0.0)
    move10 = float(tech.get("move10", 0.0) or 0.0)
    rsi = float(tech.get("rsi", 50.0) or 50.0)
    imbalance = float(stats.get("top3_imbalance", stats.get("imbalance", 0.0)) or 0.0)
    range_position = tech.get("range_position")
    score = 0
    score += 1 if move1 > 0.015 else -1 if move1 < -0.015 else 0
    score += 1 if move3 > 0.025 else -1 if move3 < -0.025 else 0
    score += 1 if move10 > 0.04 else -1 if move10 < -0.04 else 0
    score += 1 if imbalance > 0.12 else -1 if imbalance < -0.12 else 0
    if range_position is not None:
        if float(range_position) >= 90:
            score -= 1
        elif float(range_position) <= 10:
            score += 1
    check_side = "UP" if score >= 2 else "DOWN" if score <= -2 else "WAIT"

    risk = 30
    if check_side != primary_side:
        risk += 22
    if move1 * move3 < 0:
        risk += 12
    if ((primary_side == "UP" and rsi >= 72) or
            (primary_side == "DOWN" and rsi <= 28)):
        risk += 12
    if range_position is not None and (
        (primary_side == "UP" and float(range_position) >= 90) or
        (primary_side == "DOWN" and float(range_position) <= 10)
    ):
        risk += 10
    sign = 1 if primary_side == "UP" else -1
    if primary_side in ("UP", "DOWN") and imbalance * sign < -0.10:
        risk += 12
    risk += min(20, max(0, int(market_flips)) * 7)
    risk += min(15, max(0, int(float(flip_rate or 0.0) * 30)))

    patterns = loss_memory.get("patterns", {}) or {}
    losses = int(loss_memory.get("losses", 0) or 0)
    active = []
    if losses >= 4:
        if (move1 * sign <= 0 or move3 * sign <= 0) and patterns.get("momentum_conflict_rate", 0) >= 0.50:
            active.append("momentum conflict")
        if abs(float(tech.get("score", 0) or 0)) < 4 and patterns.get("low_score_rate", 0) >= 0.50:
            active.append("weak votes")
        if range_position is not None and (
            (primary_side == "UP" and float(range_position) >= 85) or
            (primary_side == "DOWN" and float(range_position) <= 15)
        ) and patterns.get("range_exhaustion_rate", 0) >= 0.50:
            active.append("range exhaustion")
        if ((primary_side == "UP" and rsi >= 72) or
                (primary_side == "DOWN" and rsi <= 28)) and patterns.get("rsi_extreme_rate", 0) >= 0.50:
            active.append("stretched RSI")
    risk = min(95, max(5, risk + min(24, 8 * len(active))))
    loss_pattern_pause = len(active) >= 2
    agrees = (
        primary_side in ("UP", "DOWN") and check_side == primary_side
        and int(market_flips) < 2 and not learning_pause and not loss_pattern_pause
    )
    return {
        "side": check_side, "score": score, "agrees": agrees,
        "flip_risk": risk, "market_flips": int(market_flips),
        "loss_patterns": active, "loss_pattern_pause": loss_pattern_pause,
    }


def btc_live_streak_guard(loss_streak=0, win_streak=0, recovery_wins=0,
                          score=0, flip_risk=100, ask=1.0):
    """Protect losing and winning streaks using BTC Live's conservative rules."""
    reasons = []
    loss_streak = max(0, int(loss_streak))
    win_streak = max(0, int(win_streak))
    recovery_wins = max(0, int(recovery_wins))
    if loss_streak >= 2 and recovery_wins < 2:
        reasons.append("after multiple snipe losses, wait for two recovery wins")
    elif loss_streak == 1 and (abs(int(score)) < 4 or float(flip_risk) > 50):
        reasons.append("after one snipe loss, require 4/5 votes and flip risk at or below 50")
    if win_streak >= 3 and (
        abs(int(score)) < 4 or float(flip_risk) > 45 or float(ask) > 0.65
    ):
        reasons.append("protect the winning streak: setup is weak, risky, or late")
    return {"blocked": bool(reasons), "reasons": reasons}
