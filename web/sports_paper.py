from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request as FastAPIRequest
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

try:
    from auth import _current_user, _require_csrf, _db
except ModuleNotFoundError:
    from .auth import _current_user, _require_csrf, _db

router = APIRouter(prefix="/api/v1/sports-paper", tags=["sports-paper"])

SUPPORTED_SPORTS = {"nba", "nfl", "ncaaf"}
ALLOWED_RESULTS = {"PENDING", "WIN", "LOSS", "VOID"}
TEXT_FIELDS = {
    "eventId": 120, "researchEventId": 120, "event": 240,
    "selection": 240, "selectionName": 240, "market": 80,
    "marketKey": 40, "best_book": 120, "gameStatus": 80,
    "gameStart": 48, "playerName": 120, "stat": 80,
    "propSource": 40,
}
NUMBER_FIELDS = {
    "point", "best_odds", "market_fair_probability",
    "market_price_gap_pct", "books_compared", "consensus_books",
}
SLIP_TEXT_FIELDS = {
    "id": 96, "kind": 32, "createdAt": 48, "settledAt": 48,
    "settlementNote": 240, "signature": 4000,
}


def _finite_number(value: Any):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clean_leg(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Every sports practice leg must be an object")
    clean = {}
    for key, limit in TEXT_FIELDS.items():
        value = raw.get(key)
        if value is not None:
            clean[key] = str(value).strip()[:limit]
    for key in NUMBER_FIELDS:
        if key in raw:
            value = _finite_number(raw.get(key))
            if value is not None:
                clean[key] = value
    if "manualEntry" in raw:
        clean["manualEntry"] = bool(raw["manualEntry"])
    return clean


def sanitize_history(history: Any) -> list[dict]:
    """Keep a bounded, non-executable account record; discard unknown fields."""
    if not isinstance(history, list) or len(history) > 100:
        raise ValueError("Sports practice history must contain at most 100 slips")
    cleaned = []
    seen = set()
    for raw in history:
        if not isinstance(raw, dict):
            raise ValueError("Every sports practice slip must be an object")
        slip_id = str(raw.get("id") or "").strip()[:96]
        sport = str(raw.get("sport") or "").strip().lower()
        if not slip_id:
            raise ValueError("Every sports practice slip needs an ID")
        if sport not in SUPPORTED_SPORTS:
            raise ValueError("Unsupported sport in practice history")
        if slip_id in seen:
            continue
        seen.add(slip_id)
        raw_legs = raw.get("legs")
        if not isinstance(raw_legs, list) or not 1 <= len(raw_legs) <= 10:
            raise ValueError("Each practice slip must contain 1 to 10 legs")
        result = str(raw.get("result") or "PENDING").strip().upper()
        if result not in ALLOWED_RESULTS:
            result = "PENDING"
        item = {"id": slip_id, "sport": sport, "result": result}
        for key, limit in SLIP_TEXT_FIELDS.items():
            if key == "id":
                continue
            value = raw.get(key)
            if value is not None:
                item[key] = str(value).strip()[:limit]
        item["kind"] = item.get("kind", "practice")
        item["legs"] = [_clean_leg(leg) for leg in raw_legs]
        leg_results = raw.get("legResults")
        if isinstance(leg_results, list):
            item["legResults"] = [
                str(value).upper()[:12] for value in leg_results[:10]
                if value is not None
            ]
        for key in ("stake", "combined", "estimatedReturn"):
            if key in raw:
                value = _finite_number(raw.get(key))
                if value is not None and value >= 0:
                    item[key] = value
        cleaned.append(item)
    return cleaned


class SportsHistoryBody(BaseModel):
    history: list[dict] = Field(default_factory=list, max_length=100)


def _entitlement(conn, user):
    if user.get("is_owner"):
        return "insane"
    grant = conn.execute(
        "SELECT plan FROM app_membership_grants WHERE user_id=%s AND (expires_at IS NULL OR expires_at>now())",
        (user["id"],),
    ).fetchone()
    if grant:
        return grant[0]
    billing = conn.execute(
        "SELECT plan,status FROM app_billing_accounts WHERE user_id=%s",
        (user["id"],),
    ).fetchone()
    if billing and billing[1] in ("active", "trialing") and billing[0] in ("standard", "premium", "insane"):
        return billing[0]
    return "free"


def _require_premium_sports(conn, user):
    plan = _entitlement(conn, user)
    if plan not in ("premium", "insane"):
        raise HTTPException(
            status_code=403,
            detail="Sports practice history is available with Premium or Insane.",
        )
    return plan


@router.get("/history")
def get_sports_practice_history(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        _require_premium_sports(conn, user)
        row = conn.execute(
            "SELECT history FROM obsidian_member_sports_paper_history WHERE user_id=%s",
            (user["id"],),
        ).fetchone()
    return {"ok": True, "history": row[0] if row else [], "mode": "PAPER_ONLY"}


@router.put("/history")
def save_sports_practice_history(
    body: SportsHistoryBody,
    request: FastAPIRequest,
    x_csrf_token: str | None = Header(default=None),
):
    _require_csrf(request, x_csrf_token)
    try:
        history = sanitize_history(body.history)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    user = _current_user(request)
    with _db() as conn:
        _require_premium_sports(conn, user)
        conn.execute(
            """
            INSERT INTO obsidian_member_sports_paper_history(user_id,history,updated_at)
            VALUES(%s,%s,now())
            ON CONFLICT(user_id) DO UPDATE
              SET history=EXCLUDED.history,updated_at=now()
            """,
            (user["id"], Jsonb(history)),
        )
    return {
        "ok": True,
        "saved": len(history),
        "mode": "PAPER_ONLY",
        "message": "Practice history synced to this account.",
    }
