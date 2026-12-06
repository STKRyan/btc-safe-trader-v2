"""Six isolated Jarvis paper-trading accounts and strategy-specific decision gates.

Historical trades are retained. Account creation establishes a clean performance
baseline without deleting prior evidence. This module never places live orders.
"""
from __future__ import annotations

STRATEGIES = ("initial", "risky", "scalp", "snipe", "flip", "hold")
STARTING_BALANCE_USD = 100.0
PROFIT_GOAL_USD = 500.0
MIN_STAKE_USD = 10.0
MAX_STAKE_USD = 50.0


def ensure_accounts(conn, user_ids):
    conn.execute("""
      CREATE TABLE IF NOT EXISTS jarvis_strategy_accounts (
        user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        strategy TEXT NOT NULL CHECK (strategy IN ('initial','risky','scalp','snipe','flip','hold')),
        starting_balance NUMERIC(14,2) NOT NULL DEFAULT 100.00,
        profit_goal NUMERIC(14,2) NOT NULL DEFAULT 500.00,
        baseline_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY(user_id,strategy)
      )
    """)
    conn.execute("""
      CREATE TABLE IF NOT EXISTS jarvis_strategy_account_events (
        id BIGSERIAL PRIMARY KEY,
        user_id UUID NOT NULL,
        strategy TEXT NOT NULL,
        position_id UUID NOT NULL,
        asset TEXT NOT NULL,
        pnl NUMERIC(16,8) NOT NULL,
        outcome TEXT NOT NULL,
        exit_reason TEXT,
        recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE(user_id,strategy,position_id)
      )
    """)
    conn.execute("""CREATE INDEX IF NOT EXISTS jarvis_strategy_account_events_stats_idx
      ON jarvis_strategy_account_events(user_id,strategy,recorded_at DESC)""")
    for user_id in user_ids:
        for strategy in STRATEGIES:
            conn.execute("""
              INSERT INTO jarvis_strategy_accounts(user_id,strategy)
              VALUES(%s,%s) ON CONFLICT(user_id,strategy) DO NOTHING
            """, (user_id, strategy))


def sync_closed_positions(conn):
    """Idempotently import post-baseline closes into the matching isolated ledger."""
    conn.execute("""
      INSERT INTO jarvis_strategy_account_events
        (user_id,strategy,position_id,asset,pnl,outcome,exit_reason)
      SELECT p.user_id, lower(p.strategy), p.id, p.asset,
             COALESCE(p.realized_pnl,0),
             COALESCE(p.outcome, CASE WHEN p.realized_pnl>0 THEN 'WIN'
                                      WHEN p.realized_pnl<0 THEN 'LOSS' ELSE 'TIE' END),
             p.exit_reason
      FROM obsidian_member_paper_positions p
      JOIN jarvis_strategy_accounts a
        ON a.user_id=p.user_id AND a.strategy=lower(p.strategy)
      WHERE p.status='CLOSED' AND p.closed_at >= a.baseline_at
        AND lower(p.strategy)=ANY(%s)
      ON CONFLICT(user_id,strategy,position_id) DO NOTHING
    """, (list(STRATEGIES),))


def account_snapshot(conn, user_id, strategy):
    strategy = str(strategy or "").lower()
    if strategy not in STRATEGIES:
        raise ValueError("unknown Jarvis strategy")
    row = conn.execute("""
      SELECT a.starting_balance,a.profit_goal,
             COALESCE(sum(e.pnl),0),
             count(e.id),
             count(e.id) FILTER (WHERE e.outcome='WIN'),
             count(e.id) FILTER (WHERE e.outcome='LOSS'),
             count(e.id) FILTER (WHERE e.outcome='FLIP'),
             count(e.id) FILTER (WHERE e.outcome='TIE')
      FROM jarvis_strategy_accounts a
      LEFT JOIN jarvis_strategy_account_events e
        ON e.user_id=a.user_id AND e.strategy=a.strategy
      WHERE a.user_id=%s AND a.strategy=%s
      GROUP BY a.user_id,a.strategy
    """, (user_id, strategy)).fetchone()
    if not row:
        return None
    start, goal, pnl, trades, wins, losses, flips, ties = row
    start, goal, pnl = float(start), float(goal), float(pnl)
    balance = start + pnl
    decisive = int(wins or 0) + int(losses or 0)
    return {
        "strategy": strategy.upper(), "starting_balance": round(start, 2),
        "balance": round(balance, 2), "realized_pnl": round(pnl, 2),
        "profit_goal": goal, "goal_progress_pct": round(max(0, pnl) / goal * 100, 1),
        "goal_reached": pnl >= goal, "settled_trades": int(trades or 0),
        "wins": int(wins or 0), "losses": int(losses or 0),
        "flips": int(flips or 0), "ties": int(ties or 0),
        "win_rate_pct": round(100 * int(wins or 0) / decisive, 1) if decisive else None,
    }


def stake_for_account(snapshot):
    """10-50 USD, limited to 10% of that strategy's current paper balance."""
    if not snapshot:
        return None
    balance = float(snapshot["balance"])
    available = balance * 0.10
    stake = min(MAX_STAKE_USD, available)
    if balance < MIN_STAKE_USD or stake < MIN_STAKE_USD:
        return None
    return round(stake, 2)


def streak_review(outcomes):
    """Newest-first outcome sequence; flips/ties neither inflate nor erase a streak."""
    current = 0
    for outcome in outcomes:
        outcome = str(outcome or "").upper()
        if outcome == "WIN":
            current += 1
        elif outcome == "LOSS":
            break
    best = run = 0
    for outcome in reversed(outcomes):
        outcome = str(outcome or "").upper()
        if outcome == "WIN":
            run += 1
            best = max(best, run)
        elif outcome == "LOSS":
            run = 0
    return {"current_win_streak": current, "best_win_streak": best}


def strategy_gate(strategy, evidence, *, previous_direction=None):
    """Strategy-owned acceptance rules; shared Jarvis safety review remains mandatory."""
    strategy = str(strategy or "").lower()
    if strategy not in STRATEGIES or not isinstance(evidence, dict):
        return False, "unknown_strategy_or_missing_evidence"
    direction = str(evidence.get("direction") or "").upper()
    if direction not in ("UP", "DOWN"):
        return False, "no_direction"
    consensus = evidence.get("brain_consensus") or {}
    votes = int(consensus.get("votes") or 0)
    score = float(evidence.get("evidence_score") or 0)
    if strategy == "initial":
        return (votes >= 2 and score >= 65, "three_brain_majority" if votes >= 2 and score >= 65 else "initial_majority_required")
    if strategy == "risky":
        # Higher-risk does not mean lower-quality: demand unanimous available brains.
        ok = votes >= 3 and score >= 85 and not (evidence.get("secondary_veto") or {}).get("high_impact_news_risk")
        return ok, "unanimous_high_quality_setup" if ok else "risky_requires_3_brain_85_quality"
    if strategy == "scalp":
        ok = votes >= 2 and score >= 80 and int(evidence.get("timeframe_minutes") or 0) in (5, 15)
        return ok, "fast_market_setup" if ok else "scalp_fast_confluence_required"
    if strategy == "snipe":
        ok = bool(evidence.get("snipe_candidate")) and votes >= 2 and score >= 75
        return ok, "sweep_trigger_confirmed" if ok else "snipe_trigger_missing"
    if strategy == "flip":
        ok = previous_direction in ("UP", "DOWN") and direction != previous_direction and votes >= 2 and score >= 80
        return ok, "confirmed_direction_reversal" if ok else "no_confirmed_prior_direction_reversal"
    if strategy == "hold":
        structure = (((evidence.get("brain1") or {}).get("shared_evidence") or {})
                     .get("binance_flow") or {}).get("market_structure") or {}
        trend = str(structure.get("trend") or "").upper()
        ok = int(evidence.get("timeframe_minutes") or 0) in (60, 240) and votes >= 2 and score >= 80 and trend == direction
        return ok, "higher_timeframe_trend_aligned" if ok else "hold_needs_aligned_1h_4h_structure"
    return False, "no_strategy_rule"
