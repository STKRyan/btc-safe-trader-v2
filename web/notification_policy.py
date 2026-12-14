"""Importance-ranked notification policy for Obsidian market and pick events.

Pure policy only: delivery, browser permissions, push subscriptions and audio
playback are handled by clients/services after the event pipeline is connected.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

ACTIONS = {"BUY", "SELL", "HOLD", "EXIT", "WAIT", "NO_TRADE", "ENTER", "TAKE_PROFIT", "PROTECT", "STAY_IN", "CAUTION"}
CRITICAL_TYPES = {"STOP_HIT", "RISK_EXIT", "EXIT_CONFIRMATION", "LIQUIDATION_RISK",
                 "PARLAY_CRITICAL_NEWS", "MEGA_WHALE_BUY", "MEGA_WHALE_SELL"}
HIGH_TYPES = {"BUY_CONFIRMATION", "SELL_CONFIRMATION", "ENTRY_CONFIRMATION", "TARGET_HIT",
              "SNIPE_CONFIRMED", "BUY_SWEEP", "SELL_SWEEP", "MAJOR_REVERSAL",
              "PROTECT_PROFIT", "RETEST_FAILED", "FLIP_WARNING", "BREAKOUT_FAILED", "RISK_HOLD_CALL",
              "PARLAY_LEG_INVALID", "WHALE_BUY", "WHALE_SELL", "LARGE_BUY", "LARGE_SELL", "WHALE_BATTLE", "WHALE_PRESSURE", "RUG_PULL_RISK"}
HIGH_TYPES = HIGH_TYPES | {"SCALP_CANDIDATE"}
SOFT_TYPES = {"STRATEGY_SETUP"}
STANDARD_TYPES = {"HOLD_CONFIRMATION", "STAY_IN_CONFIRMATION", "RETEST_CONFIRMED",
                  "MARKET_EXPIRING", "BOOK_WALL_BUY", "BOOK_WALL_SELL"}



def signal_notification_event(event: Any, previous: Any = None) -> dict | None:
    """Create one alert event when a signal or managed position crosses a meaningful state."""
    if not isinstance(event, dict) or str(event.get("type") or "").lower() != "signal_update":
        return None
    previous = previous if isinstance(previous, dict) else {}
    if event.get("event_type"):
        return event
    current_snipe_side = str(event.get("snipe_selected_side") or "").upper()
    previous_snipe_side = str(previous.get("snipe_selected_side") or "").upper()
    current_snipe_status = str(event.get("snipe_selected_status") or "").upper()
    previous_snipe_status = str(previous.get("snipe_selected_status") or "").upper()
    selected_snipe_transition = (
        current_snipe_status == "CONFIRMED"
        and (previous_snipe_status != "CONFIRMED" or current_snipe_side != previous_snipe_side)
    )
    legacy_snipe_transition = bool(event.get("snipe_confirmed")) and not bool(previous.get("snipe_confirmed"))
    if selected_snipe_transition or legacy_snipe_transition:
        return {**event, "event_type": "SNIPE_CONFIRMED"}
    if bool(event.get("scalp_call_qualified")) and not bool(previous.get("scalp_call_qualified")):
        return {**event, "event_type": "SCALP_CANDIDATE"}
    # Alert when the managed position actually opens at its published entry,
    # not on every refresh of the same signal card.
    if bool(event.get("position_open")) and not bool(previous.get("position_open")):
        return {**event, "event_type": "ENTRY_CONFIRMATION",
                "action": "BUY" if str(event.get("side") or "").upper() in {"UP", "BUY"} else "SELL"}
    current_position_action = str(event.get("position_action") or "").upper()
    previous_position_action = str(previous.get("position_action") or "").upper()
    if current_position_action and current_position_action != previous_position_action:
        if "HARD STOP" in current_position_action:
            event_type = "STOP_HIT"
        elif "PROTECT" in current_position_action:
            event_type = "PROTECT_PROFIT"
        elif "TARGET" in current_position_action:
            event_type = "TARGET_HIT"
        elif "EXIT" in current_position_action:
            event_type = "RISK_EXIT"
        elif "FLIP" in current_position_action or "INVALID" in current_position_action:
            event_type = "FLIP_WARNING"
        else:
            event_type = ""
        if event_type:
            mapped_action = ("EXIT" if event_type in {"STOP_HIT", "RISK_EXIT", "EXIT_CONFIRMATION"}
                             else "TAKE_PROFIT" if event_type == "TARGET_HIT"
                             else "PROTECT" if event_type == "PROTECT_PROFIT"
                             else "CAUTION" if event_type == "FLIP_WARNING" else None)
            return {**event, "event_type": event_type, **({"action": mapped_action} if mapped_action else {})}
    action = str(event.get("action") or "").upper()
    previous_action = str(previous.get("action") or "").upper()
    if action in {"BUY", "SELL"} and previous_action in {"BUY", "SELL"} and action != previous_action:
        return {**event, "event_type": "FLIP_WARNING", "action": "CAUTION",
                "title": str(event.get("asset") or "MARKET") + " · DIRECTION FLIPPED"}
    # The multi-asset scanner publishes its four-brain initial direction
    # separately from its descriptive action text. Alert only on a fresh
    # 3-of-4-or-better consensus, never on a weak preliminary candidate.
    current_initial = str(event.get("initial_call") or event.get("initial_side") or "").upper()
    previous_initial = str(previous.get("initial_call") or previous.get("initial_side") or "").upper()
    try:
        initial_votes = int(event.get("initial_votes") or 0)
        previous_initial_votes = int(previous.get("initial_votes") or 0)
    except (TypeError, ValueError):
        initial_votes = previous_initial_votes = 0
    if (current_initial in {"UP", "DOWN"} and initial_votes >= 3
            and (current_initial != previous_initial or previous_initial_votes < 3)):
        initial_action = "BUY" if current_initial == "UP" else "SELL"
        return {
            **event,
            "event_type": "BUY_CONFIRMATION" if initial_action == "BUY" else "SELL_CONFIRMATION",
            "action": initial_action,
            "side": current_initial,
            "title": str(event.get("asset") or "MARKET") + " · INITIAL " + initial_action + " CALL",
        }

    # A later directional change is a flip warning, distinct from the original call.
    current_side = str(event.get("side") or "").upper()
    previous_side = str(previous.get("side") or "").upper()
    if current_side in {"UP", "DOWN"} and previous_side in {"UP", "DOWN"} and current_side != previous_side:
        return {
            **event, "event_type": "FLIP_WARNING", "action": "CAUTION",
            "title": str(event.get("asset") or "MARKET") + " · FORECAST FLIPPED",
        }

    if action in {"BUY", "SELL"} and action != previous_action:
        return {**event, "event_type": "BUY_CONFIRMATION" if action == "BUY" else "SELL_CONFIRMATION"}
    return None


def classify_notification(event: Any, previous: Any = None) -> dict | None:
    """Return a deduplicable notification only for meaningful, evidenced changes."""
    if not isinstance(event, dict):
        return None
    kind = str(event.get("event_type") or event.get("type") or "").strip().upper()
    action = str(event.get("action") or "").strip().upper()
    if action not in ACTIONS:
        action = ""
    explicit = kind in CRITICAL_TYPES | HIGH_TYPES | STANDARD_TYPES | SOFT_TYPES
    strategy_hint = str(event.get("strategy") or "").strip().lower()
    if "parlay" in strategy_hint and kind not in {"PARLAY_LEG_INVALID", "PARLAY_CRITICAL_NEWS", "RISK_HOLD_EXIT"}:
        return None
    prev_action = str(previous.get("action") or "").strip().upper() if isinstance(previous, dict) else ""
    action_changed = bool(action and action != prev_action and action in {"BUY", "SELL", "EXIT", "TAKE_PROFIT", "ENTER"})
    confirmed = any(event.get(flag) is True for flag in ("confirmed", "entry_confirmed", "signal_confirmed", "snipe_confirmed"))
    if not explicit and not (action_changed and confirmed):
        return None

    if kind in CRITICAL_TYPES or action == "EXIT":
        importance, sound = "critical", "urgent"
    elif kind in {"WHALE_BUY", "WHALE_SELL"}:
        importance, sound = "critical", "whale"
    elif kind in {"BUY_CONFIRMATION", "LARGE_BUY"}:
        importance, sound = "high", "buy"
    elif kind in {"SELL_CONFIRMATION", "LARGE_SELL"}:
        importance, sound = "high", "sell"
    elif kind in SOFT_TYPES:
        importance, sound = "standard", "soft"
    elif kind in STANDARD_TYPES:
        importance, sound = "standard", "silent"
    elif kind in HIGH_TYPES or action in {"PROTECT", "CAUTION"} or (action_changed and confirmed):
        importance, sound = "high", "strong"
    else:
        importance, sound = "standard", "silent"

    market = str(event.get("market_id") or event.get("contract_id") or event.get("asset") or event.get("symbol") or "market")[:160]
    strategy = str(event.get("strategy") or event.get("timeframe") or "signal")[:80]
    evidence_key = str(event.get("evidence_fingerprint") or event.get("source_event_id") or "")
    if not evidence_key:
        # Stable evidence snapshot: excludes receipt timestamps so identical
        # stream refreshes cannot create fresh alerts.
        snapshot_fields = (
            "market_id", "contract_id", "asset", "symbol", "timeframe",
            "strategy", "action", "side", "signal_confidence", "confidence",
            "flip_risk", "entry", "target", "stop", "price", "odds", "reason",
            "event_type", "type", "time_remaining_seconds", "confidence", "notional_usd", "priority",
        )
        snapshot = {key: event.get(key) for key in snapshot_fields if event.get(key) is not None}
        if len(snapshot) < 3:
            return None
        evidence_key = hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()[:24]
    identity = "|".join((kind, market, strategy, action, evidence_key))
    notification_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    title = str(event.get("title") or f"{action or kind.replace('_', ' ')} · {market}")[:140]
    reason = str(event.get("reason") or event.get("summary") or "A meaningful market update was confirmed.")[:240]
    return {
        "id": notification_id,
        "importance": importance,
        "sound_profile": sound,
        "event_type": kind,
        "market_id": market,
        "strategy": strategy,
        "action": action or None,
        "title": title,
        "body": reason,
        "entry": event.get("entry", event.get("entry_price")),
        "target": event.get("target", event.get("take_profit_price")),
        "stop": event.get("stop", event.get("stop_loss_price")),
        "price": event.get("price"),
        "odds": event.get("odds"),
        "side": str(event.get("side") or "").upper()[:8],
        "timeframe": event.get("timeframe", event.get("timeframe_minutes")),
        "confidence": event.get("signal_confidence", event.get("confidence")),
        "time_remaining_seconds": event.get("time_remaining_seconds"),
        "evidence_fingerprint": evidence_key,
        "market_type": str(event.get("market_type") or "unknown")[:40],
        "notional_usd": event.get("notional_usd"),
        "priority": event.get("priority") or importance,
        "requires_user_action": action in {"BUY", "SELL", "ENTER", "EXIT", "TAKE_PROFIT", "PROTECT", "CAUTION"},
    }
