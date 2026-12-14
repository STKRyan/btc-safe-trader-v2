"""Isolated PostgreSQL concurrency tests for the worker-claim primitives.

Set WORKER_CONCURRENCY_TEST_DATABASE_URL to a disposable database whose database
name contains 'test'. Tests create and drop only a uniquely named schema there.
No production URL is accepted.
"""
import os
import threading
import unittest
import uuid
from urllib.parse import urlparse

try:
    import psycopg
except ImportError:  # pragma: no cover - dependency is part of the worker runtime
    psycopg = None


TEST_URL = os.getenv("WORKER_CONCURRENCY_TEST_DATABASE_URL", "").strip()
if TEST_URL:
    database_name = urlparse(TEST_URL).path.rsplit("/", 1)[-1].lower()
    if "test" not in database_name:
        raise RuntimeError(
            "Refusing concurrency tests: database name must contain 'test'. "
            "Use a disposable WORKER_CONCURRENCY_TEST_DATABASE_URL."
        )


@unittest.skipUnless(TEST_URL and psycopg, "requires isolated WORKER_CONCURRENCY_TEST_DATABASE_URL and psycopg")
class PostgreSQLWorkerConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = "worker_concurrency_test_" + uuid.uuid4().hex
        with psycopg.connect(TEST_URL, autocommit=True) as conn:
            conn.execute(f'CREATE SCHEMA "{cls.schema}"')

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(TEST_URL, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE')

    def connect(self):
        conn = psycopg.connect(TEST_URL, autocommit=True)
        conn.execute(f'SET search_path TO "{self.schema}"')
        return conn

    def setUp(self):
        with self.connect() as conn:
            conn.execute("""
              CREATE TABLE jobs (
                job_key TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'pending',
                worker_id TEXT,
                lease_expires_at TIMESTAMPTZ
              )
            """)
            conn.execute("""
              CREATE TABLE opportunities (
                opportunity_key TEXT PRIMARY KEY,
                call_id BIGINT UNIQUE
              )
            """)
            conn.execute("""
              CREATE TABLE positions (
                id BIGINT PRIMARY KEY,
                outcome TEXT,
                realized_pnl NUMERIC(16,8)
              )
            """)
            conn.execute("""
              CREATE TABLE settlement_events (
                call_id BIGINT PRIMARY KEY,
                outcome TEXT NOT NULL,
                realized_pnl NUMERIC(16,8) NOT NULL
              )
            """)

    def tearDown(self):
        with self.connect() as conn:
            conn.execute("DROP TABLE IF EXISTS settlement_events,positions,opportunities,jobs CASCADE")

    def test_two_workers_cannot_claim_the_same_locked_job(self):
        with self.connect() as conn:
            conn.execute("INSERT INTO jobs(job_key) VALUES('market:BTC:5m:window-1')")
        locked = threading.Event()
        release = threading.Event()
        results = {}

        def first_worker():
            with self.connect() as conn:
                with conn.transaction():
                    row = conn.execute("""
                      SELECT job_key FROM jobs WHERE status='pending'
                      ORDER BY job_key FOR UPDATE SKIP LOCKED LIMIT 1
                    """).fetchone()
                    results["first"] = row[0] if row else None
                    locked.set()
                    release.wait(timeout=10)
                    if row:
                        conn.execute(
                            "UPDATE jobs SET status='claimed',worker_id='worker-1' WHERE job_key=%s",
                            (row[0],),
                        )

        thread = threading.Thread(target=first_worker)
        thread.start()
        self.assertTrue(locked.wait(timeout=10))
        with self.connect() as conn:
            with conn.transaction():
                row = conn.execute("""
                  SELECT job_key FROM jobs WHERE status='pending'
                  ORDER BY job_key FOR UPDATE SKIP LOCKED LIMIT 1
                """).fetchone()
                results["second"] = row[0] if row else None
        release.set()
        thread.join(timeout=10)
        self.assertEqual(results["first"], "market:BTC:5m:window-1")
        self.assertIsNone(results["second"])

    def test_duplicate_opportunity_key_is_rejected(self):
        with self.connect() as conn:
            first = conn.execute("""
              INSERT INTO opportunities(opportunity_key,call_id)
              VALUES('run-1:BTC:5m:window-1',101)
              ON CONFLICT(opportunity_key) DO NOTHING RETURNING call_id
            """).fetchone()
            second = conn.execute("""
              INSERT INTO opportunities(opportunity_key,call_id)
              VALUES('run-1:BTC:5m:window-1',102)
              ON CONFLICT(opportunity_key) DO NOTHING RETURNING call_id
            """).fetchone()
        self.assertEqual(first[0], 101)
        self.assertIsNone(second)

    def test_settlement_and_accounting_event_are_applied_once(self):
        with self.connect() as conn:
            conn.execute("INSERT INTO positions(id) VALUES(7)")
        outcomes = []

        def settle(pnl):
            with self.connect() as conn:
                with conn.transaction():
                    row = conn.execute("""
                      UPDATE positions SET outcome='WIN',realized_pnl=%s
                      WHERE id=7 AND outcome IS NULL RETURNING id
                    """, (pnl,)).fetchone()
                    if not row:
                        outcomes.append(False)
                        return
                    conn.execute("""
                      INSERT INTO settlement_events(call_id,outcome,realized_pnl)
                      VALUES(7,'WIN',%s) ON CONFLICT(call_id) DO NOTHING
                    """, (pnl,))
                    outcomes.append(True)

        threads = [threading.Thread(target=settle, args=(1.25,)),
                   threading.Thread(target=settle, args=(1.25,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(sorted(outcomes), [False, True])
        with self.connect() as conn:
            row = conn.execute("""
              SELECT p.realized_pnl,count(e.call_id)
              FROM positions p JOIN settlement_events e ON e.call_id=p.id
              WHERE p.id=7 GROUP BY p.realized_pnl
            """).fetchone()
        self.assertEqual(float(row[0]), 1.25)
        self.assertEqual(row[1], 1)

    def test_expired_claim_can_be_recovered(self):
        with self.connect() as conn:
            conn.execute("""
              INSERT INTO jobs(job_key,status,worker_id,lease_expires_at)
              VALUES('settle:9','claimed','crashed-worker',now()-interval '1 minute')
            """)
            recovered = conn.execute("""
              UPDATE jobs SET worker_id='recovery-worker',
                lease_expires_at=now()+interval '90 seconds'
              WHERE job_key='settle:9' AND status='claimed'
                AND lease_expires_at<=now()
              RETURNING worker_id
            """).fetchone()
        self.assertEqual(recovered[0], "recovery-worker")

    def test_historical_statistics_do_not_change_on_duplicate_settlement(self):
        with self.connect() as conn:
            conn.execute("INSERT INTO positions(id,outcome,realized_pnl) VALUES(1,'WIN',1),(2,'LOSS',-1)")
            before = conn.execute("""
              SELECT count(*),count(*) FILTER (WHERE outcome='WIN'),
                     count(*) FILTER (WHERE outcome='LOSS'),sum(realized_pnl)
              FROM positions
            """).fetchone()
            conn.execute("""
              UPDATE positions SET outcome='WIN',realized_pnl=99
              WHERE id=1 AND outcome IS NULL
            """)
            after = conn.execute("""
              SELECT count(*),count(*) FILTER (WHERE outcome='WIN'),
                     count(*) FILTER (WHERE outcome='LOSS'),sum(realized_pnl)
              FROM positions
            """).fetchone()
        self.assertEqual(before, after)

    def test_global_shared_process_lock_remains_exclusive(self):
        first = self.connect()
        second = self.connect()
        try:
            self.assertTrue(first.execute(
                "SELECT pg_try_advisory_lock(781204993)"
            ).fetchone()[0])
            self.assertFalse(second.execute(
                "SELECT pg_try_advisory_lock(781204993)"
            ).fetchone()[0])
        finally:
            first.execute("SELECT pg_advisory_unlock(781204993)")
            first.close()
            second.close()


if __name__ == "__main__":
    unittest.main()
