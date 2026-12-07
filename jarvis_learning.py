"""Persistent, strategy-specific Jarvis learning journal for paper decisions.

Records immutable entry evidence and separately scored exits. FLIP exits are
reported as their own category; they never rewrite the original direction.
"""
from __future__ import annotations

STRATEGIES = ("INITIAL", "RISKY", "SNIPE", "SCALP", "FLIP", "HOLD")
ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")


def classify_outcome(net_return_pct: float, exit_reason: str | None = None) -> str:
    if str(exit_reason or "").upper() in {"CONFIRMED_REVERSAL_EXIT", "FLIP_EXIT", "MEMBER_FLIPPED"}:
        return "FLIP"
    value = float(net_return_pct)
    return "WIN" if value > 0 else ("LOSS" if value < 0 else "TIE")


def market_structure(closes, highs=None, lows=None):
    """Classify recent swing structure without pretending it is predictive."""
    values = [float(x) for x in (closes or []) if x is not None]
    if len(values) < 8:
        return {"structure": "INSUFFICIENT_DATA", "trend": "UNKNOWN"}
    highs = [float(x) for x in (highs or values)]
    lows = [float(x) for x in (lows or values)]
    # Compare two completed four-candle windows; caller supplies closed candles.
    older_high, newer_high = max(highs[-8:-4]), max(highs[-4:])
    older_low, newer_low = min(lows[-8:-4]), min(lows[-4:])
    hh, hl = newer_high > older_high, newer_low > older_low
    lh, ll = newer_high < older_high, newer_low < older_low
    if hh and hl:
        structure, trend = "HH_HL", "UP"
    elif lh and ll:
        structure, trend = "LH_LL", "DOWN"
    elif hh and ll:
        structure, trend = "EXPANSION", "VOLATILE"
    elif lh and hl:
        structure, trend = "CONTRACTION", "RANGE"
    else:
        structure, trend = "MIXED", "RANGE"
    return {"structure": structure, "trend": trend,
            "higher_high": hh, "higher_low": hl,
            "lower_high": lh, "lower_low": ll}


def ensure_schema(conn):
    conn.execute("""
      CREATE TABLE IF NOT EXISTS jarvis_strategy_journal (
        id BIGSERIAL PRIMARY KEY,
        user_id UUID NOT NULL,
        position_id UUID NOT NULL,
        asset TEXT NOT NULL,
        timeframe_minutes INTEGER NOT NULL,
        strategy TEXT NOT NULL,
        original_direction TEXT NOT NULL CHECK (original_direction IN ('UP','DOWN')),
        entry_price NUMERIC(24,10) NOT NULL,
        entry_evidence JSONB NOT NULL,
        entry_at TIMESTAMPTZ NOT NULL,
        exit_price NUMERIC(24,10),
        net_return_pct NUMERIC(12,6),
        outcome TEXT CHECK (outcome IN ('WIN','LOSS','FLIP','TIE')),
        exit_reason TEXT,
        settled_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
      )
    """)
    conn.execute("ALTER TABLE jarvis_strategy_journal DROP CONSTRAINT IF EXISTS jarvis_strategy_journal_strategy_check")
    conn.execute("""ALTER TABLE jarvis_strategy_journal ADD CONSTRAINT jarvis_strategy_journal_strategy_check
      CHECK (strategy IN ('INITIAL','RISKY','SNIPE','SCALP','FLIP','HOLD'))""")
    conn.execute("ALTER TABLE jarvis_strategy_journal DROP CONSTRAINT IF EXISTS jarvis_strategy_journal_user_id_position_id_key")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS jarvis_strategy_journal_identity_idx
      ON jarvis_strategy_journal(user_id, position_id, strategy)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS jarvis_strategy_journal_stats_idx
      ON jarvis_strategy_journal(user_id, strategy, settled_at DESC)
      WHERE settled_at IS NOT NULL""")
    conn.execute("""CREATE INDEX IF NOT EXISTS jarvis_strategy_journal_market_idx
      ON jarvis_strategy_journal(asset, timeframe_minutes, strategy, created_at DESC)""")
    # Do not add a restrictive CHECK constraint to the live positions table here.
    # Older deployments may contain valid historical strategy labels that are no
    # longer emitted by the current worker. Re-adding a narrow constraint makes
    # PostgreSQL reject the migration and prevents the entire paper engine from
    # starting. New entries are validated by the API/worker strategy allowlists;
    # preserve historical rows so stats and settlement remain readable.


def record_entry(conn, *, user_id, position_id, asset, timeframe, strategy,
                 direction, entry_price, evidence, entry_at):
    strategy = str(strategy or "INITIAL").upper()
    if strategy not in STRATEGIES:
        strategy = "INITIAL"
    from psycopg.types.json import Jsonb
    conn.execute("""
      INSERT INTO jarvis_strategy_journal
        (user_id,position_id,asset,timeframe_minutes,strategy,original_direction,
         entry_price,entry_evidence,entry_at)
      VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
      ON CONFLICT(user_id,position_id,strategy) DO NOTHING
    """, (user_id, position_id, str(asset).upper(), int(timeframe), strategy,
          str(direction).upper(), float(entry_price), Jsonb(evidence or {}), entry_at))


def record_exit(conn, *, user_id, position_id, exit_price, net_return_pct, exit_reason):
    row = conn.execute("""
      UPDATE jarvis_strategy_journal
      SET exit_price=%s,net_return_pct=%s,outcome=%s,exit_reason=%s,settled_at=now()
      WHERE user_id=%s AND position_id=%s AND settled_at IS NULL
      RETURNING outcome
    """, (float(exit_price), float(net_return_pct),
          classify_outcome(net_return_pct, exit_reason), str(exit_reason or ""),
          user_id, position_id)).fetchone()
    return row[0] if row else None


def strategy_stats(rows):
    """Pure helper: rows are newest-first (outcome,). FLIP/TIE are neutral."""
    outcomes = [str(row[0]).upper() for row in rows if row and row[0]]
    decisive = [x for x in outcomes if x in ("WIN", "LOSS")]
    wins = decisive.count("WIN")
    current = 0
    for outcome in outcomes:
        if outcome == "WIN":
            current += 1
        elif outcome == "LOSS":
            break
        # FLIP/TIE do not fabricate a win or a loss.
    best = run = 0
    for outcome in reversed(outcomes):
        if outcome == "WIN":
            run += 1
            best = max(best, run)
        elif outcome == "LOSS":
            run = 0
    return {
        "settled": len(outcomes), "wins": wins,
        "losses": decisive.count("LOSS"),
        "flips": outcomes.count("FLIP"), "ties": outcomes.count("TIE"),
        "win_rate_pct": round(100.0 * wins / len(decisive), 1) if decisive else None,
        "current_win_streak": current, "best_win_streak": best,
    }


def sync_closed_positions_to_journal(conn, user_id, asset=None):
    """Idempotently backfill missing settled journal rows from the preserved position ledger.

    The position ledger is the source of truth for closed paper trades. This repairs
    older records that were settled before a journal row existed without changing
    any existing journal entry or resetting a scoreboard.
    """
    params = [user_id]
    where = "p.user_id=%s AND p.status='CLOSED'"
    if asset:
        where += " AND upper(p.asset)=%s"
        params.append(str(asset).upper())
    cur = conn.execute(f"""
      INSERT INTO jarvis_strategy_journal
        (user_id,position_id,asset,timeframe_minutes,strategy,original_direction,
         entry_price,entry_evidence,entry_at,exit_price,net_return_pct,outcome,
         exit_reason,settled_at,created_at)
      SELECT p.user_id,p.id,upper(p.asset),p.timeframe_minutes,
             CASE WHEN lower(p.strategy)='mixed' THEN 'INITIAL'
                  ELSE upper(p.strategy) END,
             upper(p.direction),p.entry_price,COALESCE(p.reasoning,'{{}}'::jsonb),
             COALESCE(p.opened_at,p.created_at,now()),p.exit_price,p.net_return_pct,
             CASE
               WHEN upper(COALESCE(p.exit_reason,'')) IN
                    ('CONFIRMED_REVERSAL_EXIT','FLIP_EXIT','MEMBER_FLIPPED') THEN 'FLIP'
               WHEN upper(COALESCE(p.outcome,'')) IN ('WIN','LOSS','FLIP','TIE')
                    THEN upper(p.outcome)
               WHEN COALESCE(p.net_return_pct,0)>0 THEN 'WIN'
               WHEN COALESCE(p.net_return_pct,0)<0 THEN 'LOSS'
               ELSE 'TIE'
             END,
             COALESCE(p.exit_reason,''),COALESCE(p.closed_at,p.created_at,now()),
             COALESCE(p.created_at,now())
      FROM obsidian_member_paper_positions p
      WHERE {where}
        AND lower(p.strategy) IN ('initial','risky','snipe','scalp','flip','hold','mixed')
      ON CONFLICT(user_id,position_id,strategy) DO NOTHING
    """, tuple(params))
    return int(cur.rowcount or 0)


def strategy_learning_gate(conn, user_id, asset, timeframe, strategy, minimum_sample=10):
    """Use recent same-strategy paper outcomes; abstain from overfitting tiny samples."""
    rows = conn.execute("""
      SELECT outcome FROM jarvis_strategy_journal
      WHERE user_id=%s AND asset=%s AND timeframe_minutes=%s AND strategy=%s
        AND settled_at IS NOT NULL AND outcome IN ('WIN','LOSS')
      ORDER BY settled_at DESC LIMIT 20
    """, (user_id, str(asset).upper(), int(timeframe), str(strategy).upper())).fetchall()
    sample = len(rows)
    if sample < minimum_sample:
        return True, sample, None
    wins = sum(str(row[0]).upper() == "WIN" for row in rows)
    rate = 100.0 * wins / sample
    return rate >= 50.0, sample, round(rate, 1)


def load_strategy_stats(conn, user_id, asset=None):
    # Reconcile missing legacy settlements before reading market scoreboards.
    # Existing journal rows are immutable; inserts are idempotent and preserve outcomes.
    from jarvis_strategy_accounts import ensure_accounts
    ensure_accounts(conn, [user_id])
    sync_closed_positions_to_journal(conn, user_id, asset=asset)
    result = {}
    for strategy in STRATEGIES:
        params = [user_id, strategy]
        where = "j.user_id=%s AND j.settled_at IS NOT NULL AND j.strategy=%s"
        if strategy in ("SCALP", "SNIPE", "FLIP"):
            where += " AND j.settled_at >= a.display_reset_v2_at"
        if asset:
            where += " AND j.asset=%s"
            params.append(str(asset).upper())
        rows = conn.execute(
            f"SELECT j.outcome FROM jarvis_strategy_journal j "
            f"JOIN jarvis_strategy_accounts a ON a.user_id=j.user_id AND a.strategy=lower(j.strategy) "
            f"WHERE {where} ORDER BY j.settled_at DESC LIMIT 500",
            tuple(params),
        ).fetchall()
        result[strategy] = strategy_stats(rows)
    return result
