"""Conservative normalization for sports market outcomes.

This module deliberately classifies market structure only. It does not predict
winners, calculate an edge, or create wagers.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any


def _parse_timestamp(value: Any) -> datetime | None:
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


def _valid_american_price(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        price = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(price) and abs(price) >= 100


def normalize_market(
    market_key: Any,
    outcomes: Any,
    updated_at: Any,
    *,
    now: datetime | None = None,
    max_age_seconds: int = 180,
) -> dict:
    """Return a safe market classification or a structured rejection.

    YES/NO is emitted only for an exact two-outcome YES/NO market. Team names,
    Over/Under, spreads, and markets with 3+ outcomes retain their own shape.
    """
    key = str(market_key or "").strip().lower()
    if not key:
        return {"ok": False, "reason": "missing_market_key"}

    updated = _parse_timestamp(updated_at)
    if updated is None:
        return {"ok": False, "reason": "missing_or_invalid_quote_timestamp"}
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return {"ok": False, "reason": "invalid_reference_time"}
    age = (current.astimezone(timezone.utc) - updated).total_seconds()
    if age < -60:
        return {"ok": False, "reason": "quote_timestamp_in_future"}
    if age > max_age_seconds:
        return {"ok": False, "reason": "stale_quote"}

    if not isinstance(outcomes, list) or len(outcomes) < 2:
        return {"ok": False, "reason": "incomplete_outcomes"}

    cleaned = []
    seen = set()
    for outcome in outcomes:
        if not isinstance(outcome, dict):
            return {"ok": False, "reason": "malformed_outcome"}
        name = str(outcome.get("name") or "").strip()
        if not name or name.casefold() in seen:
            return {"ok": False, "reason": "missing_or_duplicate_outcome"}
        if not _valid_american_price(outcome.get("price")):
            return {"ok": False, "reason": "invalid_or_missing_price"}
        seen.add(name.casefold())
        item = {"name": name, "price": float(outcome["price"])}
        if outcome.get("point") is not None:
            try:
                point = float(outcome["point"])
            except (TypeError, ValueError):
                return {"ok": False, "reason": "invalid_point"}
            if not math.isfinite(point):
                return {"ok": False, "reason": "invalid_point"}
            item["point"] = point
        cleaned.append(item)

    names = [item["name"].casefold() for item in cleaned]
    if len(cleaned) > 2:
        outcome_type = "multi_outcome"
    elif len(cleaned) == 2 and set(names) == {"yes", "no"}:
        outcome_type = "binary_yes_no"
    elif len(cleaned) == 2 and set(names) == {"over", "under"}:
        outcome_type = "over_under"
    elif key in {"spreads", "spread"}:
        outcome_type = "team_spread"
    elif key in {"h2h", "moneyline", "money_line"}:
        outcome_type = "team_moneyline"
    else:
        outcome_type = "named_outcomes"

    return {
        "ok": True,
        "market_key": key,
        "outcome_type": outcome_type,
        "updated_at": updated.isoformat(),
        "age_seconds": max(0, int(age)),
        "outcomes": cleaned,
    }
