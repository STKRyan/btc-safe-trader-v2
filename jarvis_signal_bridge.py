"""Outbound, fail-safe bridge from the BTC paper scanner to Jarvis Enterprises.

Only fully qualified paper-entry signals are forwarded. This module never places
orders and never blocks the scanner for more than the configured HTTP timeout.
"""
from __future__ import annotations

import math
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

_TIMEOUT_SECONDS = 2.5
_MIN_CONFIDENCE = 65.0
_LAST_SENT: dict[str, float] = {}


def build_signal(
    *, asset: str, timeframe: int, side: str, confidence: float,
    entry: float, market_id: str, market_slug: str, flip_risk: float,
    votes: int, depth_usd: float, spread: float,
) -> dict | None:
    """Build a bounded payload; invalid, unconfirmed, or weak signals abstain."""
    symbol = str(asset or "").upper()
    direction = str(side or "").upper()
    try:
        horizon = int(timeframe)
        strength = float(confidence)
        price = float(entry)
        risk = float(flip_risk)
        depth = float(depth_usd)
        spread_value = float(spread)
        vote_count = int(votes)
    except (TypeError, ValueError):
        return None
    if (not symbol.isalnum() or len(symbol) > 12 or direction not in ("UP", "DOWN")
            or horizon not in (5, 15) or not all(math.isfinite(x) for x in
                (strength, price, risk, depth, spread_value))
            or strength < _MIN_CONFIDENCE or not 0.0 < price < 1.0
            or not 0 <= risk <= 100 or depth < 0 or spread_value < 0
            or vote_count < 3 or not market_id or not market_slug):
        return None
    stamp = datetime.now(timezone.utc).isoformat()
    signal_id = f"{symbol.lower()}:{market_id}:{horizon}:{direction}"
    return {
        "id": signal_id,
        "signal_id": signal_id,
        "source": "btc-safe-trader-v2",
        "asset": symbol,
        "timeframe": horizon,
        "direction": direction,
        "side": direction,
        "status": "confirmed",
        "confirmed": True,
        "confidence": round(min(100.0, strength), 1),
        "entry": round(price, 6),
        "flip_risk": round(risk, 1),
        "votes": vote_count,
        "depth_usd": round(depth, 2),
        "spread": round(spread_value, 6),
        "market_id": str(market_id)[:160],
        "market_slug": str(market_slug)[:160],
        "paper_only": True,
        "timestamp": stamp,
        "created_at": stamp,
    }


def publish_confirmed_signal(payload: dict | None, *, url: str | None = None,
                             token: str | None = None, post=None) -> bool:
    """POST a confirmed signal to Jarvis; network failures safely return False."""
    target = (url if url is not None else os.getenv("JARVIS_SIGNAL_WEBHOOK_URL", "")).strip()
    secret = (token if token is not None else os.getenv("JARVIS_SIGNAL_WEBHOOK_TOKEN", "")).strip()
    if (not payload or payload.get("confirmed") is not True
            or payload.get("paper_only") is not True
            or str(payload.get("status", "")).lower() != "confirmed"
            or not target or not secret):
        return False
    try:
        stamp = datetime.fromisoformat(str(payload.get("timestamp", "")).replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if age < -15 or age > 120:
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    parsed = urlparse(target)
    if parsed.scheme != "https" or not parsed.netloc:
        return False
    now = time.time()
    key = str(payload.get("id") or "")
    if not key or now - _LAST_SENT.get(key, 0.0) < 300:
        return False
    sender = post or requests.post
    try:
        response = sender(
            target, json=payload,
            headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/json"},
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        _LAST_SENT[key] = now
        return True
    except Exception as exc:
        print(f"Jarvis signal bridge unavailable ({type(exc).__name__}); local paper scanner continues.", flush=True)
        return False
