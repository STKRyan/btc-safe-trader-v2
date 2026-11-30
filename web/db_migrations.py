from __future__ import annotations

import os
from pathlib import Path

import psycopg


def apply_pending_migrations() -> list[str]:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        return []
    migration_dir = Path(__file__).resolve().parent.parent / "migrations"
    applied: list[str] = []
    with psycopg.connect(database_url, connect_timeout=8) as conn:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("obsidian_schema_migrations",))
            conn.execute("""
                CREATE TABLE IF NOT EXISTS obsidian_web_schema_migrations (
                    filename TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            for path in sorted(migration_dir.glob("[0-9][0-9][0-9]_*.sql")):
                exists = conn.execute(
                    "SELECT 1 FROM obsidian_web_schema_migrations WHERE filename=%s",
                    (path.name,),
                ).fetchone()
                if exists:
                    continue
                sql = path.read_text(encoding="utf-8")
                # Migration files are trusted, version-controlled SQL with no user input.
                conn.execute(sql, prepare=False)
                conn.execute(
                    "INSERT INTO obsidian_web_schema_migrations(filename) VALUES(%s)",
                    (path.name,),
                )
                applied.append(path.name)
    return applied
