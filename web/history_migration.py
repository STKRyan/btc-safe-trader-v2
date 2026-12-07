"""Owner-only, idempotent migration of Jarvis historical performance between DBs."""
from __future__ import annotations

import hmac
import os
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException, Request as FastAPIRequest
from psycopg.types.json import Jsonb

router = APIRouter()


def _authorized(request: FastAPIRequest) -> None:
    expected = os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN", "").strip()
    supplied = request.headers.get("x-jarvis-history-token", "").strip()
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=404, detail="Not found")


def _connect():
    import psycopg
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        raise HTTPException(status_code=503, detail="Database is not configured")
    return psycopg.connect(url, connect_timeout=8)


def _owner(conn):
    email = (os.getenv("OBSIDIAN_OWNER_EMAIL") or "stkryanyt@gmail.com").strip().lower()
    row = conn.execute(
        "SELECT id FROM app_users WHERE lower(trim(email))=%s AND status='active' LIMIT 1",
        (email,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=409, detail="Owner account not found in this database")
    return row[0]


def _table_exists(conn, table: str) -> bool:
    return bool(conn.execute("SELECT to_regclass(%s)", ("public." + table,)).fetchone()[0])


def _rows(conn, table: str, where: str = "", params=()):
    if not _table_exists(conn, table):
        return []
    sql = f"SELECT to_jsonb(t) FROM {table} t"
    if where:
        sql += " WHERE " + where
    return [row[0] for row in conn.execute(sql, params).fetchall()]


@router.get("/api/v1/internal/history-export")
def export_history(request: FastAPIRequest):
    """Export only the owner’s settled history; never expose credentials or account secrets."""
    _authorized(request)
    with _connect() as conn:
        user_id = _owner(conn)
        payload = {
            "format": "jarvis-history-v1",
            "journal": _rows(conn, "jarvis_strategy_journal", "user_id=%s AND settled_at IS NOT NULL", (user_id,)),
            "account_events": _rows(conn, "jarvis_strategy_account_events", "user_id=%s", (user_id,)),
            "positions": _rows(conn, "obsidian_member_paper_positions", "user_id=%s AND status='CLOSED' AND strategy IN ('initial','scalp','snipe','hold','mixed','flip')", (user_id,)),
            "engine_5m": _rows(conn, "jarvis_strategy_trades_5m", "status='CLOSED'"),
            "engine_15m": _rows(conn, "jarvis_strategy_trades_15m", "status='CLOSED'"),
            "engine_5m_risk": _rows(conn, "jarvis_strategy_trades_5m_risk_hold", "status='CLOSED'"),
            "engine_15m_risk": _rows(conn, "jarvis_strategy_trades_15m_risk_hold", "status='CLOSED'"),
        }
    return payload


def _insert_journal(conn, rows, user_id):
    count = 0
    for r in rows:
        cur = conn.execute("""
          INSERT INTO jarvis_strategy_journal
            (user_id,position_id,asset,timeframe_minutes,strategy,original_direction,
             entry_price,entry_evidence,entry_at,exit_price,net_return_pct,outcome,
             exit_reason,settled_at,created_at)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(user_id,position_id,strategy) DO NOTHING
        """, (user_id, r["position_id"], r["asset"], r["timeframe_minutes"],
              r["strategy"], r["original_direction"], r["entry_price"],
              Jsonb(r.get("entry_evidence") or {}), r["entry_at"], r.get("exit_price"),
              r.get("net_return_pct"), r.get("outcome"), r.get("exit_reason"),
              r.get("settled_at"), r.get("created_at")))
        count += cur.rowcount
    return count


def _insert_events(conn, rows, user_id):
    count = 0
    for r in rows:
        cur = conn.execute("""
          INSERT INTO jarvis_strategy_account_events
            (user_id,strategy,position_id,asset,pnl,outcome,exit_reason,recorded_at)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(user_id,strategy,position_id) DO NOTHING
        """, (user_id, r["strategy"], r["position_id"], r["asset"], r["pnl"],
              r["outcome"], r.get("exit_reason"), r["recorded_at"]))
        count += cur.rowcount
    return count


def _insert_positions(conn, rows, user_id):
    if not rows or not _table_exists(conn, "obsidian_member_paper_positions"):
        return 0
    count = 0
    for r in rows:
        cur = conn.execute("""
          INSERT INTO obsidian_member_paper_positions
            (id,user_id,asset,symbol,direction,strategy,timeframe_minutes,entry_price,
             notional,stop_price,target_price,opened_at,expires_at,status,exit_price,
             realized_pnl,net_return_pct,outcome,exit_reason,reasoning,closed_at,created_at)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(id) DO NOTHING
        """, (r["id"], user_id, r["asset"], r["symbol"], r["direction"], r["strategy"],
              r["timeframe_minutes"], r["entry_price"], r["notional"], r["stop_price"],
              r["target_price"], r["opened_at"], r["expires_at"], r["status"],
              r.get("exit_price"), r.get("realized_pnl"), r.get("net_return_pct"),
              r.get("outcome"), r.get("exit_reason"), Jsonb(r.get("reasoning") or {}),
              r.get("closed_at"), r.get("created_at")))
        count += cur.rowcount
    return count


def _ensure_engine_table(conn, table):
    conn.execute(f"""
      CREATE TABLE IF NOT EXISTS {table} (
        id BIGSERIAL PRIMARY KEY, asset TEXT NOT NULL, strategy TEXT NOT NULL,
        direction TEXT NOT NULL, entry_price DOUBLE PRECISION NOT NULL,
        target_price DOUBLE PRECISION NOT NULL, stop_price DOUBLE PRECISION NOT NULL,
        entry_score INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
        outcome TEXT, realized_pct DOUBLE PRECISION,
        opened_at TIMESTAMPTZ NOT NULL DEFAULT now(), closed_at TIMESTAMPTZ
      )
    """)


def _insert_engine(conn, rows, table):
    if not rows:
        return 0
    _ensure_engine_table(conn, table)
    count = 0
    for r in rows:
        cur = conn.execute(f"""
          INSERT INTO {table}
            (asset,strategy,direction,entry_price,target_price,stop_price,
             entry_score,status,outcome,realized_pct,opened_at,closed_at)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (r["asset"], r["strategy"], r["direction"], r["entry_price"],
              r["target_price"], r["stop_price"], r["entry_score"], r["status"],
              r.get("outcome"), r.get("realized_pct"), r["opened_at"], r.get("closed_at")))
        count += cur.rowcount
    return count


def _apply_specialist_scoreboard_reset(conn, user_id):
    conn.execute("""
      ALTER TABLE jarvis_history_migration_runs
      ADD COLUMN IF NOT EXISTS specialist_reset_applied_at TIMESTAMPTZ
    """)
    row = conn.execute("""
      SELECT specialist_reset_applied_at
      FROM jarvis_history_migration_runs
      WHERE migration_key='legacy_owner_history_v1'
    """).fetchone()
    if row and row[0] is not None:
        return False
    conn.execute("""
      UPDATE jarvis_strategy_accounts
      SET display_reset_v2_at=now(), performance_reset_at=now()
      WHERE user_id=%s AND strategy IN ('scalp','snipe','flip')
    """, (user_id,))
    conn.execute("""
      UPDATE jarvis_strategy_engine_scoreboard_resets
      SET reset_at=now()
      WHERE strategy IN ('SCALP','SNIPE','FLIP')
    """)
    conn.execute("""
      UPDATE jarvis_history_migration_runs
      SET specialist_reset_applied_at=now()
      WHERE migration_key='legacy_owner_history_v1'
    """)
    return True


def _verified_scoreboards(conn, user_id):
    from jarvis_strategy_accounts import load_all_accounts
    from jarvis_learning import load_strategy_stats, ASSETS
    accounts = load_all_accounts(conn, user_id)
    fields = ("wins", "losses", "flips", "ties", "win_rate_pct",
              "current_win_streak", "best_win_streak", "settled_trades")
    return {
        "accounts": {name: {key: account.get(key) for key in fields}
                     for name, account in accounts.items()},
        "markets": {asset: load_strategy_stats(conn, user_id, asset=asset)
                    for asset in ASSETS},
    }


def restore_from_legacy():
    source = os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip()
    token = os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN", "").strip()
    if not source or not token:
        return {"ok": False, "skipped": True, "reason": "legacy source not configured"}
    req = Request(source, headers={"x-jarvis-history-token": token}, method="GET")
    try:
        import json
        with urlopen(req, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("Could not read the legacy history source") from exc
    if payload.get("format") != "jarvis-history-v1":
        raise RuntimeError("Legacy history format did not match")
    print("Jarvis legacy source row counts: " + str({k: len(payload.get(k, [])) for k in ("journal","account_events","positions","engine_5m","engine_15m","engine_5m_risk","engine_15m_risk")}), flush=True)

    with _connect() as conn:
        conn.execute("""
          CREATE TABLE IF NOT EXISTS jarvis_history_migration_runs (
            migration_key TEXT PRIMARY KEY,
            completed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            imported_counts JSONB NOT NULL DEFAULT '{}'::jsonb,
            specialist_reset_applied_at TIMESTAMPTZ
          )
        """)
        conn.execute("""
          ALTER TABLE jarvis_history_migration_runs
          ADD COLUMN IF NOT EXISTS specialist_reset_applied_at TIMESTAMPTZ
        """)
        prior = conn.execute(
            "SELECT imported_counts FROM jarvis_history_migration_runs WHERE migration_key='legacy_owner_history_v1'"
        ).fetchone()
        user_id = _owner(conn)
        if prior:
            from jarvis_strategy_accounts import ensure_accounts
            ensure_accounts(conn, [user_id])
            conn.execute("""
              CREATE TABLE IF NOT EXISTS jarvis_strategy_engine_scoreboard_resets (
                strategy TEXT PRIMARY KEY, reset_at TIMESTAMPTZ NOT NULL DEFAULT now()
              )
            """)
            conn.execute("""
              INSERT INTO jarvis_strategy_engine_scoreboard_resets(strategy)
              VALUES ('SCALP'),('SNIPE'),('FLIP') ON CONFLICT(strategy) DO NOTHING
            """)
            reset_applied = _apply_specialist_scoreboard_reset(conn, user_id)
            verified = _verified_scoreboards(conn, user_id)
            conn.commit()
            return {"ok": True, "already_imported": True, "specialist_reset_applied": reset_applied,
                    "imported": prior[0], "verified": verified}
        from jarvis_learning import ensure_schema
        from jarvis_strategy_accounts import ensure_accounts
        ensure_schema(conn)
        ensure_accounts(conn, [user_id])
        conn.execute("""
          CREATE TABLE IF NOT EXISTS jarvis_strategy_engine_scoreboard_resets (
            strategy TEXT PRIMARY KEY, reset_at TIMESTAMPTZ NOT NULL DEFAULT now()
          )
        """)
        conn.execute("""
          INSERT INTO jarvis_strategy_engine_scoreboard_resets(strategy)
          VALUES ('SCALP'),('SNIPE'),('FLIP') ON CONFLICT(strategy) DO NOTHING
        """)
        counts = {
            "journal": _insert_journal(conn, payload.get("journal", []), user_id),
            "account_events": _insert_events(conn, payload.get("account_events", []), user_id),
            "positions": _insert_positions(conn, payload.get("positions", []), user_id),
            "engine_5m": _insert_engine(conn, payload.get("engine_5m", []), "jarvis_strategy_trades_5m"),
            "engine_15m": _insert_engine(conn, payload.get("engine_15m", []), "jarvis_strategy_trades_15m"),
            "engine_5m_risk": _insert_engine(conn, payload.get("engine_5m_risk", []), "jarvis_strategy_trades_5m_risk_hold"),
            "engine_15m_risk": _insert_engine(conn, payload.get("engine_15m_risk", []), "jarvis_strategy_trades_15m_risk_hold"),
        }
        conn.execute(
            "INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts) VALUES('legacy_owner_history_v1',%s)",
            (Jsonb(counts),),
        )
        reset_applied = _apply_specialist_scoreboard_reset(conn, user_id)
        verified = _verified_scoreboards(conn, user_id)
        conn.commit()
    return {"ok": True, "imported": counts, "specialist_reset_applied": reset_applied, "verified": verified,
            "note": "Scalp, Snipe and Flip display reset markers were preserved; their older journal rows remain available for learning."}


@router.get("/api/v1/internal/history-restore")
def restore_history(request: FastAPIRequest):
    """One-shot owner-only pull from the legacy app into this app's current database."""
    _authorized(request)
    try:
        return restore_from_legacy()
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Historical restore failed safely") from exc


def startup_restore_if_configured():
    """Run only on the new service, which alone receives LEGACY_HISTORY_EXPORT_URL."""
    if not os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip():
        return {"skipped": True}
    return restore_from_legacy()
