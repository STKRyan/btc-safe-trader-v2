"""Persistent, strategy-specific Jarvis learning journal for paper decisions.

Records immutable entry evidence and separately scored exits. FLIP exits are
reported as their own category; they never rewrite the original direction.
"""
from __future__ import annotations

STRATEGIES = ("INITIAL", "RISKY", "SNIPE", "SCALP", "FLIP", "HOLD")
ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")


def classify_outcome(directional_return_pct: float, exit_reason: str | None = None) -> str:
    if str(exit_reason or "").upper() in {"CONFIRMED_REVERSAL_EXIT", "FLIP_EXIT", "MEMBER_FLIPPED"}:
        return "FLIP"
    value = float(directional_return_pct)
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
    conn.execute("""
      CREATE TABLE IF NOT EXISTS jarvis_market_observations (
        id BIGSERIAL PRIMARY KEY,
        asset TEXT NOT NULL,
        timeframe_minutes INTEGER NOT NULL,
        candle_bucket TIMESTAMPTZ NOT NULL,
        observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        reference_price NUMERIC(24,10),
        candidate_side TEXT CHECK (candidate_side IN ('UP','DOWN')),
        veto_reason TEXT NOT NULL,
        evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
        evaluation_due_at TIMESTAMPTZ NOT NULL,
        evaluation_price NUMERIC(24,10),
        up_return_pct NUMERIC(12,6),
        down_return_pct NUMERIC(12,6),
        candidate_return_pct NUMERIC(12,6),
        best_side TEXT CHECK (best_side IN ('UP','DOWN')),
        best_move_pct NUMERIC(12,6),
        missed_opportunity BOOLEAN,
        trade_taken BOOLEAN NOT NULL DEFAULT FALSE,
        evaluated_at TIMESTAMPTZ,
        UNIQUE(asset, timeframe_minutes, candle_bucket)
      )
    """)
    conn.execute("ALTER TABLE jarvis_market_observations ADD COLUMN IF NOT EXISTS trade_taken BOOLEAN NOT NULL DEFAULT FALSE")
    conn.execute("""CREATE INDEX IF NOT EXISTS jarvis_market_observations_review_idx
      ON jarvis_market_observations(asset, timeframe_minutes, evaluated_at DESC)""")
    # Do not add a restrictive CHECK constraint to the live positions table here.
    # Older deployments may contain valid historical strategy labels that are no
    # longer emitted by the current worker. Re-adding a narrow constraint makes
    # PostgreSQL reject the migration and prevents the entire paper engine from
    # starting. New entries are validated by the API/worker strategy allowlists;
    # preserve historical rows so stats and settlement remain readable.


def initial_reversal_pending(previous_direction, current_direction, votes, active_brains,
                             evidence_score, minimum_score=75.0):
    """Hold a reversal only until two independent brains form a strong majority."""
    previous = str(previous_direction or "").upper()
    current = str(current_direction or "").upper()
    if not previous or current not in ("UP", "DOWN") or current == previous:
        return False
    try:
        votes = int(votes or 0)
        active = int(active_brains or 0)
        score = float(evidence_score or 0)
    except (TypeError, ValueError):
        return True
    # A 2-of-3 majority is sufficient; unanimity is not required.
    return active < 2 or votes < 2 or votes <= active / 2 or score < float(minimum_score)


def counterfactual_market_move(reference_price, current_price, candidate_side=None, threshold_pct=0.20):
    """Evaluate a no-entry observation as a gross price move, never as realized P/L."""
    try:
        reference = float(reference_price)
        current = float(current_price)
    except (TypeError, ValueError):
        return None
    if reference <= 0 or current <= 0:
        return None
    up_return = (current / reference - 1.0) * 100.0
    down_return = (reference / current - 1.0) * 100.0
    best_side = "UP" if up_return >= down_return else "DOWN"
    best_move = max(up_return, down_return)
    candidate = str(candidate_side or "").upper()
    candidate_return = up_return if candidate == "UP" else down_return if candidate == "DOWN" else None
    missed = bool(best_move >= float(threshold_pct) and
                  (candidate_return is None or candidate_return <= 0))
    return {
        "up_return_pct": round(up_return, 6),
        "down_return_pct": round(down_return, 6),
        "candidate_return_pct": round(candidate_return, 6) if candidate_return is not None else None,
        "best_side": best_side,
        "best_move_pct": round(best_move, 6),
        "missed_opportunity": missed,
    }


def record_market_observation(conn, *, asset, timeframe, reference_price,
                              veto_reason, candidate_side=None, evidence=None):
    """Store one explainable no-trade review per asset/timeframe candle."""
    from psycopg.types.json import Jsonb
    asset = str(asset or "").upper()
    timeframe = int(timeframe)
    side = str(candidate_side or "").upper()
    if side not in ("UP", "DOWN"):
        side = None
    price = None
    try:
        price = float(reference_price) if reference_price is not None else None
        if price is not None and price <= 0:
            price = None
    except (TypeError, ValueError):
        price = None
    safe_evidence = evidence if isinstance(evidence, dict) else {}
    conn.execute("""
      INSERT INTO jarvis_market_observations
        (asset,timeframe_minutes,candle_bucket,observed_at,reference_price,
         candidate_side,veto_reason,evidence,evaluation_due_at)
      VALUES(
        %s,%s,
        to_timestamp(floor(extract(epoch FROM now())/(%s*60))*(%s*60)),
        now(),%s,%s,%s,%s,now()+(%s*interval '1 minute')
      )
      ON CONFLICT(asset,timeframe_minutes,candle_bucket) DO UPDATE SET
        observed_at=EXCLUDED.observed_at,
        reference_price=COALESCE(EXCLUDED.reference_price,jarvis_market_observations.reference_price),
        candidate_side=COALESCE(EXCLUDED.candidate_side,jarvis_market_observations.candidate_side),
        veto_reason=EXCLUDED.veto_reason,
        evidence=EXCLUDED.evidence,
        evaluation_due_at=EXCLUDED.evaluation_due_at
      WHERE jarvis_market_observations.evaluated_at IS NULL
    """, (asset,timeframe,timeframe,timeframe,price,side,
          str(veto_reason or "No confirmed entry")[:240],Jsonb(safe_evidence),timeframe))


def mark_market_entry(conn, *, asset, timeframe):
    """Exclude a market from no-trade counterfactuals once the global paper engine enters."""
    timeframe = int(timeframe)
    conn.execute("""
      UPDATE jarvis_market_observations
      SET trade_taken=TRUE, missed_opportunity=FALSE,
          evaluated_at=COALESCE(evaluated_at,now())
      WHERE asset=%s AND timeframe_minutes=%s
        AND candle_bucket=to_timestamp(floor(extract(epoch FROM now())/(%s*60))*(%s*60))
        AND evaluated_at IS NULL
    """, (str(asset).upper(),timeframe,timeframe,timeframe))


def evaluate_due_market_observations(conn, *, asset, timeframe, current_price):
    """Score matured no-trade reviews using later prices; gross move only, not P/L."""
    try:
        price = float(current_price)
    except (TypeError, ValueError):
        return 0
    if price <= 0:
        return 0
    rows = conn.execute("""
      SELECT id,reference_price,candidate_side
      FROM jarvis_market_observations
      WHERE asset=%s AND timeframe_minutes=%s
        AND evaluated_at IS NULL AND trade_taken IS FALSE
        AND evaluation_due_at <= now() AND reference_price IS NOT NULL
      ORDER BY evaluation_due_at LIMIT 100
    """, (str(asset).upper(),int(timeframe))).fetchall()
    updated = 0
    for row_id, reference, candidate_side in rows:
        result = counterfactual_market_move(reference, price, candidate_side)
        if result is None:
            continue
        conn.execute("""
          UPDATE jarvis_market_observations
          SET evaluation_price=%s,up_return_pct=%s,down_return_pct=%s,
              candidate_return_pct=%s,best_side=%s,best_move_pct=%s,
              missed_opportunity=%s,evaluated_at=now()
          WHERE id=%s AND evaluated_at IS NULL
        """, (price,result["up_return_pct"],result["down_return_pct"],
              result["candidate_return_pct"],result["best_side"],
              result["best_move_pct"],result["missed_opportunity"],row_id))
        updated += 1
    return updated


def abstention_learning_summary(conn, *, asset, timeframe, limit=5):
    """Summarize which veto reasons repeatedly missed or correctly avoided moves."""
    rows = conn.execute("""
      SELECT veto_reason,count(*),
             count(*) FILTER (WHERE missed_opportunity IS TRUE),
             round(avg(best_move_pct)::numeric,3),
             round(avg(candidate_return_pct)::numeric,3)
      FROM jarvis_market_observations
      WHERE asset=%s AND timeframe_minutes=%s AND trade_taken IS FALSE
        AND evaluated_at > now()-interval '30 days'
      GROUP BY veto_reason ORDER BY count(*) DESC LIMIT %s
    """, (str(asset).upper(),int(timeframe),max(1,min(10,int(limit)) ))).fetchall()
    return [{
        "reason":row[0],"samples":int(row[1] or 0),
        "missed_opportunities":int(row[2] or 0),
        "missed_opportunity_rate_pct":round(100.0*int(row[2] or 0)/int(row[1]),1) if row[1] else None,
        "average_best_move_pct":float(row[3]) if row[3] is not None else None,
        "average_candidate_return_pct":float(row[4]) if row[4] is not None else None,
        "interpretation":"Gross counterfactual movement only; excludes fees, spread and slippage",
    } for row in rows]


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
    entry = conn.execute("""
      SELECT original_direction,entry_price
      FROM jarvis_strategy_journal
      WHERE user_id=%s AND position_id=%s AND settled_at IS NULL
      FOR UPDATE
    """, (user_id, position_id)).fetchone()
    if not entry:
        return None
    direction, entry_price = str(entry[0] or "").upper(), float(entry[1] or 0)
    if entry_price > 0 and direction in ("UP", "DOWN"):
        directional_return = (float(exit_price) / entry_price - 1.0) * 100.0
        if direction == "DOWN":
            directional_return = -directional_return
    else:
        directional_return = float(net_return_pct)
    outcome = classify_outcome(directional_return, exit_reason)
    row = conn.execute("""
      UPDATE jarvis_strategy_journal
      SET exit_price=%s,net_return_pct=%s,outcome=%s,exit_reason=%s,settled_at=now()
      WHERE user_id=%s AND position_id=%s AND settled_at IS NULL
      RETURNING outcome
    """, (float(exit_price), float(net_return_pct), outcome, str(exit_reason or ""),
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
    if sample < int(minimum_sample) and int(timeframe) in (5, 15):
        legacy_table = "jarvis_strategy_trades_5m" if int(timeframe) == 5 else "jarvis_strategy_trades_15m"
        if conn.execute("SELECT to_regclass(%s)", ("public." + legacy_table,)).fetchone()[0]:
            legacy_rows = conn.execute(
                f"""SELECT outcome FROM {legacy_table}
                    WHERE upper(asset)=upper(%s) AND upper(strategy)=upper(%s)
                      AND status='CLOSED' AND outcome IN ('WIN','LOSS')
                    ORDER BY closed_at DESC LIMIT 20""",
                (str(asset).upper(), str(strategy).upper()),
            ).fetchall()
            if len(legacy_rows) >= int(minimum_sample):
                rows = legacy_rows
                sample = len(rows)
    if sample < int(minimum_sample):
        return True, sample, None
    wins = sum(str(row[0]).upper() == "WIN" for row in rows)
    rate = 100.0 * wins / sample
    return rate >= 50.0, sample, round(rate, 1)


def load_strategy_stats(conn, user_id, asset=None, timeframe=None):
    # Reconcile missing legacy settlements before reading market scoreboards.
    # Existing journal rows are immutable; inserts are idempotent and preserve outcomes.
    from jarvis_strategy_accounts import ensure_accounts
    ensure_accounts(conn, [user_id])
    sync_closed_positions_to_journal(conn, user_id, asset=asset)
    result = {}
    for strategy in STRATEGIES:
        params = [user_id, strategy]
        where = "j.user_id=%s AND j.settled_at IS NOT NULL AND j.strategy=%s"
        # Include the complete immutable journal for every strategy; FLIP/TIE remain neutral.
        if asset:
            where += " AND j.asset=%s"
            params.append(str(asset).upper())
        if timeframe is not None:
            where += " AND j.timeframe_minutes=%s"
            params.append(int(timeframe))
        rows = conn.execute(
            f"SELECT j.outcome FROM jarvis_strategy_journal j "
            f"JOIN jarvis_strategy_accounts a ON a.user_id=j.user_id AND a.strategy=lower(j.strategy) "
            f"WHERE {where} ORDER BY j.settled_at DESC",
            tuple(params),
        ).fetchall()
        result[strategy] = strategy_stats(rows)
    return result


def adaptive_lean_quality_floor(observations, base=65.0, minimum_samples=10):
    """Tune only the early-forecast evidence floor from reviewed no-trade outcomes.

    This never changes confirmed-entry, position-sizing, news, stale-data, or
    opposing-evidence gates. Counterfactual misses are gross price movement,
    not realized P/L, so the adjustment is deliberately small and sample-gated.
    """
    eligible = []
    for item in observations or []:
        if not isinstance(item, dict):
            continue
        reason = str(item.get("reason") or "").lower()
        if "no 2-of-3 majority" not in reason and "majority quality is below" not in reason:
            continue
        try:
            samples = max(0, int(item.get("samples") or 0))
            missed = max(0, min(samples, int(item.get("missed_opportunities") or 0)))
        except (TypeError, ValueError):
            continue
        if samples:
            eligible.append((samples, missed))
    total = sum(samples for samples, _ in eligible)
    missed = sum(count for _, count in eligible)
    floor = float(base)
    rate = round(100.0 * missed / total, 1) if total else None
    if total >= max(1, int(minimum_samples)):
        if rate >= 70.0:
            floor = max(60.0, floor - 5.0)
        elif rate <= 20.0:
            floor = min(70.0, floor + 5.0)
    return {
        "quality_floor": round(floor, 1),
        "samples": total,
        "missed_opportunity_rate_pct": rate,
        "adjusted": floor != float(base),
        "scope": "early_forecast_only",
    }
