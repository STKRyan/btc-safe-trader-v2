"""Owner-only, idempotent migration of Jarvis historical performance between DBs."""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from fastapi import APIRouter, HTTPException, Request as FastAPIRequest
from psycopg.types.json import Jsonb

router = APIRouter()

_LEGACY_ARCHIVE_SCHEMA_LOCK = threading.Lock()
_LEGACY_ARCHIVE_SCHEMA_READY = set()


def _legacy_db_identity(conn):
    try:
        info = conn.info
        return (info.host, info.port, info.dbname, info.user)
    except Exception:
        return None


def _ensure_legacy_archive_schema(conn):
    """Create archive schema safely without holding write-blocking DDL locks during imports."""
    identity = _legacy_db_identity(conn)
    if identity is not None and identity in _LEGACY_ARCHIVE_SCHEMA_READY:
        return
    with _LEGACY_ARCHIVE_SCHEMA_LOCK:
        if identity is not None and identity in _LEGACY_ARCHIVE_SCHEMA_READY:
            return
        # End any read transaction before toggling autocommit. Concurrent index builds
        # allow the live Discord/worker event stream to keep writing during backfill.
        supports_autocommit = hasattr(conn, "autocommit")
        was_autocommit = getattr(conn, "autocommit", False)
        if supports_autocommit and not was_autocommit:
            conn.commit()
            conn.autocommit = True

        def create_index(statement):
            if supports_autocommit:
                statement = statement.replace(
                    "CREATE INDEX IF NOT EXISTS",
                    "CREATE INDEX CONCURRENTLY IF NOT EXISTS",
                    1,
                )
            conn.execute(statement)

        try:
            conn.execute("""
              CREATE TABLE IF NOT EXISTS jarvis_legacy_knowledge_events (
                source_id TEXT PRIMARY KEY,
                received_at TIMESTAMPTZ,
                bot TEXT,
                asset TEXT,
                timeframe TEXT,
                event_type TEXT,
                side TEXT,
                initial_side TEXT,
                score DOUBLE PRECISION,
                market_score DOUBLE PRECISION,
                flip_risk DOUBLE PRECISION,
                outcome TEXT,
                features JSONB NOT NULL DEFAULT '{}'::jsonb
              )
            """)
            create_index("CREATE INDEX IF NOT EXISTS jarvis_legacy_knowledge_asset_idx ON jarvis_legacy_knowledge_events(asset,timeframe,received_at DESC)")
            create_index("CREATE INDEX IF NOT EXISTS jarvis_legacy_knowledge_outcome_idx ON jarvis_legacy_knowledge_events(event_type,outcome)")
            create_index("CREATE INDEX IF NOT EXISTS jarvis_legacy_knowledge_bot_asset_tf_idx ON jarvis_legacy_knowledge_events(bot,asset,timeframe,event_type,received_at DESC)")
            conn.execute("""
              CREATE TABLE IF NOT EXISTS jarvis_legacy_scanner_rows (
                source_id TEXT PRIMARY KEY,
                source_row_id BIGINT NOT NULL UNIQUE,
                source_table TEXT NOT NULL,
                row_data JSONB NOT NULL,
                received_at TIMESTAMPTZ NOT NULL DEFAULT now()
              )
            """)
            create_index("CREATE INDEX IF NOT EXISTS jarvis_legacy_scanner_table_idx ON jarvis_legacy_scanner_rows(source_table,source_row_id)")
            # These partial expression indexes make per-asset/timeframe history reads
            # seek directly into the archived journal instead of rescanning every
            # legacy row for each of the 14 live market lanes.
            create_index("""CREATE INDEX IF NOT EXISTS jarvis_legacy_scanner_forecast_market_tf_idx
              ON jarvis_legacy_scanner_rows
              ((upper(row_data->>'asset')), (row_data->>'timeframe'),
               (row_data->>'market_id'), source_row_id DESC)
              WHERE source_table='forecast_journal'""")
            create_index("""CREATE INDEX IF NOT EXISTS jarvis_legacy_scanner_brain_vote_market_tf_idx
              ON jarvis_legacy_scanner_rows
              ((upper(row_data->>'asset')), (row_data->>'timeframe'),
               (row_data->>'id'), source_row_id DESC)
              WHERE source_table='brain_vote_journal'""")
            create_index("""CREATE INDEX IF NOT EXISTS jarvis_legacy_scanner_observation_market_tf_idx
              ON jarvis_legacy_scanner_rows
              ((upper(row_data->>'asset')), (row_data->>'timeframe'),
               (row_data->>'id'), source_row_id DESC)
              WHERE source_table='observations'""")
        finally:
            if supports_autocommit and not was_autocommit:
                conn.autocommit = False
        if identity is not None:
            _LEGACY_ARCHIVE_SCHEMA_READY.add(identity)

def _authorized(request: FastAPIRequest) -> None:
    expected = (os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN") or os.getenv("JARVIS_KNOWLEDGE_TOKEN") or "").strip()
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


def _ensure_practice_history_tables(conn):
    """Ensure the destination can safely retain archived paper-run history."""
    conn.execute("""
      CREATE TABLE IF NOT EXISTS obsidian_practice_runs (
        run_id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        mode TEXT NOT NULL CHECK (mode = 'paper'),
        target_settled INTEGER NOT NULL,
        max_calls INTEGER NOT NULL,
        started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        finished_at TIMESTAMPTZ,
        last_scan_at TIMESTAMPTZ,
        error_count INTEGER NOT NULL DEFAULT 0,
        legacy_source_status TEXT
      )
    """)
    conn.execute("ALTER TABLE obsidian_practice_runs ADD COLUMN IF NOT EXISTS legacy_source_status TEXT")
    conn.execute("""
      CREATE TABLE IF NOT EXISTS obsidian_practice_calls (
        id BIGSERIAL PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES obsidian_practice_runs(run_id),
        asset TEXT NOT NULL,
        symbol TEXT NOT NULL,
        timeframe_minutes INTEGER NOT NULL,
        strategy TEXT NOT NULL,
        tier TEXT NOT NULL,
        direction TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
        evidence_score NUMERIC(5,1) NOT NULL,
        entry_price NUMERIC(24,10) NOT NULL,
        entry_at TIMESTAMPTZ NOT NULL,
        settle_at TIMESTAMPTZ NOT NULL,
        exit_price NUMERIC(24,10),
        gross_return_pct NUMERIC(12,6),
        net_return_pct NUMERIC(12,6),
        outcome TEXT,
        evidence JSONB NOT NULL,
        settled_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        position_notional NUMERIC(24,10),
        quantity NUMERIC(30,14),
        stop_price NUMERIC(24,10),
        target_price NUMERIC(24,10),
        stop_distance_pct NUMERIC(12,6),
        target_distance_pct NUMERIC(12,6),
        peak_return_pct NUMERIC(12,6) NOT NULL DEFAULT 0,
        exit_reason TEXT,
        realized_pnl NUMERIC(16,8) NOT NULL DEFAULT 0
      )
    """)
    conn.execute("{index_create} obsidian_practice_calls_alltime_idx ON obsidian_practice_calls(settled_at DESC, outcome)")
    conn.execute("{index_create} obsidian_practice_calls_run_idx ON obsidian_practice_calls(run_id, outcome)")


def _import_practice_history(conn, payload):
    """Import settled legacy practice calls once, without reviving an old worker run."""
    _ensure_practice_history_tables(conn)
    run_map = {}
    runs_imported = 0
    calls_imported = 0
    for r in payload.get("practice_runs", []):
        source_run_id = str(r.get("run_id") or "").strip()
        if not source_run_id:
            continue
        target_run_id = "legacy:" + source_run_id
        run_map[source_run_id] = target_run_id
        cur = conn.execute("""
          INSERT INTO obsidian_practice_runs
            (run_id,status,mode,target_settled,max_calls,started_at,finished_at,
             last_scan_at,error_count,legacy_source_status)
          VALUES(%s,'legacy_archived','paper',%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(run_id) DO NOTHING
        """, (target_run_id, int(r.get("target_settled") or 200),
              int(r.get("max_calls") or 400), r.get("started_at"),
              r.get("finished_at"), r.get("last_scan_at"),
              int(r.get("error_count") or 0), str(r.get("status") or "unknown")))
        runs_imported += cur.rowcount
    for r in payload.get("practice_calls", []):
        source_run_id = str(r.get("run_id") or "").strip()
        target_run_id = run_map.get(source_run_id, "legacy:" + source_run_id)
        if not source_run_id:
            continue
        if not conn.execute("SELECT 1 FROM obsidian_practice_runs WHERE run_id=%s", (target_run_id,)).fetchone():
            continue
        duplicate = conn.execute("""
          SELECT 1 FROM obsidian_practice_calls
          WHERE run_id=%s AND asset=%s AND symbol=%s
            AND timeframe_minutes=%s AND strategy=%s AND tier=%s
            AND direction=%s AND entry_at=%s::timestamptz
            AND entry_price=%s::numeric
          LIMIT 1
        """, (target_run_id, r["asset"], r["symbol"],
              int(r["timeframe_minutes"]), r.get("strategy") or "primary",
              r.get("tier") or "Legacy", r["direction"], r["entry_at"],
              r.get("entry_price") or 0)).fetchone()
        if duplicate:
            continue
        cur = conn.execute("""
          INSERT INTO obsidian_practice_calls
            (run_id,asset,symbol,timeframe_minutes,strategy,tier,direction,
             evidence_score,entry_price,entry_at,settle_at,exit_price,gross_return_pct,
             net_return_pct,outcome,evidence,settled_at,created_at,position_notional,
             quantity,stop_price,target_price,stop_distance_pct,target_distance_pct,
             peak_return_pct,exit_reason,realized_pnl)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (target_run_id, r["asset"], r["symbol"], int(r["timeframe_minutes"]),
              r.get("strategy") or "primary", r.get("tier") or "Legacy",
              r["direction"], float(r.get("evidence_score") or 0),
              float(r.get("entry_price") or 0), r["entry_at"],
              r.get("settle_at") or r["entry_at"], r.get("exit_price"),
              r.get("gross_return_pct"), r.get("net_return_pct"), r.get("outcome"),
              Jsonb(r.get("evidence") or {}), r.get("settled_at"),
              r.get("created_at") or r["entry_at"], r.get("position_notional"),
              r.get("quantity"), r.get("stop_price"), r.get("target_price"),
              r.get("stop_distance_pct"), r.get("target_distance_pct"),
              float(r.get("peak_return_pct") or 0), r.get("exit_reason"),
              float(r.get("realized_pnl") or 0)))
        calls_imported += cur.rowcount
    counts = {"runs": runs_imported, "calls": calls_imported}
    conn.execute(
        """INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts)
           VALUES('legacy_owner_practice_v1',%s)
           ON CONFLICT(migration_key) DO UPDATE
           SET completed_at=now(), imported_counts=EXCLUDED.imported_counts""",
        (Jsonb(counts),),
    )
    return counts


def _verified_practice_stats(conn):
    def aggregate(where="", params=()):
        query = f"""
          SELECT count(*) FILTER (WHERE outcome IS NOT NULL),
                 count(*) FILTER (WHERE outcome='WIN'),
                 count(*) FILTER (WHERE outcome='LOSS'),
                 count(*) FILTER (WHERE outcome='FLIP'),
                 count(*) FILTER (WHERE outcome='TIE')
          FROM obsidian_practice_calls {where}
        """
        row = (conn.execute(query, params).fetchone() if params
               else conn.execute(query).fetchone())
        settled, wins, losses, flips, ties = [int(v or 0) for v in row]
        return {
            "settled": settled, "wins": wins, "losses": losses,
            "flips": flips, "ties": ties,
            "win_rate_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None,
        }
    runs = []
    for row in conn.execute("""
      SELECT r.run_id,r.legacy_source_status,r.started_at,
             count(c.id) FILTER (WHERE c.outcome IS NOT NULL),
             count(c.id) FILTER (WHERE c.outcome='WIN'),
             count(c.id) FILTER (WHERE c.outcome='LOSS'),
             count(c.id) FILTER (WHERE c.outcome='FLIP'),
             count(c.id) FILTER (WHERE c.outcome='TIE')
      FROM obsidian_practice_runs r
      LEFT JOIN obsidian_practice_calls c ON c.run_id=r.run_id
      WHERE r.run_id LIKE 'legacy:%'
      GROUP BY r.run_id,r.legacy_source_status,r.started_at
      ORDER BY r.started_at DESC
    """).fetchall():
        settled,wins,losses,flips,ties = [int(v or 0) for v in row[3:]]
        runs.append({
            "run_id": row[0], "source_status": row[1],
            "started_at": row[2].isoformat() if hasattr(row[2], "isoformat") else str(row[2]),
            "settled": settled, "wins": wins, "losses": losses,
            "flips": flips, "ties": ties,
            "win_rate_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None,
        })
    best_run = max((r for r in runs if r["win_rate_pct"] is not None),
                   key=lambda r: r["win_rate_pct"], default=None)
    latest_run = runs[0] if runs else None
    by_asset_timeframe = []
    for row in conn.execute("""
      SELECT asset,timeframe_minutes,
             count(*) FILTER (WHERE outcome IS NOT NULL),
             count(*) FILTER (WHERE outcome='WIN'),
             count(*) FILTER (WHERE outcome='LOSS'),
             count(*) FILTER (WHERE outcome='FLIP'),
             count(*) FILTER (WHERE outcome='TIE')
      FROM obsidian_practice_calls
      WHERE run_id LIKE 'legacy:%'
      GROUP BY asset,timeframe_minutes
      ORDER BY asset,timeframe_minutes
    """).fetchall():
        settled,wins,losses,flips,ties = [int(v or 0) for v in row[2:]]
        by_asset_timeframe.append({
            "asset": row[0], "timeframe_minutes": int(row[1]),
            "settled": settled, "wins": wins, "losses": losses,
            "flips": flips, "ties": ties,
            "win_rate_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None,
        })
    return {
        "all_time": aggregate(),
        "legacy_only": aggregate("WHERE left(run_id,7)='legacy:'"),
        "current_account_runs": aggregate("WHERE left(run_id,7)<>'legacy:'"),
        "runs": runs, "latest_legacy_run": latest_run,
        "best_legacy_run": best_run, "legacy_asset_timeframes": by_asset_timeframe,
    }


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
            "engine_generic": _rows(conn, "jarvis_strategy_trades"),
            "engine_5m_quick": _rows(conn, "jarvis_strategy_trades_5m_quick"),
            "engine_15m_quick": _rows(conn, "jarvis_strategy_trades_15m_quick"),
            "knowledge_event_summary": [dict(bot=row[0],event_type=row[1],outcome=row[2],count=int(row[3] or 0))
                for row in conn.execute("""
                  SELECT bot,event_type,outcome,count(*)
                  FROM jarvis_knowledge_events
                  GROUP BY bot,event_type,outcome
                  ORDER BY count(*) DESC LIMIT 60
                """).fetchall()] if _table_exists(conn, "jarvis_knowledge_events") else [],
            "practice_runs": _rows(conn, "obsidian_practice_runs"),
            "practice_calls": _rows(conn, "obsidian_practice_calls", "outcome IS NOT NULL"),
            "table_inventory": [row[0] for row in conn.execute("""
              SELECT table_name FROM information_schema.tables
              WHERE table_schema='public' AND table_type='BASE TABLE'
                AND (left(table_name,7)='jarvis_' OR left(table_name,8)='obsidian_')
              ORDER BY table_name
            """).fetchall()],
            "table_columns": {
                table: [r[0] for r in conn.execute("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema='public' AND table_name=%s
                    ORDER BY ordinal_position
                """, (table,)).fetchall()]
                for table in ("jarvis_strategy_trades","jarvis_strategy_trades_5m_quick",
                              "jarvis_strategy_trades_15m_quick","jarvis_knowledge_events")
                if _table_exists(conn, table)
            },
            "table_row_counts": {
                table: int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] or 0)
                for table in ("jarvis_strategy_trades","jarvis_strategy_trades_5m_quick",
                              "jarvis_strategy_trades_15m_quick","jarvis_knowledge_events")
                if _table_exists(conn, table)
            },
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
    conn.execute(f"CREATE INDEX IF NOT EXISTS {table}_legacy_sync_idx ON {table}(asset,strategy,direction,opened_at)")


def _insert_engine(conn, rows, table):
    """Insert source rows only when the same historical trade is not already present."""
    if not rows:
        return 0
    _ensure_engine_table(conn, table)
    count = 0
    for r in rows:
        values = (
            r["asset"], r["strategy"], r["direction"], r["entry_price"],
            r["target_price"], r["stop_price"], r["entry_score"], r["status"],
            r.get("outcome"), r.get("realized_pct"), r["opened_at"], r.get("closed_at"),
        )
        identity = (
            r["asset"], r["strategy"], r["direction"], r["opened_at"],
            r["entry_price"], r["target_price"], r["stop_price"], r["entry_score"],
            r["status"], r.get("outcome"), r.get("realized_pct"), r.get("closed_at"),
        )
        cur = conn.execute(f"""
          INSERT INTO {table}
            (asset,strategy,direction,entry_price,target_price,stop_price,
             entry_score,status,outcome,realized_pct,opened_at,closed_at)
          SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
          WHERE NOT EXISTS (
            SELECT 1 FROM {table} existing
            WHERE existing.asset=%s
              AND existing.strategy=%s
              AND existing.direction=%s
              AND existing.opened_at=%s::timestamptz
              AND existing.entry_price IS NOT DISTINCT FROM %s
              AND existing.target_price IS NOT DISTINCT FROM %s
              AND existing.stop_price IS NOT DISTINCT FROM %s
              AND existing.entry_score IS NOT DISTINCT FROM %s
              AND existing.status IS NOT DISTINCT FROM %s
              AND existing.outcome IS NOT DISTINCT FROM %s
              AND existing.realized_pct IS NOT DISTINCT FROM %s
              AND existing.closed_at IS NOT DISTINCT FROM %s::timestamptz
          )
        """, values + identity)
        count += max(0, int(cur.rowcount or 0))
    return count


def _import_extended_engine_history(conn, payload):
    counts = {
        "generic": _insert_engine(conn, payload.get("engine_generic", []), "jarvis_strategy_trades"),
        "5m_quick": _insert_engine(conn, payload.get("engine_5m_quick", []), "jarvis_strategy_trades_5m_quick"),
        "15m_quick": _insert_engine(conn, payload.get("engine_15m_quick", []), "jarvis_strategy_trades_15m_quick"),
    }
    conn.execute(
        """INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts)
           VALUES('legacy_owner_extended_engines_v1',%s)
           ON CONFLICT(migration_key) DO UPDATE
           SET completed_at=now(), imported_counts=EXCLUDED.imported_counts""",
        (Jsonb(counts),),
    )
    return counts


def _ensure_legacy_knowledge_events(conn):
    _ensure_legacy_archive_schema(conn)


def _import_legacy_knowledge_events(conn, source, token):
    _ensure_legacy_knowledge_events(conn)
    after_row = conn.execute(
        "SELECT COALESCE(MAX(CASE WHEN source_id SIMILAR TO '[0-9]+' THEN source_id::bigint END),0) FROM jarvis_legacy_knowledge_events"
    ).fetchone()
    after_id = int((after_row[0] if after_row else 0) or 0)
    endpoint = source.rstrip("/").rsplit("/", 1)[0] + "/history-knowledge-events"
    imported = 0
    total = None
    pages = 0
    while True:
        req = Request(
            endpoint + f"?after_id={after_id}&limit=2500",
            headers={"x-jarvis-history-token": token},
            method="GET",
        )
        with urlopen(req, timeout=45) as response:
            page = json.loads(response.read().decode("utf-8"))
        rows = page.get("rows") or []
        total = int(page.get("total") or 0)
        if not rows:
            break
        values = []
        for r in rows:
            features = r.get("features") or {}
            if isinstance(features, str):
                try:
                    features = json.loads(features)
                except Exception:
                    features = {"raw": features}
            values.append((
                str(r.get("id")), r.get("received_at"), r.get("bot"),
                r.get("asset"), r.get("timeframe"), r.get("event_type"),
                r.get("side"), r.get("initial_side"), r.get("score"),
                r.get("market_score"), r.get("flip_risk"), r.get("outcome"),
                Jsonb(features),
            ))
        cur = conn.cursor()
        cur.executemany("""
          INSERT INTO jarvis_legacy_knowledge_events
            (source_id,received_at,bot,asset,timeframe,event_type,side,initial_side,
             score,market_score,flip_risk,outcome,features)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
          ON CONFLICT(source_id) DO NOTHING
        """, values)
        imported += max(0, int(cur.rowcount or 0))
        after_id = max(int(r.get("id") or 0) for r in rows)
        pages += 1
        conn.commit()
        print(f"Jarvis legacy knowledge import progress: {after_id}/{total} source_id; page={pages}", flush=True)
        if not page.get("has_more"):
            break
    counts = {"inserted": imported, "source_total": total or 0, "pages": pages, "last_source_id": after_id}
    conn.execute(
        """INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts)
           VALUES('legacy_owner_knowledge_events_v1',%s)
           ON CONFLICT(migration_key) DO UPDATE
           SET completed_at=now(), imported_counts=EXCLUDED.imported_counts""",
        (Jsonb(counts),),
    )
    return counts


def _restore_full_strategy_history(conn, user_id):
    """Undo the old specialist display cutoff without deleting or rewriting any trade."""
    prior = conn.execute(
        "SELECT imported_counts FROM jarvis_history_migration_runs WHERE migration_key='legacy_owner_full_strategy_history_v1'"
    ).fetchone()
    if prior:
        return prior[0]
    cur = conn.execute("""
      UPDATE jarvis_strategy_accounts
      SET display_reset_v2_at=NULL, performance_reset_at=NULL
      WHERE user_id=%s
    """, (user_id,))
    account_rows = int(cur.rowcount or 0)
    engine_reset_rows = 0
    if _table_exists(conn, "jarvis_strategy_engine_scoreboard_resets"):
        reset = conn.execute("""
          UPDATE jarvis_strategy_engine_scoreboard_resets
          SET reset_at='1970-01-01 00:00:00+00'
          WHERE upper(strategy) IN ('SCALP','SNIPE','FLIP')
        """)
        engine_reset_rows = int(reset.rowcount or 0)
    counts = {"strategy_accounts": account_rows, "engine_reset_markers_cleared": engine_reset_rows}
    conn.execute(
        "INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts) VALUES('legacy_owner_full_strategy_history_v1',%s)",
        (Jsonb(counts),),
    )
    return counts


def _apply_specialist_scoreboard_reset(conn, user_id):
    # Deprecated: performance baselines must never hide previously settled trades.
    # _restore_full_strategy_history clears any old display cutoffs instead.
    return False


def _verified_scoreboards(conn, user_id):
    from jarvis_strategy_accounts import load_all_accounts
    from jarvis_learning import load_strategy_stats, ASSETS, STRATEGIES, strategy_stats
    accounts = load_all_accounts(conn, user_id)
    fields = ("wins", "losses", "flips", "ties", "win_rate_pct",
              "current_win_streak", "best_win_streak", "settled_trades")
    journal_overall = strategy_stats(conn.execute("""
      SELECT outcome FROM jarvis_strategy_journal
      WHERE user_id=%s AND settled_at IS NOT NULL
      ORDER BY settled_at DESC
    """, (user_id,)).fetchall())
    journal_strategies = {}
    for strategy in STRATEGIES:
        rows = conn.execute("""
          SELECT outcome FROM jarvis_strategy_journal
          WHERE user_id=%s AND strategy=%s AND settled_at IS NOT NULL
          ORDER BY settled_at DESC
        """, (user_id, strategy)).fetchall()
        journal_strategies[strategy] = strategy_stats(rows)
    engine_tables = (
        "jarvis_strategy_trades",
        "jarvis_strategy_trades_5m_quick",
        "jarvis_strategy_trades_15m_quick",
        "jarvis_strategy_trades_5m",
        "jarvis_strategy_trades_15m",
        "jarvis_strategy_trades_5m_risk_hold",
        "jarvis_strategy_trades_15m_risk_hold",
    )
    engines = {}
    for table in engine_tables:
        if not _table_exists(conn, table):
            continue
        def normalize_engine_rows(raw_rows):
            normalized_rows = []
            for row in raw_rows:
                asset, strategy, raw_outcome, realized_pct = row[:4]
                outcome = str(raw_outcome or "").upper()
                if outcome not in ("WIN","LOSS","FLIP","TIE"):
                    if realized_pct is None:
                        continue
                    outcome = "WIN" if float(realized_pct) > 0 else ("LOSS" if float(realized_pct) < 0 else "TIE")
                normalized_rows.append((str(asset or "UNKNOWN").upper(),
                                        str(strategy or "UNKNOWN").upper(), outcome))
            return normalized_rows

        rows = conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' ORDER BY closed_at DESC"
        ).fetchall()
        normalized = normalize_engine_rows(rows)
        by_strategy = {}
        by_asset = {}
        for asset, strategy, outcome in normalized:
            by_strategy.setdefault(strategy, []).append((outcome,))
            by_asset.setdefault(asset, []).append((outcome,))
        recent_7d_rows = normalize_engine_rows(conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' AND closed_at >= now()-interval '7 days' ORDER BY closed_at DESC"
        ).fetchall())
        recent_30d_rows = normalize_engine_rows(conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' AND closed_at >= now()-interval '30 days' ORDER BY closed_at DESC"
        ).fetchall())
        latest_100_rows = normalize_engine_rows(conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' ORDER BY closed_at DESC LIMIT 100"
        ).fetchall())
        engines[table] = {
            "closed_rows": len(normalized),
            "overall": strategy_stats([(outcome,) for _,_,outcome in normalized]),
            "strategies": {name: strategy_stats(values) for name, values in by_strategy.items()},
            "markets": {name: strategy_stats(values) for name, values in by_asset.items()},
            "recent_7d": strategy_stats([(outcome,) for _,_,outcome in recent_7d_rows]),
            "recent_30d": strategy_stats([(outcome,) for _,_,outcome in recent_30d_rows]),
            "latest_100": strategy_stats([(outcome,) for _,_,outcome in latest_100_rows]),
            "recent_7d_strategies": {
                name: strategy_stats([(outcome,) for _,strat,outcome in recent_7d_rows if strat == name])
                for name in sorted({strat for _,strat,_ in recent_7d_rows})
            },
            "latest_100_strategies": {
                name: strategy_stats([(outcome,) for _,strat,outcome in latest_100_rows if strat == name])
                for name in sorted({strat for _,strat,_ in latest_100_rows})
            },
        }
    knowledge = {}
    if _table_exists(conn, "jarvis_legacy_knowledge_events"):
        row = conn.execute("""
          SELECT count(*),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='WIN'),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='LOSS'),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='FLIP'),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='TIE')
          FROM jarvis_legacy_knowledge_events
        """).fetchone()
        total,kwins,klosses,kflips,kties = [int(v or 0) for v in row]
        def knowledge_summary(items):
            wins = sum(1 for x in items if str(x[1] or "").upper() == "WIN")
            losses = sum(1 for x in items if str(x[1] or "").upper() == "LOSS")
            flips = sum(1 for x in items if str(x[1] or "").upper() == "FLIP")
            ties = sum(1 for x in items if str(x[1] or "").upper() == "TIE")
            return {
                "settled": wins + losses + flips + ties,
                "wins": wins, "losses": losses, "flips": flips, "ties": ties,
                "win_rate_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None,
            }

        settled_rows = conn.execute("""
          SELECT bot,asset,timeframe,received_at,upper(COALESCE(outcome,'')),source_id
          FROM jarvis_legacy_knowledge_events
          WHERE event_type='settled_outcome'
          ORDER BY received_at DESC,source_id DESC
        """).fetchall()
        by_bot = {}
        by_bot_7d = {}
        by_bot_30d = {}
        by_bot_latest100 = {}
        by_market_30d = {}
        now_7d,now_30d = conn.execute(
            "SELECT now()-interval '7 days', now()-interval '30 days'"
        ).fetchone()
        for bot,asset,timeframe,received_at,outcome,source_id in settled_rows:
            by_bot.setdefault(str(bot or "unknown"), []).append((received_at,outcome))
            if received_at is not None and received_at >= now_7d:
                by_bot_7d.setdefault(str(bot or "unknown"), []).append((received_at,outcome))
            if received_at is not None and received_at >= now_30d:
                by_bot_30d.setdefault(str(bot or "unknown"), []).append((received_at,outcome))
                key = (str(bot or "unknown"),str(asset or "unknown"),str(timeframe or "unknown"))
                by_market_30d.setdefault(key, []).append((received_at,outcome))
        for bot,items in by_bot.items():
            by_bot_latest100[bot] = items[:100]
        knowledge = {
            "total_events": total, "wins": kwins, "losses": klosses,
            "flips": kflips, "ties": kties,
            "win_rate_pct": round(100 * kwins / (kwins + klosses), 1) if kwins + klosses else None,
            "all_time_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot.items()},
            "last_7d_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot_7d.items()},
            "last_30d_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot_30d.items()},
            "latest_100_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot_latest100.items()},
            "last_30d_by_market": [
                {"bot":key[0],"asset":key[1],"timeframe":key[2],**knowledge_summary(items)}
                for key,items in sorted(by_market_30d.items(), key=lambda x: len(x[1]), reverse=True)
            ][:60],
            "event_types": [dict(event_type=r[0],outcome=r[1],count=int(r[2] or 0))
                for r in conn.execute("""
                  SELECT event_type,outcome,count(*) FROM jarvis_legacy_knowledge_events
                  GROUP BY event_type,outcome ORDER BY count(*) DESC LIMIT 50
                """).fetchall()],
        }
    return {
        "accounts": {name: {key: account.get(key) for key in fields}
                     for name, account in accounts.items()},
        "journal": {"overall": journal_overall, "strategies": journal_strategies},
        "markets": {asset: load_strategy_stats(conn, user_id, asset=asset)
                    for asset in ASSETS},
        "engines": engines,
        "knowledge": knowledge,
    }


@router.get("/api/v1/internal/history-knowledge-events")
def export_knowledge_events(request: FastAPIRequest, after_id: int = 0, limit: int = 2500):
    """Page the legacy learning-event ledger without loading 55k rows in one response."""
    _authorized(request)
    limit = max(1, min(int(limit or 2500), 5000))
    with _connect() as conn:
        if not _table_exists(conn, "jarvis_knowledge_events"):
            return {"rows": [], "next_after_id": int(after_id or 0), "total": 0, "has_more": False}
        rows = [row[0] for row in conn.execute("""
          SELECT to_jsonb(t) FROM jarvis_knowledge_events t
          WHERE id > %s ORDER BY id ASC LIMIT %s
        """, (int(after_id or 0), limit)).fetchall()]
        total = int(conn.execute("SELECT count(*) FROM jarvis_knowledge_events").fetchone()[0] or 0)
    next_id = max([int(row.get("id") or 0) for row in rows], default=int(after_id or 0))
    return {"rows": rows, "next_after_id": next_id, "total": total, "has_more": len(rows) == limit}



def _import_legacy_sqlite_rows(conn, source, token):
    """Incrementally copy the original worker's SQLite journals as immutable evidence."""
    _ensure_legacy_archive_schema(conn)
    after_row = conn.execute(
        "SELECT COALESCE(MAX(source_row_id),0) FROM jarvis_legacy_scanner_rows"
    ).fetchone()
    after_id = int((after_row[0] if after_row else 0) or 0)
    endpoint = source.rstrip("/").rsplit("/", 1)[0] + "/history-sqlite-rows"
    imported = 0
    total = None
    pages = 0
    while True:
        req = Request(
            endpoint + f"?after_id={after_id}&limit=1000",
            headers={"x-jarvis-history-token": token},
            method="GET",
        )
        with urlopen(req, timeout=45) as response:
            page = json.loads(response.read().decode("utf-8"))
        rows = page.get("rows") or []
        total = int(page.get("total") or 0)
        if not rows:
            break
        values = []
        for row in rows:
            data = row.get("row_data") or {}
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except Exception:
                    data = {"raw": data}
            values.append({
                "source_id": str(row.get("source_id") or ""),
                "source_row_id": int(row.get("id") or 0),
                "source_table": str(row.get("source_table") or ""),
                "row_data": data,
            })
        cur = conn.execute("""
          INSERT INTO jarvis_legacy_scanner_rows(source_id,source_row_id,source_table,row_data)
          SELECT source_id,source_row_id,source_table,row_data
          FROM jsonb_to_recordset(%s::jsonb) AS imported(
            source_id TEXT, source_row_id BIGINT, source_table TEXT, row_data JSONB
          )
          ON CONFLICT(source_id) DO NOTHING
        """, (Jsonb(values),))
        imported += max(0, int(cur.rowcount or 0))
        after_id = max(int(row.get("id") or 0) for row in rows)
        pages += 1
        conn.commit()
        print(f"Jarvis original SQLite journal import progress: {after_id}/{total}; page={pages}", flush=True)
        if not page.get("has_more"):
            break
    result = {"inserted": imported, "source_total": total or 0, "pages": pages, "last_source_row_id": after_id}
    conn.execute(
        """INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts)
           VALUES('legacy_original_sqlite_journals_v1',%s)
           ON CONFLICT(migration_key) DO UPDATE
           SET completed_at=now(), imported_counts=EXCLUDED.imported_counts""",
        (Jsonb(result),),
    )
    conn.commit()
    return result

def restore_from_legacy():
    source = os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip()
    token = (os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN") or os.getenv("JARVIS_KNOWLEDGE_TOKEN") or "").strip()
    if not source or not token:
        return {"ok": False, "skipped": True, "reason": "legacy source not configured"}
    req = Request(source, headers={"x-jarvis-history-token": token}, method="GET")
    try:
        import json
        with urlopen(req, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"Could not read the legacy history source: HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not reach the legacy history source: {type(exc.reason).__name__}") from exc
    except Exception as exc:
        raise RuntimeError(f"Could not read the legacy history source: {type(exc).__name__}") from exc
    if payload.get("format") != "jarvis-history-v1":
        raise RuntimeError("Legacy history format did not match")
    print("Jarvis legacy source row counts: " + str({k: len(payload.get(k, [])) for k in ("journal","account_events","positions","engine_5m","engine_15m","engine_5m_risk","engine_15m_risk","engine_generic","engine_5m_quick","engine_15m_quick","practice_runs","practice_calls")}), flush=True)
    print("Jarvis legacy knowledge event summary: " + json.dumps(payload.get("knowledge_event_summary", [])), flush=True)
    print("Jarvis legacy table inventory: " + json.dumps(payload.get("table_inventory", [])), flush=True)
    print("Jarvis legacy additional table schemas: " + json.dumps(payload.get("table_columns", {})), flush=True)
    print("Jarvis legacy additional table row counts: " + json.dumps(payload.get("table_row_counts", {})), flush=True)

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
            # Re-pull append-only and newly settled history. Inserts are conflict-safe
            # or deduplicated, so existing settled outcomes are never rewritten.
            incremental_imported = {
                "journal": _insert_journal(conn, payload.get("journal", []), user_id),
                "account_events": _insert_events(conn, payload.get("account_events", []), user_id),
                "positions": _insert_positions(conn, payload.get("positions", []), user_id),
                "engine_5m": _insert_engine(conn, payload.get("engine_5m", []), "jarvis_strategy_trades_5m"),
                "engine_15m": _insert_engine(conn, payload.get("engine_15m", []), "jarvis_strategy_trades_15m"),
                "engine_5m_risk": _insert_engine(conn, payload.get("engine_5m_risk", []), "jarvis_strategy_trades_5m_risk_hold"),
                "engine_15m_risk": _insert_engine(conn, payload.get("engine_15m_risk", []), "jarvis_strategy_trades_15m_risk_hold"),
            }
            extended_engines_imported = _import_extended_engine_history(conn, payload)
            knowledge_events_imported = _import_legacy_knowledge_events(conn, source, token)
            sqlite_journals_imported = _import_legacy_sqlite_rows(conn, source, token)
            full_history_restored = _restore_full_strategy_history(conn, user_id)
            verified = _verified_scoreboards(conn, user_id)
            practice_imported = _import_practice_history(conn, payload)
            verified_practice = _verified_practice_stats(conn)
            conn.commit()
            print("Jarvis incremental history sync: " + json.dumps({
                "owner_history": incremental_imported,
                "extended_engines": extended_engines_imported,
                "knowledge_events": knowledge_events_imported,
                "original_sqlite_journals": sqlite_journals_imported,
                "practice_history": practice_imported,
            }, default=str), flush=True)
            return {"ok": True, "already_imported": True, "full_history_restored": full_history_restored,
                    "imported": prior[0], "incremental_imported": incremental_imported,
                    "extended_engines_imported": extended_engines_imported,
                    "knowledge_events_imported": knowledge_events_imported,
                    "sqlite_journals_imported": sqlite_journals_imported,
                    "verified": verified, "practice_imported": practice_imported,
                    "verified_practice": verified_practice}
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
        practice_imported = _import_practice_history(conn, payload)
        extended_engines_imported = _import_extended_engine_history(conn, payload)
        knowledge_events_imported = _import_legacy_knowledge_events(conn, source, token)
        sqlite_journals_imported = _import_legacy_sqlite_rows(conn, source, token)
        full_history_restored = _restore_full_strategy_history(conn, user_id)
        verified = _verified_scoreboards(conn, user_id)
        verified_practice = _verified_practice_stats(conn)
        conn.commit()
    return {"ok": True, "imported": counts, "full_history_restored": full_history_restored,
            "extended_engines_imported": extended_engines_imported,
            "knowledge_events_imported": knowledge_events_imported,
            "sqlite_journals_imported": sqlite_journals_imported,
            "verified": verified, "practice_imported": practice_imported,
            "verified_practice": verified_practice,
            "note": "Historical performance cutoffs were cleared; original Scalp, Snipe and Flip records and streaks are included."}


@router.get("/api/v1/internal/history-restore")
def restore_history(request: FastAPIRequest):
    """One-shot owner-only pull from the legacy app into this app's current database."""
    _authorized(request)
    try:
        return restore_from_legacy()
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Historical restore failed safely") from exc


_LEGACY_SYNC_THREAD = None
_LEGACY_SYNC_THREAD_LOCK = threading.Lock()


def _legacy_history_sync_loop():
    """Keep one distributed owner syncing the read-only source into this database."""
    knowledge_interval = max(10, int(os.getenv("JARVIS_LEGACY_KNOWLEDGE_SYNC_SECONDS", "20")))
    owner_interval = max(120, int(os.getenv("JARVIS_LEGACY_OWNER_SYNC_SECONDS", "1800")))
    last_owner_sync = time.monotonic()
    lock_key = "jarvis_legacy_history_sync_v1"
    lock_conn = None
    print(f"Jarvis legacy history sync loop started knowledge_interval={knowledge_interval}s owner_interval={owner_interval}s source_configured={bool(os.getenv('LEGACY_HISTORY_EXPORT_URL', '').strip())} token_configured={bool((os.getenv('JARVIS_HISTORY_MIGRATION_TOKEN') or os.getenv('JARVIS_KNOWLEDGE_TOKEN') or '').strip())}", flush=True)
    while True:
        # Render rolling deploys briefly run old and new instances together. A
        # PostgreSQL advisory lock ensures only one instance performs the backfill.
        if lock_conn is None:
            candidate = None
            try:
                candidate = _connect()
                candidate.autocommit = True
                acquired = candidate.execute(
                    "SELECT pg_try_advisory_lock(hashtext(%s)::bigint)",
                    (lock_key,),
                ).fetchone()[0]
                if acquired:
                    lock_conn = candidate
                    print("Jarvis legacy history sync distributed lock acquired", flush=True)
                else:
                    candidate.close()
                    print("Jarvis legacy history sync held by another instance; this instance will wait", flush=True)
                    time.sleep(knowledge_interval)
                    continue
            except Exception as exc:
                if candidate is not None:
                    try:
                        candidate.close()
                    except Exception:
                        pass
                print("Jarvis legacy history sync lock unavailable: " + type(exc).__name__, flush=True)
                time.sleep(knowledge_interval)
                continue
        try:
            # Keep the session-level advisory lock alive and detect a dropped DB connection.
            lock_conn.execute("SELECT 1")
        except Exception as exc:
            try:
                lock_conn.close()
            except Exception:
                pass
            lock_conn = None
            print("Jarvis legacy history sync lock connection lost: " + type(exc).__name__, flush=True)
            time.sleep(knowledge_interval)
            continue
        try:
            now = time.monotonic()
            if now - last_owner_sync >= owner_interval:
                result = restore_from_legacy()
                last_owner_sync = now
                print("Jarvis periodic legacy history sync: " + json.dumps({
                    "incremental_imported": result.get("incremental_imported", {}),
                    "extended_engines_imported": result.get("extended_engines_imported", {}),
                    "knowledge_events_imported": result.get("knowledge_events_imported", {}),
                    "practice_imported": result.get("practice_imported", {}),
                }, default=str), flush=True)
            else:
                source = os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip()
                token = (os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN") or os.getenv("JARVIS_KNOWLEDGE_TOKEN") or "").strip()
                with _connect() as conn:
                    result = _import_legacy_knowledge_events(conn, source, token)
                    sqlite_result = _import_legacy_sqlite_rows(conn, source, token)
                    conn.commit()
                if int(result.get("inserted", 0) or 0) > 0:
                    print("Jarvis live legacy knowledge sync: " + json.dumps(result, default=str), flush=True)
                if int(sqlite_result.get("inserted", 0) or 0) > 0:
                    print("Jarvis live original SQLite journal sync: " + json.dumps(sqlite_result, default=str), flush=True)
        except Exception as exc:
            print("Jarvis live legacy history sync failed: " + type(exc).__name__ + ": " + str(exc)[:300], flush=True)
        time.sleep(knowledge_interval)

def _start_legacy_history_sync():
    global _LEGACY_SYNC_THREAD
    with _LEGACY_SYNC_THREAD_LOCK:
        if _LEGACY_SYNC_THREAD is not None and _LEGACY_SYNC_THREAD.is_alive():
            return
        _LEGACY_SYNC_THREAD = threading.Thread(
            target=_legacy_history_sync_loop,
            name="jarvis-legacy-history-sync",
            daemon=True,
        )
        _LEGACY_SYNC_THREAD.start()


def startup_restore_if_configured():
    """Restore once, then keep the new account incrementally synced from the read-only source."""
    if not os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip():
        return {"skipped": True}
    # The full owner export is intentionally a one-time operation. Re-running it
    # on every web restart makes the legacy 512 MiB service rebuild a large JSON
    # snapshot and can OOM the source. The lightweight paged knowledge/SQLite
    # sync below continues after the initial import.
    try:
        with _connect() as conn:
            already_imported = (
                _table_exists(conn, "jarvis_history_migration_runs")
                and conn.execute(
                    "SELECT 1 FROM jarvis_history_migration_runs "
                    "WHERE migration_key='legacy_owner_history_v1'"
                ).fetchone()
            )
    except Exception as exc:
        print(
            "Jarvis startup history-state check failed; skipping heavy export "
            f"and starting incremental sync: {type(exc).__name__}",
            flush=True,
        )
        _start_legacy_history_sync()
        return {"skipped": True, "reason": "migration_state_unavailable"}
    if already_imported:
        print(
            "Jarvis legacy owner history already imported; skipping heavy startup export",
            flush=True,
        )
        _start_legacy_history_sync()
        return {"skipped": True, "already_imported": True}
    result = restore_from_legacy()
    _start_legacy_history_sync()
    return result
def _restore_full_strategy_history(conn, user_id):
    """Undo the old specialist display cutoff without deleting or rewriting any trade."""
    prior = conn.execute(
        "SELECT imported_counts FROM jarvis_history_migration_runs WHERE migration_key='legacy_owner_full_strategy_history_v1'"
    ).fetchone()
    if prior:
        return prior[0]
    cur = conn.execute("""
      UPDATE jarvis_strategy_accounts
      SET display_reset_v2_at=NULL, performance_reset_at=NULL
      WHERE user_id=%s
    """, (user_id,))
    account_rows = int(cur.rowcount or 0)
    engine_reset_rows = 0
    if _table_exists(conn, "jarvis_strategy_engine_scoreboard_resets"):
        reset = conn.execute("""
          UPDATE jarvis_strategy_engine_scoreboard_resets
          SET reset_at='1970-01-01 00:00:00+00'
          WHERE upper(strategy) IN ('SCALP','SNIPE','FLIP')
        """)
        engine_reset_rows = int(reset.rowcount or 0)
    counts = {"strategy_accounts": account_rows, "engine_reset_markers_cleared": engine_reset_rows}
    conn.execute(
        "INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts) VALUES('legacy_owner_full_strategy_history_v1',%s)",
        (Jsonb(counts),),
    )
    return counts


def _apply_specialist_scoreboard_reset(conn, user_id):
    # Deprecated: performance baselines must never hide previously settled trades.
    # _restore_full_strategy_history clears any old display cutoffs instead.
    return False


def _verified_scoreboards(conn, user_id):
    from jarvis_strategy_accounts import load_all_accounts
    from jarvis_learning import load_strategy_stats, ASSETS, STRATEGIES, strategy_stats
    accounts = load_all_accounts(conn, user_id)
    fields = ("wins", "losses", "flips", "ties", "win_rate_pct",
              "current_win_streak", "best_win_streak", "settled_trades")
    journal_overall = strategy_stats(conn.execute("""
      SELECT outcome FROM jarvis_strategy_journal
      WHERE user_id=%s AND settled_at IS NOT NULL
      ORDER BY settled_at DESC
    """, (user_id,)).fetchall())
    journal_strategies = {}
    for strategy in STRATEGIES:
        rows = conn.execute("""
          SELECT outcome FROM jarvis_strategy_journal
          WHERE user_id=%s AND strategy=%s AND settled_at IS NOT NULL
          ORDER BY settled_at DESC
        """, (user_id, strategy)).fetchall()
        journal_strategies[strategy] = strategy_stats(rows)
    engine_tables = (
        "jarvis_strategy_trades",
        "jarvis_strategy_trades_5m_quick",
        "jarvis_strategy_trades_15m_quick",
        "jarvis_strategy_trades_5m",
        "jarvis_strategy_trades_15m",
        "jarvis_strategy_trades_5m_risk_hold",
        "jarvis_strategy_trades_15m_risk_hold",
    )
    engines = {}
    for table in engine_tables:
        if not _table_exists(conn, table):
            continue
        def normalize_engine_rows(raw_rows):
            normalized_rows = []
            for row in raw_rows:
                asset, strategy, raw_outcome, realized_pct = row[:4]
                outcome = str(raw_outcome or "").upper()
                if outcome not in ("WIN","LOSS","FLIP","TIE"):
                    if realized_pct is None:
                        continue
                    outcome = "WIN" if float(realized_pct) > 0 else ("LOSS" if float(realized_pct) < 0 else "TIE")
                normalized_rows.append((str(asset or "UNKNOWN").upper(),
                                        str(strategy or "UNKNOWN").upper(), outcome))
            return normalized_rows

        rows = conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' ORDER BY closed_at DESC"
        ).fetchall()
        normalized = normalize_engine_rows(rows)
        by_strategy = {}
        by_asset = {}
        for asset, strategy, outcome in normalized:
            by_strategy.setdefault(strategy, []).append((outcome,))
            by_asset.setdefault(asset, []).append((outcome,))
        recent_7d_rows = normalize_engine_rows(conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' AND closed_at >= now()-interval '7 days' ORDER BY closed_at DESC"
        ).fetchall())
        recent_30d_rows = normalize_engine_rows(conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' AND closed_at >= now()-interval '30 days' ORDER BY closed_at DESC"
        ).fetchall())
        latest_100_rows = normalize_engine_rows(conn.execute(
            f"SELECT asset,strategy,outcome,realized_pct,closed_at FROM {table} WHERE status='CLOSED' ORDER BY closed_at DESC LIMIT 100"
        ).fetchall())
        engines[table] = {
            "closed_rows": len(normalized),
            "overall": strategy_stats([(outcome,) for _,_,outcome in normalized]),
            "strategies": {name: strategy_stats(values) for name, values in by_strategy.items()},
            "markets": {name: strategy_stats(values) for name, values in by_asset.items()},
            "recent_7d": strategy_stats([(outcome,) for _,_,outcome in recent_7d_rows]),
            "recent_30d": strategy_stats([(outcome,) for _,_,outcome in recent_30d_rows]),
            "latest_100": strategy_stats([(outcome,) for _,_,outcome in latest_100_rows]),
            "recent_7d_strategies": {
                name: strategy_stats([(outcome,) for _,strat,outcome in recent_7d_rows if strat == name])
                for name in sorted({strat for _,strat,_ in recent_7d_rows})
            },
            "latest_100_strategies": {
                name: strategy_stats([(outcome,) for _,strat,outcome in latest_100_rows if strat == name])
                for name in sorted({strat for _,strat,_ in latest_100_rows})
            },
        }
    knowledge = {}
    if _table_exists(conn, "jarvis_legacy_knowledge_events"):
        row = conn.execute("""
          SELECT count(*),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='WIN'),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='LOSS'),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='FLIP'),
                 count(*) FILTER (WHERE upper(COALESCE(outcome,''))='TIE')
          FROM jarvis_legacy_knowledge_events
        """).fetchone()
        total,kwins,klosses,kflips,kties = [int(v or 0) for v in row]
        def knowledge_summary(items):
            wins = sum(1 for x in items if str(x[1] or "").upper() == "WIN")
            losses = sum(1 for x in items if str(x[1] or "").upper() == "LOSS")
            flips = sum(1 for x in items if str(x[1] or "").upper() == "FLIP")
            ties = sum(1 for x in items if str(x[1] or "").upper() == "TIE")
            return {
                "settled": wins + losses + flips + ties,
                "wins": wins, "losses": losses, "flips": flips, "ties": ties,
                "win_rate_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None,
            }

        settled_rows = conn.execute("""
          SELECT bot,asset,timeframe,received_at,upper(COALESCE(outcome,'')),source_id
          FROM jarvis_legacy_knowledge_events
          WHERE event_type='settled_outcome'
          ORDER BY received_at DESC,source_id DESC
        """).fetchall()
        by_bot = {}
        by_bot_7d = {}
        by_bot_30d = {}
        by_bot_latest100 = {}
        by_market_30d = {}
        now_7d,now_30d = conn.execute(
            "SELECT now()-interval '7 days', now()-interval '30 days'"
        ).fetchone()
        for bot,asset,timeframe,received_at,outcome,source_id in settled_rows:
            by_bot.setdefault(str(bot or "unknown"), []).append((received_at,outcome))
            if received_at is not None and received_at >= now_7d:
                by_bot_7d.setdefault(str(bot or "unknown"), []).append((received_at,outcome))
            if received_at is not None and received_at >= now_30d:
                by_bot_30d.setdefault(str(bot or "unknown"), []).append((received_at,outcome))
                key = (str(bot or "unknown"),str(asset or "unknown"),str(timeframe or "unknown"))
                by_market_30d.setdefault(key, []).append((received_at,outcome))
        for bot,items in by_bot.items():
            by_bot_latest100[bot] = items[:100]
        knowledge = {
            "total_events": total, "wins": kwins, "losses": klosses,
            "flips": kflips, "ties": kties,
            "win_rate_pct": round(100 * kwins / (kwins + klosses), 1) if kwins + klosses else None,
            "all_time_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot.items()},
            "last_7d_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot_7d.items()},
            "last_30d_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot_30d.items()},
            "latest_100_by_bot": {bot: knowledge_summary(items) for bot,items in by_bot_latest100.items()},
            "last_30d_by_market": [
                {"bot":key[0],"asset":key[1],"timeframe":key[2],**knowledge_summary(items)}
                for key,items in sorted(by_market_30d.items(), key=lambda x: len(x[1]), reverse=True)
            ][:60],
            "event_types": [dict(event_type=r[0],outcome=r[1],count=int(r[2] or 0))
                for r in conn.execute("""
                  SELECT event_type,outcome,count(*) FROM jarvis_legacy_knowledge_events
                  GROUP BY event_type,outcome ORDER BY count(*) DESC LIMIT 50
                """).fetchall()],
        }
    return {
        "accounts": {name: {key: account.get(key) for key in fields}
                     for name, account in accounts.items()},
        "journal": {"overall": journal_overall, "strategies": journal_strategies},
        "markets": {asset: load_strategy_stats(conn, user_id, asset=asset)
                    for asset in ASSETS},
        "engines": engines,
        "knowledge": knowledge,
    }


@router.get("/api/v1/internal/history-knowledge-events")
def export_knowledge_events(request: FastAPIRequest, after_id: int = 0, limit: int = 2500):
    """Page the legacy learning-event ledger without loading 55k rows in one response."""
    _authorized(request)
    limit = max(1, min(int(limit or 2500), 5000))
    with _connect() as conn:
        if not _table_exists(conn, "jarvis_knowledge_events"):
            return {"rows": [], "next_after_id": int(after_id or 0), "total": 0, "has_more": False}
        rows = [row[0] for row in conn.execute("""
          SELECT to_jsonb(t) FROM jarvis_knowledge_events t
          WHERE id > %s ORDER BY id ASC LIMIT %s
        """, (int(after_id or 0), limit)).fetchall()]
        total = int(conn.execute("SELECT count(*) FROM jarvis_knowledge_events").fetchone()[0] or 0)
    next_id = max([int(row.get("id") or 0) for row in rows], default=int(after_id or 0))
    return {"rows": rows, "next_after_id": next_id, "total": total, "has_more": len(rows) == limit}



def _import_legacy_sqlite_rows(conn, source, token):
    """Incrementally copy the original worker's SQLite journals as immutable evidence."""
    _ensure_legacy_archive_schema(conn)
    after_id = int(conn.execute("SELECT COALESCE(MAX(source_row_id),0) FROM jarvis_legacy_scanner_rows").fetchone()[0] or 0)
    endpoint = source.rstrip("/").rsplit("/", 1)[0] + "/history-sqlite-rows"
    imported = 0
    total = None
    pages = 0
    while True:
        req = Request(
            endpoint + f"?after_id={after_id}&limit=1000",
            headers={"x-jarvis-history-token": token},
            method="GET",
        )
        with urlopen(req, timeout=45) as response:
            page = json.loads(response.read().decode("utf-8"))
        rows = page.get("rows") or []
        total = int(page.get("total") or 0)
        if not rows:
            break
        values = []
        for row in rows:
            data = row.get("row_data") or {}
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except Exception:
                    data = {"raw": data}
            values.append((
                str(row.get("source_id") or ""), int(row.get("id") or 0),
                str(row.get("source_table") or ""), Jsonb(data),
            ))
        cur = conn.cursor()
        cur.executemany("""
          INSERT INTO jarvis_legacy_scanner_rows(source_id,source_row_id,source_table,row_data)
          VALUES(%s,%s,%s,%s)
          ON CONFLICT(source_id) DO NOTHING
        """, values)
        imported += max(0, int(cur.rowcount or 0))
        after_id = max(int(row.get("id") or 0) for row in rows)
        pages += 1
        conn.commit()
        print(f"Jarvis original SQLite journal import progress: {after_id}/{total}; page={pages}", flush=True)
        if not page.get("has_more"):
            break
    result = {"inserted": imported, "source_total": total or 0, "pages": pages, "last_source_row_id": after_id}
    conn.execute(
        """INSERT INTO jarvis_history_migration_runs(migration_key,imported_counts)
           VALUES('legacy_original_sqlite_journals_v1',%s)
           ON CONFLICT(migration_key) DO UPDATE
           SET completed_at=now(), imported_counts=EXCLUDED.imported_counts""",
        (Jsonb(result),),
    )
    return result


def restore_from_legacy():
    source = os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip()
    token = (os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN") or os.getenv("JARVIS_KNOWLEDGE_TOKEN") or "").strip()
    if not source or not token:
        return {"ok": False, "skipped": True, "reason": "legacy source not configured"}
    req = Request(source, headers={"x-jarvis-history-token": token}, method="GET")
    try:
        import json
        with urlopen(req, timeout=45) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"Could not read the legacy history source: HTTP {exc.code}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not reach the legacy history source: {type(exc.reason).__name__}") from exc
    except Exception as exc:
        raise RuntimeError(f"Could not read the legacy history source: {type(exc).__name__}") from exc
    if payload.get("format") != "jarvis-history-v1":
        raise RuntimeError("Legacy history format did not match")
    print("Jarvis legacy source row counts: " + str({k: len(payload.get(k, [])) for k in ("journal","account_events","positions","engine_5m","engine_15m","engine_5m_risk","engine_15m_risk","engine_generic","engine_5m_quick","engine_15m_quick","practice_runs","practice_calls")}), flush=True)
    print("Jarvis legacy knowledge event summary: " + json.dumps(payload.get("knowledge_event_summary", [])), flush=True)
    print("Jarvis legacy table inventory: " + json.dumps(payload.get("table_inventory", [])), flush=True)
    print("Jarvis legacy additional table schemas: " + json.dumps(payload.get("table_columns", {})), flush=True)
    print("Jarvis legacy additional table row counts: " + json.dumps(payload.get("table_row_counts", {})), flush=True)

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
            # Re-pull append-only and newly settled history. Inserts are conflict-safe
            # or deduplicated, so existing settled outcomes are never rewritten.
            incremental_imported = {
                "journal": _insert_journal(conn, payload.get("journal", []), user_id),
                "account_events": _insert_events(conn, payload.get("account_events", []), user_id),
                "positions": _insert_positions(conn, payload.get("positions", []), user_id),
                "engine_5m": _insert_engine(conn, payload.get("engine_5m", []), "jarvis_strategy_trades_5m"),
                "engine_15m": _insert_engine(conn, payload.get("engine_15m", []), "jarvis_strategy_trades_15m"),
                "engine_5m_risk": _insert_engine(conn, payload.get("engine_5m_risk", []), "jarvis_strategy_trades_5m_risk_hold"),
                "engine_15m_risk": _insert_engine(conn, payload.get("engine_15m_risk", []), "jarvis_strategy_trades_15m_risk_hold"),
            }
            extended_engines_imported = _import_extended_engine_history(conn, payload)
            knowledge_events_imported = _import_legacy_knowledge_events(conn, source, token)
            sqlite_journals_imported = _import_legacy_sqlite_rows(conn, source, token)
            full_history_restored = _restore_full_strategy_history(conn, user_id)
            verified = _verified_scoreboards(conn, user_id)
            practice_imported = _import_practice_history(conn, payload)
            verified_practice = _verified_practice_stats(conn)
            conn.commit()
            print("Jarvis incremental history sync: " + json.dumps({
                "owner_history": incremental_imported,
                "extended_engines": extended_engines_imported,
                "knowledge_events": knowledge_events_imported,
                "original_sqlite_journals": sqlite_journals_imported,
                "practice_history": practice_imported,
            }, default=str), flush=True)
            return {"ok": True, "already_imported": True, "full_history_restored": full_history_restored,
                    "imported": prior[0], "incremental_imported": incremental_imported,
                    "extended_engines_imported": extended_engines_imported,
                    "knowledge_events_imported": knowledge_events_imported,
                    "sqlite_journals_imported": sqlite_journals_imported,
                    "verified": verified, "practice_imported": practice_imported,
                    "verified_practice": verified_practice}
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
        practice_imported = _import_practice_history(conn, payload)
        extended_engines_imported = _import_extended_engine_history(conn, payload)
        knowledge_events_imported = _import_legacy_knowledge_events(conn, source, token)
        sqlite_journals_imported = _import_legacy_sqlite_rows(conn, source, token)
        full_history_restored = _restore_full_strategy_history(conn, user_id)
        verified = _verified_scoreboards(conn, user_id)
        verified_practice = _verified_practice_stats(conn)
        conn.commit()
    return {"ok": True, "imported": counts, "full_history_restored": full_history_restored,
            "extended_engines_imported": extended_engines_imported,
            "knowledge_events_imported": knowledge_events_imported,
            "sqlite_journals_imported": sqlite_journals_imported,
            "verified": verified, "practice_imported": practice_imported,
            "verified_practice": verified_practice,
            "note": "Historical performance cutoffs were cleared; original Scalp, Snipe and Flip records and streaks are included."}


@router.get("/api/v1/internal/history-restore")
def restore_history(request: FastAPIRequest):
    """One-shot owner-only pull from the legacy app into this app's current database."""
    _authorized(request)
    try:
        return restore_from_legacy()
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Historical restore failed safely") from exc


_LEGACY_SYNC_THREAD = None
_LEGACY_SYNC_THREAD_LOCK = threading.Lock()


def _legacy_history_sync_loop():
    """Keep the new account's legacy mirror current without touching the source account."""
    knowledge_interval = max(10, int(os.getenv("JARVIS_LEGACY_KNOWLEDGE_SYNC_SECONDS", "20")))
    owner_interval = max(120, int(os.getenv("JARVIS_LEGACY_OWNER_SYNC_SECONDS", "1800")))
    last_owner_sync = time.monotonic()
    print(f"Jarvis legacy history sync loop started knowledge_interval={knowledge_interval}s owner_interval={owner_interval}s source_configured={bool(os.getenv('LEGACY_HISTORY_EXPORT_URL', '').strip())} token_configured={bool((os.getenv('JARVIS_HISTORY_MIGRATION_TOKEN') or os.getenv('JARVIS_KNOWLEDGE_TOKEN') or '').strip())}", flush=True)
    while True:
        try:
            now = time.monotonic()
            if now - last_owner_sync >= owner_interval:
                result = restore_from_legacy()
                last_owner_sync = now
                print("Jarvis periodic legacy history sync: " + json.dumps({
                    "incremental_imported": result.get("incremental_imported", {}),
                    "extended_engines_imported": result.get("extended_engines_imported", {}),
                    "knowledge_events_imported": result.get("knowledge_events_imported", {}),
                    "practice_imported": result.get("practice_imported", {}),
                }, default=str), flush=True)
            else:
                source = os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip()
                token = (os.getenv("JARVIS_HISTORY_MIGRATION_TOKEN") or os.getenv("JARVIS_KNOWLEDGE_TOKEN") or "").strip()
                with _connect() as conn:
                    result = _import_legacy_knowledge_events(conn, source, token)
                    sqlite_result = _import_legacy_sqlite_rows(conn, source, token)
                    conn.commit()
                if int(result.get("inserted", 0) or 0) > 0:
                    print("Jarvis live legacy knowledge sync: " + json.dumps(result, default=str), flush=True)
                if int(sqlite_result.get("inserted", 0) or 0) > 0:
                    print("Jarvis live original SQLite journal sync: " + json.dumps(sqlite_result, default=str), flush=True)
        except Exception as exc:
            print("Jarvis live legacy history sync failed: " + type(exc).__name__ + ": " + str(exc)[:300], flush=True)
        time.sleep(knowledge_interval)


def _start_legacy_history_sync():
    global _LEGACY_SYNC_THREAD
    with _LEGACY_SYNC_THREAD_LOCK:
        if _LEGACY_SYNC_THREAD is not None and _LEGACY_SYNC_THREAD.is_alive():
            return
        _LEGACY_SYNC_THREAD = threading.Thread(
            target=_legacy_history_sync_loop,
            name="jarvis-legacy-history-sync",
            daemon=True,
        )
        _LEGACY_SYNC_THREAD.start()


def startup_restore_if_configured():
    """Restore once, then keep the new account incrementally synced from the read-only source."""
    if not os.getenv("LEGACY_HISTORY_EXPORT_URL", "").strip():
        return {"skipped": True}
    # The full owner export is intentionally a one-time operation. Re-running it
    # on every web restart makes the legacy 512 MiB service rebuild a large JSON
    # snapshot and can OOM the source. The lightweight paged knowledge/SQLite
    # sync below continues after the initial import.
    try:
        with _connect() as conn:
            already_imported = (
                _table_exists(conn, "jarvis_history_migration_runs")
                and conn.execute(
                    "SELECT 1 FROM jarvis_history_migration_runs "
                    "WHERE migration_key='legacy_owner_history_v1'"
                ).fetchone()
            )
    except Exception as exc:
        print(
            "Jarvis startup history-state check failed; skipping heavy export "
            f"and starting incremental sync: {type(exc).__name__}",
            flush=True,
        )
        _start_legacy_history_sync()
        return {"skipped": True, "reason": "migration_state_unavailable"}
    if already_imported:
        print(
            "Jarvis legacy owner history already imported; skipping heavy startup export",
            flush=True,
        )
        _start_legacy_history_sync()
        return {"skipped": True, "already_imported": True}
    result = restore_from_legacy()
    _start_legacy_history_sync()
    return result
