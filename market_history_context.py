"""Read-only coverage summary for the shared Kalshi/Polymarket history archive.

This metadata is descriptive only. It is not a directional vote, win-rate claim,
or substitute for timestamped live market evidence.
"""
from __future__ import annotations

import threading
import time

_CACHE = {}
_LOCK = threading.Lock()
_CACHE_TTL_SECONDS = 300
_MISSING_TABLE_TTL_SECONDS = 60

_SQL = """
SELECT provider, interval_minutes,
       COUNT(*)::bigint AS observations,
       COUNT(DISTINCT market_id)::bigint AS markets,
       MIN(observed_at) AS first_observation,
       MAX(observed_at) AS latest_observation
FROM market_probability_history
WHERE asset = %s
GROUP BY provider, interval_minutes
ORDER BY provider, interval_minutes
"""

_RESOLVED_SQL = """
SELECT market_id, token_id, market_title,
       metadata_json::jsonb->>'outcome' AS outcome,
       implied_probability, observed_at
FROM market_probability_history
WHERE asset = %s
  AND provider = 'polymarket'
  AND interval_minutes = 0
  AND metadata_json::jsonb->>'resolved' = 'true'
  AND observed_at <= NOW()
ORDER BY observed_at DESC
LIMIT 12
"""


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None)


def _unavailable(asset, timeframe, reason):
    return {
        "available": False,
        "asset": asset,
        "timeframe_minutes": timeframe,
        "source": "market_probability_history",
        "used_for_vote": False,
        "coverage": [],
        "resolved_samples": [],
        "reason": reason,
    }


def load_historical_market_context(conn, asset, timeframe, now=None):
    """Return cached archive coverage for one asset without influencing a vote."""
    symbol = str(asset or "").strip().upper()
    try:
        minutes = int(timeframe)
    except (TypeError, ValueError):
        minutes = 0
    if not symbol or conn is None:
        return _unavailable(symbol, minutes, "Database connection unavailable")

    current = time.monotonic() if now is None else float(now)
    with _LOCK:
        cached = _CACHE.get(symbol)
        if cached and current - cached[0] < cached[1]:
            result = dict(cached[2])
            result["timeframe_minutes"] = minutes
            return result

    try:
        rows = conn.execute(_SQL, (symbol,)).fetchall()
    except Exception as exc:
        sqlstate = getattr(exc, "sqlstate", None)
        if not sqlstate and getattr(exc, "diag", None):
            sqlstate = getattr(exc.diag, "sqlstate", None)
        reason = ("Historical archive tables have not been created yet"
                  if sqlstate == "42P01" else "Historical archive lookup unavailable")
        result = _unavailable(symbol, minutes, reason)
        with _LOCK:
            _CACHE[symbol] = (current, _MISSING_TABLE_TTL_SECONDS, result)
        return result

    coverage = []
    resolved_samples = []
    total_observations = 0
    for row in rows:
        provider, interval, observations, markets, first_seen, latest_seen = row
        observations = int(observations or 0)
        market_count = int(markets or 0)
        total_observations += observations
        coverage.append({
            "provider": str(provider),
            "interval_minutes": int(interval),
            "observations": observations,
            "markets": market_count,
            "first_observation": _iso(first_seen),
            "latest_observation": _iso(latest_seen),
        })

    if rows:
        sample_rows = conn.execute(_RESOLVED_SQL, (symbol,)).fetchall()
        for market_id, token_id, title, outcome, probability, resolved_at in sample_rows:
            try:
                final_probability = float(probability)
            except (TypeError, ValueError):
                continue
            resolved_samples.append({
                "market_id": str(market_id),
                "token_id": str(token_id or ""),
                "title": str(title or market_id),
                "outcome": str(outcome or ""),
                "final_probability": final_probability,
                "resolved_at": _iso(resolved_at),
            })

    result = {
        "available": bool(coverage and total_observations),
        "asset": symbol,
        "timeframe_minutes": minutes,
        "source": "market_probability_history",
        "used_for_vote": False,
        "observation_count": total_observations,
        "coverage": coverage,
        "resolved_samples": resolved_samples,
        "reason": "Archive coverage loaded; resolved samples are context only" if coverage else "No historical rows imported for this asset yet",
    }
    with _LOCK:
        _CACHE[symbol] = (current, _CACHE_TTL_SECONDS, result)
    return dict(result)


def clear_historical_market_context_cache():
    """Clear process-local coverage cache; primarily used by deterministic tests."""
    with _LOCK:
        _CACHE.clear()
