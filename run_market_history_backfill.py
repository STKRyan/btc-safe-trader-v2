"""Guarded one-time historical market import on the existing Jarvis worker.

Enabled only with JARVIS_HISTORY_BACKFILL=enabled. Uses the existing DATABASE_URL,
checks the exact target database before creating any tables, holds a PostgreSQL
advisory lock across the import, and stops at the configured DB-size ceiling.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

JOB_KEY = "kalshi-polymarket-full-history-v1"
ADVISORY_LOCK_ID = 2026121507
EXPECTED_DATABASE_DEFAULT = "master_trader_prod_db_fwof"
ASSETS = ("BTC", "ETH", "SOL", "XRP", "ZEC", "HYPE", "DOGE", "BNB", "GOLD", "SILVER", "OIL")


def _run_importer(command, env):
    """Stream importer output to Render logs and retain a short diagnostic tail."""
    process = subprocess.Popen(
        command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    tail = []
    assert process.stdout is not None
    for line in process.stdout:
        message = line.rstrip()
        print("JARVIS_HISTORY_IMPORT " + message, flush=True)
        tail.append(message)
        if len(tail) > 40:
            tail.pop(0)
    return process.wait(), tail


def _run_backfill():
    if os.getenv("JARVIS_HISTORY_BACKFILL", "").strip().lower() != "enabled":
        return
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        print("JARVIS_HISTORY_BACKFILL skipped reason=DATABASE_URL_missing", flush=True)
        return

    expected_database = os.getenv("JARVIS_HISTORY_EXPECTED_DATABASE", EXPECTED_DATABASE_DEFAULT)
    max_size_gb = os.getenv("JARVIS_HISTORY_MAX_DB_SIZE_GB", "4.0")
    # psycopg is already a required dependency of the existing worker. Import
    # lazily so the worker's normal startup remains unaffected when disabled.
    import psycopg

    with psycopg.connect(database_url, autocommit=True) as conn:
        actual_database = conn.execute("SELECT current_database()").fetchone()[0]
        if str(actual_database) != expected_database:
            print(
                "JARVIS_HISTORY_BACKFILL skipped reason=database_guard "
                f"expected={expected_database} actual={actual_database}",
                flush=True,
            )
            return

        acquired = bool(conn.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_ID,)).fetchone()[0])
        if not acquired:
            print("JARVIS_HISTORY_BACKFILL skipped reason=another_instance_owns_lock", flush=True)
            return

        try:
            conn.execute("""
              CREATE TABLE IF NOT EXISTS jarvis_market_history_backfill_control (
                job_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                started_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ,
                exit_code INTEGER,
                detail TEXT
              )
            """)
            row = conn.execute(
                "SELECT status FROM jarvis_market_history_backfill_control WHERE job_key=%s",
                (JOB_KEY,),
            ).fetchone()
            if row and row[0] in ("completed", "stopped_size_guard"):
                print(f"JARVIS_HISTORY_BACKFILL skipped reason=already_{row[0]}", flush=True)
                return

            conn.execute("""
              INSERT INTO jarvis_market_history_backfill_control
                (job_key,status,started_at,finished_at,exit_code,detail)
              VALUES (%s,'running',NOW(),NULL,NULL,NULL)
              ON CONFLICT(job_key) DO UPDATE SET
                status='running',started_at=NOW(),finished_at=NULL,exit_code=NULL,detail=NULL
            """, (JOB_KEY,))

            script = Path(__file__).resolve().parent / "scripts" / "market_ingest.py"
            if not script.is_file():
                raise FileNotFoundError(f"Historical importer missing: {script}")
            command = [
                sys.executable, str(script),
                "--backend", "postgres",
                "--expected-database", expected_database,
                "--max-db-size-gb", str(max_size_gb),
                "--assets", *ASSETS,
                "--providers", "kalshi", "polymarket",
                "--start", "2020-01-01T00:00:00Z",
                "--interval", "60",
                "--fidelity", "5",
                "--recent-days", "60",
            ]
            print(
                "JARVIS_HISTORY_BACKFILL started "
                f"database={expected_database} assets={len(ASSETS)} "
                f"max_db_size_gb={max_size_gb}",
                flush=True,
            )
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            exit_code, log_tail = _run_importer(command, env)
            max_size = float(max_size_gb)
            current_size = int(conn.execute("SELECT pg_database_size(current_database())").fetchone()[0])
            size_limit = int(max_size * 1024**3) if max_size > 0 else None
            if exit_code == 0:
                status = "completed"
            elif size_limit is not None and current_size >= size_limit:
                status = "stopped_size_guard"
            else:
                status = "failed"
            detail = (
                f"importer_exit_code={exit_code};database_size_bytes={current_size};"
                f"log_tail={' | '.join(log_tail)[-1000:]}"
            )
            conn.execute("""
              UPDATE jarvis_market_history_backfill_control
              SET status=%s,finished_at=NOW(),exit_code=%s,detail=%s
              WHERE job_key=%s
            """, (status, exit_code, detail, JOB_KEY))
            print(f"JARVIS_HISTORY_BACKFILL {status} {detail}", flush=True)
        except Exception as exc:
            try:
                conn.execute("""
                  UPDATE jarvis_market_history_backfill_control
                  SET status='failed',finished_at=NOW(),detail=%s
                  WHERE job_key=%s
                """, (f"{type(exc).__name__}: {str(exc)[:500]}", JOB_KEY))
            except Exception:
                pass
            print(
                f"JARVIS_HISTORY_BACKFILL failed error={type(exc).__name__} "
                f"message={str(exc)[:250]}",
                flush=True,
            )
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_ID,))


def start_market_history_backfill_if_enabled():
    """Start the optional import once in the primary worker process."""
    if os.getenv("JARVIS_HISTORY_BACKFILL", "").strip().lower() != "enabled":
        return None
    thread = threading.Thread(
        target=_run_backfill,
        name="jarvis-market-history-backfill",
        daemon=True,
    )
    thread.start()
    print("JARVIS_HISTORY_BACKFILL thread_started=true", flush=True)
    return thread
