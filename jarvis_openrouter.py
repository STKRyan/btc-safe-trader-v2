"""Rate-limited, advisory-only OpenRouter review for Jarvis market context.

This module never votes, changes a direction, or authorizes an entry. It reviews
public market/news context and returns a compact critique for the evidence log.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from urllib.request import Request, urlopen

API_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "openrouter/free"
CACHE_SECONDS = 6 * 60 * 60
MAX_DAILY_REQUESTS = 40
_TIMEOUT_SECONDS = 8

_lock = threading.Lock()
_cache = {}
_daily_date = None
_daily_count = 0


def _asset_key(context):
    market = context.get("market") if isinstance(context, dict) else {}
    return str((market or {}).get("symbol") or context.get("asset") or "market").upper()


def _normalize_review(payload, model):
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ValueError("OpenRouter returned no completion")
    message = (choices[0] or {}).get("message") or {}
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("OpenRouter returned no text content")
    parsed = json.loads(content)
    if not isinstance(parsed, dict):
        raise ValueError("OpenRouter review was not a JSON object")
    def short_text(value, limit=360):
        return str(value or "").strip()[:limit]
    def short_list(value):
        if not isinstance(value, list):
            return []
        return [short_text(item, 180) for item in value[:4] if str(item or "").strip()]
    return {
        "available": True,
        "summary": short_text(parsed.get("summary")),
        "concerns": short_list(parsed.get("concerns")),
        "missing_data": short_list(parsed.get("missing_data")),
        "disagreement": short_text(parsed.get("disagreement"), 240),
        "no_trade_warning": bool(parsed.get("no_trade_warning")),
        "model": str(model)[:100],
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "advisory_only": True,
    }


def review_market_context(context):
    """Return a cached, rate-limited AI critique; never a trade direction."""
    global _daily_date, _daily_count
    if not isinstance(context, dict) or not context.get("ok", context.get("available", False)):
        return {"available": False, "reason": "Market research context unavailable", "advisory_only": True}
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return {"available": False, "reason": "OpenRouter key not configured", "advisory_only": True}

    now = time.time()
    key = _asset_key(context)
    with _lock:
        cached = _cache.get(key)
        if cached and now - cached[0] < CACHE_SECONDS:
            return {**cached[1], "cached": True}
        today = datetime.now(timezone.utc).date()
        if _daily_date != today:
            _daily_date, _daily_count = today, 0
        if _daily_count >= MAX_DAILY_REQUESTS:
            return {"available": False, "reason": "Daily AI review budget reached", "advisory_only": True}
        _daily_count += 1

    market = context.get("market") or {}
    sentiment = context.get("sentiment") or {}
    articles = context.get("articles") if isinstance(context.get("articles"), list) else []
    compact = {
        "asset": key,
        "market": {
            name: market.get(name) for name in (
                "last_price", "change_percent_24h", "high_24h", "low_24h",
                "quote_volume_24h", "trade_count_24h"
            ) if market.get(name) is not None
        },
        "sentiment": {
            name: sentiment.get(name) for name in ("value", "classification", "timestamp")
            if sentiment.get(name) is not None
        },
        "headlines": [
            {"title": str(item.get("title") or "")[:220],
             "summary": str(item.get("summary") or "")[:300],
             "published": str(item.get("published") or "")[:80]}
            for item in articles[:6] if isinstance(item, dict)
        ],
        "sources": context.get("sources") or [],
    }
    system_prompt = (
        "You are Jarvis's cautious market research reviewer. Review only the supplied "
        "public context. Do not predict a price, invent facts, give a trade direction, "
        "or claim certainty. Identify evidence gaps and risks. Return ONLY valid JSON "
        "with keys summary (string), concerns (array of strings), missing_data "
        "(array of strings), disagreement (string), no_trade_warning (boolean). "
        "This is advisory context only and never a trading vote."
    )
    body = {
        "model": os.getenv("OPENROUTER_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "temperature": 0.1,
        "max_tokens": 400,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(compact, separators=(",", ":"))},
        ],
    }
    try:
        request = Request(
            API_URL,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + api_key,
                "Content-Type": "application/json",
                "HTTP-Referer": "https://obsidian-live-market-intelligence.onrender.com",
                "X-OpenRouter-Title": "Jarvis Obsidian",
            },
            method="POST",
        )
        with urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
        review = _normalize_review(payload, body["model"])
    except Exception as exc:
        review = {
            "available": False,
            "reason": "OpenRouter review unavailable (" + type(exc).__name__ + ")",
            "advisory_only": True,
        }
    with _lock:
        _cache[key] = (time.time(), review)
    return dict(review)
