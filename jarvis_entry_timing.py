"""Adaptive, timeframe-specific entry timing for Jarvis (paper mode first)."""
from __future__ import annotations


MAX_WAIT_SECONDS = {5: 120, 15: 300}


def evaluate_entry_window(timeframe_minutes, evidence, elapsed_seconds, confirmations):
    """Return whether a candidate may enter this market window.

    Evidence scores are confluence scores, not probabilities. A stable,
    high-confluence setup can enter early; disagreement/volatility adds wait.
    No candidate may enter after the configured wait window.
    """
    try:
        timeframe = int(timeframe_minutes)
        elapsed = max(0.0, float(elapsed_seconds))
        score = float((evidence or {}).get("evidence_score") or 0.0)
        votes = int(((evidence or {}).get("brain_consensus") or {}).get("votes") or 0)
        venues = int((evidence or {}).get("venue_confirmations") or 0)
        atr = float((evidence or {}).get("atr_pct") or 0.0)
    except (TypeError, ValueError):
        return {"ready": False, "reason": "Invalid timing evidence"}
    if timeframe not in MAX_WAIT_SECONDS:
        if timeframe in (60, 240) and score >= 82.0 and votes >= 2 and confirmations >= 2:
            return {"ready": True, "wait_seconds": 0, "reason": "Longer-horizon hold confirmed on two fresh scans"}
        return {"ready": False, "reason": "Unsupported or insufficiently confirmed entry timeframe"}
    maximum = float(MAX_WAIT_SECONDS[timeframe])
    if elapsed > maximum:
        return {"ready": False, "wait_seconds": maximum, "reason": "Entry window expired; no late entry"}
    if elapsed >= maximum:
        if score >= 85.0 and votes >= 2 and confirmations >= 2:
            return {"ready": True, "wait_seconds": maximum, "reason": "Maximum adaptive wait reached with confirmed evidence"}
        return {"ready": False, "wait_seconds": maximum, "reason": "Entry window expired without sufficiently strong confirmation"}
    if score < 82.0 or votes < 2:
        return {"ready": False, "wait_seconds": maximum, "reason": "Evidence is not strong enough to start an entry"}
    # Stronger independent confluence earns an earlier entry.
    fraction = 0.0 if score >= 92.0 else (0.20 if score >= 88.0 else (0.40 if score >= 84.0 else 0.65))
    # Disagreement, weak venue confirmation, or unusually high volatility
    # extends the wait rather than lowering the evidence threshold.
    if votes < 3:
        fraction += 0.15
    if venues < 2:
        fraction += 0.10
    atr_limit = 0.80 if timeframe == 5 else 1.50
    if atr > atr_limit:
        fraction += 0.15
    required = min(0.90, fraction) * maximum
    if confirmations < 2:
        return {"ready": False, "wait_seconds": required, "reason": "Waiting for a second independent scan confirmation"}
    if elapsed < required:
        return {"ready": False, "wait_seconds": required, "reason": "Holding entry while market conditions settle"}
    return {"ready": True, "wait_seconds": required, "reason": "Adaptive wait complete; evidence remains confirmed"}



def market_window_end_epoch(timeframe_minutes, now_epoch):
    """Return the UTC epoch at the end of the active timeframe candle."""
    timeframe = int(timeframe_minutes)
    if timeframe not in (5, 15, 60, 240):
        raise ValueError("Unsupported entry timeframe")
    seconds = timeframe * 60
    start = int(float(now_epoch)) // seconds * seconds
    return start + seconds
