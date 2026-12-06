"""Three-brain, two-sided snipe adjudication for the Multi Scanner.

This module is deliberately pure: it does not fetch data, place orders, or mutate
the paper ledger. Callers must supply independently sourced, timestamped evidence.
Evidence strength is not a calibrated probability of winning.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, Iterable, Optional, Tuple

SIDES = ("UP", "DOWN")
STATUSES = ("CONFIRMED", "RISKY", "NONE")
MAX_CONFIRM_FLIP_RISK = 59
MIN_CONFIRM_CONFIDENCE = 60.0
MIN_RISKY_CONFIDENCE = 50.0


def _side(value: Any) -> Optional[str]:
    value = str(value or "").strip().upper()
    return value if value in SIDES else None


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        if result != result or result in (float("inf"), float("-inf")):
            return default
        return max(0.0, min(100.0, result))
    except (TypeError, ValueError):
        return default


def _brain(name: str, report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    report = report or {}
    available = bool(report.get("available", True))
    side = _side(report.get("side")) if available else None
    confidence = _number(report.get("confidence"), 0.0) if side else 0.0
    return {
        "name": name,
        "available": available,
        "side": side,
        "confidence": confidence,
        "fresh": bool(report.get("fresh", available)),
        "reasons": [str(x)[:120] for x in (report.get("reasons") or [])[:4]],
    }


def contract_quality(contract: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
    """Require an executable, fresh contract quote before confirming a snipe."""
    contract = contract or {}
    try:
        bid = float(contract["bid"])
        ask = float(contract["ask"])
        depth = float(contract.get("depth_usd", 0.0))
        age = float(contract.get("quote_age_seconds", 999999.0))
    except (KeyError, TypeError, ValueError):
        return False, "contract bid/ask/depth unavailable"
    if not (0.0 < bid <= ask <= 1.0):
        return False, "invalid or crossed contract market"
    if age > float(contract.get("max_quote_age_seconds", 5.0)):
        return False, "contract quote stale"
    if depth < float(contract.get("min_depth_usd", 1000.0)):
        return False, "contract depth below minimum"
    spread_pct = (ask - bid) / max(ask, 1e-9) * 100.0
    if spread_pct > float(contract.get("max_spread_pct", 2.5)):
        return False, "contract spread too wide"
    return True, "contract quote fresh and executable"


def adjudicate_side(
    side: str,
    brains: Iterable[Dict[str, Any]],
    *,
    flip_risk: float,
    contract_ok: bool,
    contract_reason: str,
    legacy_gate_passed: bool,
) -> Dict[str, Any]:
    """Adjudicate one direction without allowing majority vote to bypass safety."""
    voters = [b for b in brains if b["available"] and b["fresh"] and b["side"] == side]
    opposing = [b for b in brains if b["available"] and b["fresh"] and b["side"] not in (None, side)]
    votes = len(voters)
    confidence = sum(b["confidence"] for b in voters) / votes if votes else 0.0
    # Evidence score rises with independent agreement; it is not a win probability.
    evidence_score = (max(0.0, min(100.0, round(
        50.0 + (votes - 1) * 10.0 + (confidence - 50.0) * 0.5 - len(opposing) * 10.0
    ))) if votes else 0.0)
    risk = _number(flip_risk, 100.0)
    reasons = []
    if votes:
        reasons.append(f"{votes}/3 independent brains support {side}")
    if opposing:
        reasons.append(f"{len(opposing)} brain(s) disagree")
    if not contract_ok:
        reasons.append(contract_reason)
    if not legacy_gate_passed:
        reasons.append("existing entry confirmation/safety gate not passed")
    if risk >= 65:
        reasons.append(f"flip risk elevated ({risk:.0f}/100)")
    if votes >= 2 and confidence >= MIN_CONFIRM_CONFIDENCE and risk < 60 and contract_ok and legacy_gate_passed:
        status = "CONFIRMED"
        label = f"CONFIRM SNIPE — {side}"
    elif votes >= 1 and confidence >= MIN_RISKY_CONFIDENCE:
        status = "RISKY"
        label = f"SNIPE RISKY — {side}"
    else:
        status = "NONE"
        label = "NO SNIPE"
    return {
        "side": side,
        "status": status,
        "label": label,
        "votes": votes,
        "confidence": round(confidence, 1),
        "evidence_score": evidence_score,
        "flip_risk": round(risk, 1),
        "reasons": reasons,
        "supporting_brains": [b["name"] for b in voters],
        "opposing_brains": [b["name"] for b in opposing],
    }


def adjudicate_snipes(
    orderflow: Optional[Dict[str, Any]],
    chart: Optional[Dict[str, Any]],
    contract_brain: Optional[Dict[str, Any]],
    *,
    up_contract: Optional[Dict[str, Any]],
    down_contract: Optional[Dict[str, Any]],
    up_flip_risk: float,
    down_flip_risk: float,
    legacy_gate_passed: bool,
) -> Dict[str, Any]:
    """Return independent UP and DOWN results plus a concise overall call.

    Brain 1: Coinbase/CoinGlass order-flow and derivatives evidence.
    Brain 2: Binance candles/depth and TradingView-style chart evidence.
    Brain 3: Polymarket contract-market evidence.
    """
    brains = [
        _brain("ORDERFLOW", orderflow),
        _brain("CHART", chart),
        _brain("CONTRACT", contract_brain),
    ]
    up_ok, up_reason = contract_quality(up_contract)
    down_ok, down_reason = contract_quality(down_contract)
    up = adjudicate_side(
        "UP", brains, flip_risk=up_flip_risk, contract_ok=up_ok,
        contract_reason=up_reason, legacy_gate_passed=legacy_gate_passed,
    )
    down = adjudicate_side(
        "DOWN", brains, flip_risk=down_flip_risk, contract_ok=down_ok,
        contract_reason=down_reason, legacy_gate_passed=legacy_gate_passed,
    )
    rank = {"CONFIRMED": 3, "RISKY": 2, "NONE": 1}
    best = max((up, down), key=lambda item: (rank[item["status"]], item["votes"], item["confidence"], -item["flip_risk"]))
    if up["status"] == down["status"] == "NONE":
        overall = "NO SNIPE"
    elif up["status"] == down["status"] == "CONFIRMED":
        overall = "BOTH SIDES CONFIRMED — REVIEW CONTRACTS"
    else:
        overall = best["label"]
    return {
        "brains": brains,
        "up": up,
        "down": down,
        "overall": overall,
        "evidence_is_probability": False,
    }



def adjudicate_initial_call(tech: Dict[str, Any], exchange: Optional[Dict[str, Any]],
                            two_sided: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Four-source majority for the initial market call; unavailable feeds abstain.

    The four independent inputs are reference-chart structure, Binance spot
    flow/book, Coinbase spot flow/book, and Polymarket's two outcome-contract tape.
    A directional call requires at least three of four fresh brains to agree.
    """
    tech = tech or {}
    exchange = exchange or {}
    two_sided = two_sided or {}
    up_votes = int(tech.get("up_votes", 0) or 0)
    down_votes = int(tech.get("down_votes", 0) or 0)
    chart_side = ("UP" if up_votes > down_votes and up_votes >= 3 else
                  "DOWN" if down_votes > up_votes and down_votes >= 3 else None)
    chart_report = {
        "available": True, "fresh": True, "side": chart_side,
        "confidence": min(95.0, 55.0 + max(up_votes, down_votes) * 7.0) if chart_side else 0.0,
        "reasons": [f"reference chart votes UP {up_votes}/5 · DOWN {down_votes}/5"],
    }

    trade_age = exchange.get("trade_age")
    book_age = exchange.get("book_age")
    quote_age = exchange.get("quote_age")
    try:
        exchange_fresh = (bool(exchange.get("stream_connected"))
            and int(exchange.get("trade_count", 0) or 0) >= 3
            and trade_age is not None and float(trade_age) <= 3.0
            and book_age is not None and float(book_age) <= 3.0
            and quote_age is not None and float(quote_age) <= 3.0)
    except (TypeError, ValueError):
        exchange_fresh = False
    net = float(exchange.get("net_flow_pct", 0) or 0)
    imbalance = float(exchange.get("validated_imbalance", exchange.get("imbalance", 0)) or 0)
    binance_side = ("UP" if net >= 12 and imbalance >= 0.04 else
                    "DOWN" if net <= -12 and imbalance <= -0.04 else None)
    spoof_side = _side(exchange.get("spoof_side"))
    spoof_risk = _number(exchange.get("spoof_risk", 0), 0.0)
    if not exchange_fresh:
        binance_side = None
    elif spoof_side == binance_side and spoof_risk >= 65:
        binance_side = None
    binance_report = {
        "available": exchange_fresh, "fresh": exchange_fresh, "side": binance_side,
        "confidence": min(95.0, 60.0 + min(20.0, abs(net) * 0.35)
                          + min(15.0, abs(imbalance) * 100.0)) if binance_side else 0.0,
        "reasons": [f"Binance spot flow {net:+.1f}% · validated book imbalance {imbalance:+.2f}"
                    + (f" · spoof guard rejected {spoof_side} wall ({spoof_risk:.0f}/100)" if spoof_side == ("UP" if net >= 12 else "DOWN") and spoof_risk >= 65 else "")],
    }

    snipe_brains = {str(item.get("name", "")).upper(): item
                    for item in (two_sided.get("brains") or [])}
    coinbase_report = dict(snipe_brains.get("ORDERFLOW") or
                           {"available": False, "fresh": False, "side": None, "confidence": 0})
    contract_report = dict(snipe_brains.get("CONTRACT") or
                           {"available": False, "fresh": False, "side": None, "confidence": 0})
    brains = [
        _brain("CHART", chart_report),
        _brain("BINANCE", binance_report),
        _brain("COINBASE", coinbase_report),
        _brain("POLYMARKET", contract_report),
    ]
    active = [item for item in brains if item["available"] and item["fresh"] and item["side"]]
    up_count = sum(item["side"] == "UP" for item in active)
    down_count = sum(item["side"] == "DOWN" for item in active)
    # The four-brain 3-of-4 majority is secondary confirmation, not a gate
    # on publishing the fast initial directional forecast. Stale/abstaining
    # brains do not count as votes; at least three fresh brains must agree.
    # The caller can still publish a provisional technical/adaptive call sooner.
    # Entry permission remains separately gated by the stricter entry protections.
    side = "UP" if up_count >= 3 else (
        "DOWN" if down_count >= 3 else None)
    count = max(up_count, down_count)
    active_count = len(active)
    label = (f"SECONDARY 3-OF-4 BRAIN CONFIRMATION {side} · {count}/4 FRESH BRAINS" if side else
             f"NO 3-OF-4 BRAIN CONFIRMATION · UP {up_count}/4 / DOWN {down_count}/4")
    return {
        "side": side, "consensus": side is not None, "label": label,
        "votes": count, "up_votes": up_count, "down_votes": down_count,
        "active_brains": len(active), "brains": brains,
        "evidence_is_probability": False,
    }

def settled_brain_score(vote: Optional[str], winning_side: str) -> Dict[str, Any]:
    """Return a transparent per-brain settled result for the learning ledger."""
    vote = _side(vote)
    winner = _side(winning_side)
    if not vote or not winner:
        return {"scored": False, "result": "UNSCORED"}
    return {"scored": True, "result": "WIN" if vote == winner else "LOSS"}

def build_trade_guidance(side, book, tech, exchange, brain, *,
                         min_ask=0.25, max_ask=0.75,
                         max_spread_pct=2.5, min_depth_usd=1000.0):
    """Fail-closed contract entry/exit guide; percentages are evidence checks, not odds."""
    side = _side(side)
    if not side:
        return {"side": None, "entry_ready": False, "entry_status": "WAIT",
                "buy_evidence_pct": 0, "sell_pressure_pct": 0,
                "hold_support_pct": 0, "reasons": ["direction unavailable"],
                "target_prices": {}, "percentages_are_probabilities": False}
    book, tech, exchange, brain = book or {}, tech or {}, exchange or {}, brain or {}
    def num(value, default=0.0):
        try:
            result = float(value)
            return result if result == result and abs(result) != float("inf") else default
        except (TypeError, ValueError):
            return default
    bid, ask = num(book.get("bid"), -1), num(book.get("ask"), -1)
    depth, spread = num(book.get("depth"), 0), num(book.get("spread"), float("inf"))
    valid_quote = 0 < bid <= ask < 1
    spread_pct = spread / ask * 100 if ask > 0 else float("inf")
    tech_side, score = _side(tech.get("side")), abs(num(tech.get("score"), 0))
    sign = 1 if side == "UP" else -1
    net = num(exchange.get("net_flow_pct"), 0)
    imbalance = num(exchange.get("validated_imbalance", exchange.get("imbalance")), 0)
    trade_age, book_age, quote_age = (num(exchange.get(k), 999999) for k in
                                      ("trade_age", "book_age", "quote_age"))
    exchange_fresh = (bool(exchange.get("stream_connected"))
        and int(num(exchange.get("trade_count"), 0)) >= 3
        and trade_age <= 3 and book_age <= 3 and quote_age <= 3)
    votes = int(num(brain.get("votes"), 0))
    brain_ok = str(brain.get("status", "")).upper() == "CONFIRMED" and votes >= 2
    flip_risk = _number(brain.get("flip_risk", 100), 100)
    checks = [
        tech_side == side and score >= 4,
        bool(book.get("fresh")),
        valid_quote,
        valid_quote and min_ask <= ask <= max_ask,
        valid_quote and spread_pct <= max_spread_pct,
        depth >= min_depth_usd,
        exchange_fresh,
        net * sign >= 12,
        imbalance * sign >= 0.04,
        brain_ok,
        flip_risk < 60,
    ]
    labels = [
        "directional chart evidence not aligned", "order book stale or unavailable",
        "invalid or missing executable quote", "contract ask outside approved entry band",
        "spread exceeds limit", "order-book depth below minimum",
        "exchange tape/book/quote is stale or too thin",
        "aggressive trade flow does not confirm direction",
        "validated book imbalance does not confirm direction",
        "independent snipe confirmation not passed", "flip risk too high",
    ]
    reasons = [label for passed, label in zip(checks, labels) if not passed]
    targets = {}
    for roi in (1, 5, 10, 15, 20, 30):
        target = ask * (1 + roi / 100) if valid_quote else None
        targets[str(roi)] = round(target, 6) if target is not None and target < 0.99 else None
    opposite = -sign
    sell_checks = [
        net * opposite >= 12, imbalance * opposite >= 0.04,
        tech_side == ("DOWN" if side == "UP" else "UP"),
        str(brain.get("status", "")).upper() == "CONFIRMED"
        and _side(brain.get("side")) == ("DOWN" if side == "UP" else "UP"),
    ]
    hold_checks = [
        tech_side == side and score >= 4, exchange_fresh, net * sign >= 12,
        imbalance * sign >= 0.04, brain_ok, flip_risk < 40,
        depth >= min_depth_usd, valid_quote and spread_pct <= max_spread_pct,
    ]
    ready = all(checks)
    return {
        "side": side, "entry_ready": ready,
        "entry_status": "BUY READY" if ready else "WAIT · SAFETY GATE",
        "buy_evidence_pct": round(100 * sum(checks) / len(checks)),
        "sell_pressure_pct": round(100 * sum(sell_checks) / len(sell_checks)),
        "hold_support_pct": round(100 * sum(hold_checks) / len(hold_checks)),
        "reference_bid": round(bid, 6) if valid_quote else None,
        "reference_ask": round(ask, 6) if valid_quote else None,
        "buy_limit_price": round(ask, 6) if ready else None,
        "protective_stop_price": round(max(0.01, ask * 0.86), 6) if valid_quote else None,
        "target_prices": targets, "flip_risk": round(flip_risk, 1),
        "reasons": reasons[:6], "percentages_are_probabilities": False,
    }
