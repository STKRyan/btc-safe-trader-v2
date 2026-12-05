"""Evidence-gated buy/sell sweep detection for crypto and prediction markets.

A sweep requires executed-trade evidence, an explicit aggressor side, multiple
price levels, a bounded time window, and a notional threshold. Quote movement
alone is never labelled a sweep.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any


def _timestamp(value: Any) -> datetime | None:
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


def detect_sweep(
    trades: Any,
    *,
    market_type: str,
    market_id: str,
    min_notional: float,
    min_levels: int = 2,
    window_seconds: int = 10,
    now: datetime | None = None,
) -> dict:
    """Aggregate recent executed trades into a conservative sweep alert.

    Each trade must contain side ('buy'/'sell'), price, quantity, timestamp,
    and an explicit aggressor flag. Distinct price levels are counted only
    when execution data supplies them. Sports contracts use contract dollars;
    crypto uses quote-currency notional (normally USD/USDT).
    """
    if market_type not in {"crypto", "prediction_market"}:
        return {"ok": False, "reason": "unsupported_market_type"}
    if not isinstance(market_id, str) or not market_id.strip():
        return {"ok": False, "reason": "missing_market_id"}
    try:
        threshold = float(min_notional)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "invalid_threshold"}
    if not math.isfinite(threshold) or threshold <= 0:
        return {"ok": False, "reason": "invalid_threshold"}
    if isinstance(min_levels, bool) or not isinstance(min_levels, int) or min_levels < 2:
        return {"ok": False, "reason": "invalid_level_requirement"}
    if isinstance(window_seconds, bool) or not isinstance(window_seconds, int) or window_seconds < 1:
        return {"ok": False, "reason": "invalid_window"}

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return {"ok": False, "reason": "invalid_reference_time"}
    current = current.astimezone(timezone.utc)
    valid = []
    for trade in trades if isinstance(trades, list) else []:
        if not isinstance(trade, dict) or trade.get("is_aggressor") is not True:
            continue
        side = str(trade.get("aggressor_side") or "").lower()
        if side not in {"buy", "sell"}:
            continue
        stamp = _timestamp(trade.get("timestamp"))
        if stamp is None:
            continue
        age = (current - stamp).total_seconds()
        if age < 0 or age > window_seconds:
            continue
        try:
            price = float(trade.get("price"))
            quantity = float(trade.get("quantity"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or not math.isfinite(quantity) or price <= 0 or quantity <= 0:
            continue
        level = trade.get("price_level", price)
        try:
            level = float(level)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(level) or level <= 0:
            continue
        valid.append((side, price * quantity, price, level, stamp))

    summaries = []
    for side in ("buy", "sell"):
        selected = [item for item in valid if item[0] == side]
        notional = sum(item[1] for item in selected)
        levels = sorted({item[3] for item in selected})
        if notional < threshold or len(levels) < min_levels:
            continue
        prices = [item[2] for item in selected]
        summaries.append({
            "side": side,
            "alert_type": f"{side.upper()}_SWEEP",
            "market_type": market_type,
            "market_id": market_id.strip(),
            "notional": round(notional, 2),
            "trade_count": len(selected),
            "levels_touched": len(levels),
            "price_low": min(prices),
            "price_high": max(prices),
            "window_seconds": window_seconds,
            "evidence": "executed_aggressor_trades",
            "interpretation": "observed_activity_not_a_prediction",
        })
    if not summaries:
        return {"ok": True, "detected": False, "reason": "insufficient_executed_flow"}
    return {"ok": True, "detected": True, "alerts": summaries}
