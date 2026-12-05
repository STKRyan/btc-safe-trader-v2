"""Separate, stricter decision policy for the Insane subscription engine.

This is a paper-entry gate, not an execution client. It requires different
evidence for snipes, scalps, whale-flow calls, and longer holds.
"""


def evaluate_insane_candidate(evidence, strategy):
    evidence = evidence or {}
    strategy = str(strategy or "").lower()
    timeframe = int(evidence.get("timeframe_minutes") or 0)
    consensus = evidence.get("brain_consensus") or {}
    votes = int(consensus.get("votes") or 0)
    score = float(evidence.get("evidence_score") or 0)
    venues = int(evidence.get("venue_confirmations") or 0)
    side = evidence.get("direction")
    chart = evidence.get("brain2") or {}
    micro = evidence.get("microstructure") or {}
    whale_confirmed = (
        bool(micro.get("large_print_book_confirmed"))
        and micro.get("directional_signal") == side
    )
    common = votes >= 2 and score >= 85 and venues >= 1 and side in ("UP", "DOWN")
    approved = False
    reason = "Insane engine evidence requirements not met"
    if strategy == "snipe":
        approved = common and timeframe == 5 and bool(evidence.get("snipe_candidate"))
        reason = "Fast sweep/reversal and multi-brain confirmation required"
    elif strategy == "scalp":
        approved = common and timeframe == 5 and bool(evidence.get("scalp_candidate"))
        reason = "Independent 5m scalp confluence required"
    elif strategy == "whale":
        approved = common and timeframe in (5, 15) and whale_confirmed
        reason = "Large-print flow must agree with concentrated book evidence"
    elif strategy == "hold":
        approved = (
            side in ("UP", "DOWN") and timeframe in (15, 60, 240)
            and votes >= 3 and score >= 88 and venues >= 1
        )
        reason = "Three-brain higher-horizon confirmation required"
    elif strategy == "mixed":
        for candidate in ("snipe", "whale", "scalp", "hold"):
            result = evaluate_insane_candidate(evidence, candidate)
            if result["approved"]:
                return {**result, "selected_strategy": candidate}
        reason = "No Insane strategy passed its own evidence requirements"
    return {
        "approved": bool(approved),
        "strategy": strategy,
        "selected_strategy": strategy if approved else None,
        "reason": reason,
        "evidence_is_probability": False,
    }
