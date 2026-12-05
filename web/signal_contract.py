"""Shared, evidence-gated signal contract for every Obsidian strategy.

This module validates and normalizes strategy output. It does not invent
probabilities, predict outcomes, execute trades, or force an entry.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any

ACTIONS = {"BUY", "SELL", "HOLD", "EXIT", "WAIT", "NO_TRADE", "ENTER", "TAKE_PROFIT", "RETEST"}
MARKET_TYPES = {"crypto", "sports", "prediction_market", "commodity"}
OUTCOMES = {"WIN", "LOSS", "PUSH", "VOID"}


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _rate(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or not 0 <= result <= 100:
        return None
    return round(result, 2)


def build_signal_contract(
    candidate: Any,
    *,
    now: datetime | None = None,
    max_age_seconds: int = 120,
    previous: dict | None = None,
) -> dict:
    """Validate one strategy call; rates are accepted only when calibrated.

    A strategy must supply its own action and evidence timestamp. BUY/SELL
    rates are optional until the strategy has a calibrated source for them.
    If the evidence fingerprint is unchanged, rate changes are rejected.
    """
    if not isinstance(candidate, dict):
        return {"ok": False, "reason": "invalid_signal"}
    strategy = str(candidate.get("strategy") or "").strip().lower()
    market_type = str(candidate.get("market_type") or "").strip().lower()
    market_id = str(candidate.get("market_id") or "").strip()
    if not strategy or len(strategy) > 64:
        return {"ok": False, "reason": "missing_strategy"}
    if market_type not in MARKET_TYPES:
        return {"ok": False, "reason": "unsupported_market_type"}
    if not market_id or len(market_id) > 200:
        return {"ok": False, "reason": "missing_market_id"}

    action = str(candidate.get("action") or "WAIT").strip().upper()
    if action not in ACTIONS:
        return {"ok": False, "reason": "invalid_action"}

    stamp = _parse_time(candidate.get("evidence_at"))
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return {"ok": False, "reason": "invalid_reference_time"}
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds < 1:
        return {"ok": False, "reason": "invalid_freshness_limit"}
    age = (current.astimezone(timezone.utc) - stamp).total_seconds() if stamp else None
    fresh = age is not None and 0 <= age <= max_age_seconds

    calibrated = candidate.get("rates_calibrated") is True
    buy_rate = _rate(candidate.get("buy_rate")) if calibrated else None
    sell_rate = _rate(candidate.get("sell_rate")) if calibrated else None
    if calibrated and (buy_rate is None or sell_rate is None):
        return {"ok": False, "reason": "invalid_calibrated_rates"}

    fingerprint = str(candidate.get("evidence_fingerprint") or "").strip()
    if not fingerprint:
        return {"ok": False, "reason": "missing_evidence_fingerprint"}
    if previous and previous.get("evidence_fingerprint") == fingerprint:
        if (previous.get("buy_rate"), previous.get("sell_rate")) != (buy_rate, sell_rate):
            return {"ok": False, "reason": "rates_changed_without_new_evidence"}

    # A stale or future-dated source can never retain an actionable instruction.
    if not fresh:
        action = "WAIT"
        buy_rate = None
        sell_rate = None

    evidence = candidate.get("evidence")
    if not isinstance(evidence, list):
        evidence = []
    safe_evidence = [
        str(item).strip()[:180] for item in evidence
        if isinstance(item, (str, int, float)) and str(item).strip()
    ][:12]

    result = {
        "ok": True,
        "strategy": strategy,
        "strategy_version": str(candidate.get("strategy_version") or "1")[:32],
        "market_type": market_type,
        "market_id": market_id,
        "action": action,
        "buy_rate": buy_rate,
        "sell_rate": sell_rate,
        "rates_calibrated": bool(fresh and calibrated and buy_rate is not None and sell_rate is not None),
        "rate_basis": str(candidate.get("rate_basis") or "")[:120] if calibrated else None,
        "entry": candidate.get("entry"),
        "target": candidate.get("target"),
        "stop": candidate.get("stop"),
        "outcome_side": str(candidate.get("outcome_side") or "")[:120] or None,
        "reason": str(candidate.get("reason") or "")[:240],
        "evidence": safe_evidence,
        "evidence_fingerprint": fingerprint,
        "evidence_at": stamp.isoformat() if stamp else None,
        "data_fresh": bool(fresh),
        "data_age_seconds": round(age, 2) if age is not None else None,
        "updated_at": current.astimezone(timezone.utc).isoformat(),
    }
    return result


def summarize_strategy_performance(records: Any) -> dict:
    """Count only settled WIN/LOSS records; pushes and voids are excluded."""
    grouped: dict[str, dict[str, int]] = {}
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or record.get("settled") is not True:
            continue
        strategy = str(record.get("strategy") or "").strip().lower()
        outcome = str(record.get("outcome") or "").strip().upper()
        if not strategy or outcome not in OUTCOMES:
            continue
        bucket = grouped.setdefault(strategy, {"wins": 0, "losses": 0, "pushes": 0, "voids": 0})
        if outcome == "WIN":
            bucket["wins"] += 1
        elif outcome == "LOSS":
            bucket["losses"] += 1
        elif outcome == "PUSH":
            bucket["pushes"] += 1
        else:
            bucket["voids"] += 1

    result = {}
    for strategy, counts in grouped.items():
        decided = counts["wins"] + counts["losses"]
        result[strategy] = {
            **counts,
            "decided": decided,
            "win_rate": round(counts["wins"] / decided * 100, 2) if decided else None,
        }
    return result
