# Obsidian database migrations

These migrations are additive and separate customer identity data from market-feed data.

Run from the repository root in an environment that has the Obsidian service's private
Render network access and the same private `DATABASE_URL` environment variable:

```bash
python scripts/migrate.py
```

The runner takes a PostgreSQL advisory lock, records SHA-256 checksums, and refuses to
silently accept edits to already-applied migrations. It never prints the database URL
or raw driver errors.

Do not expose the database publicly or add broad external IP allowlist entries to run
migrations. Do not put the database URL in source control, chat, or logs.

The first migration creates only account, session, email-token, MFA-recovery, and
security-audit tables. It does not create exchange credential storage or enable trading.
