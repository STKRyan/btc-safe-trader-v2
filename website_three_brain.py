"""Shared-evidence three-brain adjudication for the Obsidian practice worker.

The brains use different analysis methods but receive the same timestamped
evidence packet. Scores are evidence-quality filters, not win probabilities.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable


SIDES = {"UP", "DOWN"}


def _side(report: Dict[str, Any]) -> str | None:
    value = str(report.get("side") or report.get("decision") or report.get("direction") or "").upper()
    return value if value in SIDES else None


def _quality(report: Dict[str, Any]) -> float:
    for key in ("evidence_quality", "confidence", "evidence_score"):
        try:
            value = float(report.get(key) or 0)
            if 0 <= value <= 100:
                return value
        except (TypeError, ValueError):
            pass
    return 0.0


def build_context_brain(coinbase: Dict[str, Any] | None,
                        okx: Dict[str, Any] | None,
                        existing_bots: Dict[str, Any] | None) -> Dict[str, Any]:
    """Brain 3: independent cross-venue and existing-bot consensus."""
    sources = []
    for name, report, side_key in (
        ("COINBASE", coinbase or {}, "decision"),
        ("OKX", okx or {}, "direction"),
        ("EXISTING_BOTS", existing_bots or {}, "side"),
    ):
        report = report or {}
        side = str(report.get(side_key) or "").upper()
        available = bool(report.get("available", side in SIDES)) and bool(report.get("fresh", True))
        if not available or side not in SIDES:
            continue
        quality = _quality(report)
        if name == "OKX" and quality == 0:
            try:
                flow = abs(float(report.get("flow_pct") or 0))
                imbalance = abs(float(report.get("book_imbalance") or 0))
                quality = min(95.0, 70.0 + min(20.0, flow * 0.6 + imbalance * 80.0))
            except (TypeError, ValueError):
                quality = 70.0
        sources.append({"name": name, "side": side, "confidence": round(quality, 1)})

    up = [source for source in sources if source["side"] == "UP"]
    down = [source for source in sources if source["side"] == "DOWN"]
    if len(up) == len(down) or max(len(up), len(down)) < 2:
        return {
            "name": "CROSS-VENUE + BOT CONTEXT",
            "available": False,
            "fresh": bool(sources),
            "side": None,
            "confidence": 0.0,
            "evidence_quality": 0.0,
            "source_count": len(sources),
            "sources": sources,
            "reason": "Fewer than two independent context sources agree",
        }
    supporters = up if len(up) > len(down) else down
    side = "UP" if len(up) > len(down) else "DOWN"
    confidence = sum(source["confidence"] for source in supporters) / len(supporters)
    return {
        "name": "CROSS-VENUE + BOT CONTEXT",
        "available": True,
        "fresh": True,
        "side": side,
        "confidence": round(confidence, 1),
        "evidence_quality": round(confidence, 1),
        "source_count": len(sources),
        "support_count": len(supporters),
        "sources": sources,
        "reason": f"{len(supporters)}/{len(sources)} independent context sources support {side}",
    }


def adjudicate_three_brains(brain1: Dict[str, Any],
                            brain2: Dict[str, Any],
                            brain3: Dict[str, Any]) -> Dict[str, Any]:
    """Require a fresh 2-of-3 majority; unavailable brains abstain."""
    reports = [brain1 or {}, brain2 or {}, brain3 or {}]
    active = []
    for report in reports:
        side = _side(report)
        if report.get("available") and report.get("fresh", True) and side:
            active.append({
                "name": str(report.get("name") or "BRAIN"),
                "side": side,
                "confidence": _quality(report),
            })
    up = [report for report in active if report["side"] == "UP"]
    down = [report for report in active if report["side"] == "DOWN"]
    if max(len(up), len(down)) < 2 or len(up) == len(down):
        return {
            "confirmed": False,
            "direction": None,
            "votes": max(len(up), len(down)),
            "active_brains": len(active),
            "up_votes": len(up),
            "down_votes": len(down),
            "evidence_score": 0.0,
            "brains": active,
            "evidence_is_probability": False,
            "reason": f"No 2-of-3 majority · UP {len(up)} / DOWN {len(down)}",
        }
    supporters = up if len(up) > len(down) else down
    side = "UP" if len(up) > len(down) else "DOWN"
    score = sum(report["confidence"] for report in supporters) / len(supporters)
    return {
        "confirmed": True,
        "direction": side,
        "votes": len(supporters),
        "active_brains": len(active),
        "up_votes": len(up),
        "down_votes": len(down),
        "evidence_score": round(score, 1),
        "brains": active,
        "evidence_is_probability": False,
        "reason": f"{len(supporters)}/3 brains agree on {side}",
    }
