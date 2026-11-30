from __future__ import annotations

import hashlib
import os
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations"


def main() -> None:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise SystemExit("DATABASE_URL is not configured; no changes made.")

    files = sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise SystemExit("No migration files found; no changes made.")

    # Never print the connection URL or driver exception details.
    try:
        with psycopg.connect(database_url, connect_timeout=5) as conn:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                             ("obsidian-schema-migrations",))
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS app_schema_migrations (
                        version TEXT PRIMARY KEY,
                        checksum_sha256 TEXT NOT NULL,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                """)
                for path in files:
                    version = path.name
                    sql = path.read_text(encoding="utf-8")
                    checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
                    row = conn.execute(
                        "SELECT checksum_sha256 FROM app_schema_migrations WHERE version = %s",
                        (version,),
                    ).fetchone()
                    if row:
                        if row[0] != checksum:
                            raise RuntimeError(f"Applied migration checksum changed: {version}")
                        print(f"Already applied: {version}")
                        continue
                    conn.execute(sql)
                    conn.execute(
                        "INSERT INTO app_schema_migrations(version, checksum_sha256) VALUES (%s, %s)",
                        (version, checksum),
                    )
                    print(f"Applied: {version}")
        print("Migration run completed.")
    except Exception as exc:
        # The exception text may include infrastructure details; show only its class.
        raise SystemExit(f"Migration failed ({type(exc).__name__}); no success was recorded.") from None


if __name__ == "__main__":
    main()
