"""Jarvis's conservative, outcome-driven learning layer.

This module learns from settled paper trades only. It never treats evidence scores
as win probabilities and never edits or executes production code. Small samples
are reported but cannot tighten or loosen entry rules.
"""
from __future__ import annotations

from math import sqrt
from typing import Iterable, Any


def _wilson_lower(wins: int, total: int, z: float = 1.645) -> float:
    """One-sided 90% Wilson lower bound for a Bernoulli win rate."""
    if total <= 0:
        return 0.0
    p = wins / total
    z2 = z * z
    denominator = 1.0 + z2 / total
    center = p + z2 / (2.0 * total)
    margin = z * sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    return max(0.0, (center - margin) / denominator)


def evaluate_pattern_history(rows: Iterable[Any], *, min_sample: int = 20) -> dict:
    """Summarize a strategy pattern and conservatively flag proven underperformance.

    Rows may be DB tuples (outcome, net_return_pct) or outcome strings.
    Ties/unknown outcomes are excluded. A pattern is vetoed only when there are
    enough settled observations, the lower confidence bound is poor, and the
    average net return is non-positive after modeled costs.
    """
    settled = []
    for row in rows:
        if isinstance(row, (tuple, list)):
            outcome = str(row[0] or "").upper()
            raw_net = row[1] if len(row) > 1 else None
        else:
            outcome, raw_net = str(row or "").upper(), None
        if outcome not in {"WIN", "LOSS"}:
            continue
        try:
            net = float(raw_net) if raw_net is not None else None
        except (TypeError, ValueError):
            net = None
        settled.append((outcome, net))

    total = len(settled)
    wins = sum(outcome == "WIN" for outcome, _ in settled)
    rate = wins / total if total else None
    returns = [net for _, net in settled if net is not None]
    average_net = sum(returns) / len(returns) if returns else None
    lower = _wilson_lower(wins, total) if total else None

    # Never overfit early observations. A mature pattern is rejected only when
    # both its statistical lower bound and realized net economics are poor.
    veto = bool(
        total >= min_sample
        and lower is not None and lower < 0.42
        and average_net is not None and average_net <= 0.0
    )
    if total < min_sample:
        lesson = "COLLECTING_EVIDENCE"
    elif veto:
        lesson = "UNDERPERFORMING_PATTERN"
    elif average_net is not None and average_net > 0 and lower is not None and lower >= 0.45:
        lesson = "PROMISING_NEEDS_MORE_VALIDATION"
    else:
        lesson = "MIXED_OR_INCONCLUSIVE"

    return {
        "sample": total,
        "wins": wins,
        "losses": total - wins,
        "win_rate_pct": round(rate * 100.0, 1) if rate is not None else None,
        "wilson_lower_90_pct": round(lower * 100.0, 1) if lower is not None else None,
        "average_net_return_pct": round(average_net, 5) if average_net is not None else None,
        "veto": veto,
        "lesson": lesson,
        "evidence_is_probability": False,
        "production_code_changes_allowed": False,
    }


def research_proposal_status(backtest_count: int, paper_count: int,
                             *, walk_forward_passed: bool = False,
                             costs_modeled: bool = False,
                             security_tests_passed: bool = False,
                             regression_tests_passed: bool = False,
                             paper_net_return_pct: float | None = None,
                             max_drawdown_pct: float | None = None,
                             minimum_backtests: int = 100,
                             minimum_paper_trades: int = 50) -> dict:
    """Gate Jarvis research proposals; no metric count alone can promote an idea."""
    backtests = max(0, int(backtest_count))
    paper_trades = max(0, int(paper_count))
    try:
        net_return = float(paper_net_return_pct) if paper_net_return_pct is not None else None
        drawdown = float(max_drawdown_pct) if max_drawdown_pct is not None else None
    except (TypeError, ValueError):
        net_return, drawdown = None, None
    checks = {
        "minimum_backtests_met": backtests >= minimum_backtests,
        "minimum_paper_trades_met": paper_trades >= minimum_paper_trades,
        "walk_forward_passed": bool(walk_forward_passed),
        "transaction_costs_modeled": bool(costs_modeled),
        "security_tests_passed": bool(security_tests_passed),
        "regression_tests_passed": bool(regression_tests_passed),
        "positive_paper_net_return": net_return is not None and net_return > 0,
        "drawdown_within_limit": drawdown is not None and 0 <= drawdown <= 10.0,
    }
    ready = all(checks.values())
    return {
        "status": "READY_FOR_HUMAN_REVIEW" if ready else "EXPERIMENT_ONLY",
        "backtests": backtests,
        "paper_trades": paper_trades,
        "minimum_backtests": minimum_backtests,
        "minimum_paper_trades": minimum_paper_trades,
        "paper_net_return_pct": net_return,
        "max_drawdown_pct": drawdown,
        "checks": checks,
        "failed_checks": [name for name, passed in checks.items() if not passed],
        "requires_owner_approval": True,
        "automatic_production_edits": False,
        "automatic_production_promotion": False,
    }
