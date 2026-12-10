import io
import json
import unittest
from unittest.mock import MagicMock, patch

from web import history_migration as hm


class _Result:
    def __init__(self, row=None, rowcount=1):
        self._row = row
        self.rowcount = rowcount

    def fetchone(self):
        return self._row


class _Cursor:
    def __init__(self):
        self.sql = None
        self.values = None
        self.rowcount = 0

    def executemany(self, sql, values):
        self.sql = sql
        self.values = values
        self.rowcount = len(values)


class _Connection:
    def __init__(self):
        self.statements = []
        self.cursor_instance = _Cursor()
        self.commits = 0

    def execute(self, sql, params=()):
        self.statements.append((sql, params))
        if "COALESCE(MAX(source_id::bigint),0)" in sql:
            return _Result((100,))
        if "SELECT 1 FROM obsidian_practice_runs" in sql:
            return _Result((1,))
        if "SELECT 1 FROM obsidian_practice_calls" in sql:
            return _Result(None)
        return _Result(rowcount=1)

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commits += 1

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class IncrementalHistorySyncTests(unittest.TestCase):
    def test_knowledge_import_continues_after_prior_migration(self):
        conn = _Connection()
        page = {
            "rows": [{
                "id": 101,
                "received_at": "2026-12-08T10:00:00Z",
                "bot": "multi",
                "asset": "BTC",
                "timeframe": "15",
                "event_type": "settled_outcome",
                "side": "UP",
                "initial_side": "UP",
                "score": 72,
                "market_score": 70,
                "flip_risk": 10,
                "outcome": "WIN",
                "features": {},
            }],
            "total": 101,
            "has_more": False,
        }
        with patch.object(hm, "urlopen", return_value=io.BytesIO(json.dumps(page).encode())):
            result = hm._import_legacy_knowledge_events(
                conn, "https://legacy.example/api/v1/internal/history-export", "test-token"
            )
        self.assertEqual(result, {
            "inserted": 1, "source_total": 101, "pages": 1, "last_source_id": 101
        })
        self.assertIn("INSERT INTO jarvis_legacy_knowledge_events", conn.cursor_instance.sql)
        self.assertTrue(any("ON CONFLICT(migration_key) DO UPDATE" in sql for sql, _ in conn.statements))
        self.assertEqual(conn.commits, 1)

    def test_engine_history_uses_idempotent_duplicate_guard(self):
        conn = _Connection()
        row = {
            "asset": "BTC", "strategy": "INITIAL", "direction": "UP",
            "entry_price": 90000.0, "target_price": 90500.0, "stop_price": 89700.0,
            "entry_score": 75, "status": "CLOSED", "outcome": "WIN",
            "realized_pct": 0.5, "opened_at": "2026-12-08T10:00:00Z",
            "closed_at": "2026-12-08T10:05:00Z",
        }
        self.assertEqual(hm._insert_engine(conn, [row], "jarvis_strategy_trades_5m"), 1)
        insert_sql = [sql for sql, _ in conn.statements if "INSERT INTO jarvis_strategy_trades_5m" in sql][0]
        self.assertIn("WHERE NOT EXISTS", insert_sql)
        self.assertIn("IS NOT DISTINCT FROM", insert_sql)


    def test_engine_history_creates_index_for_repeat_sync_lookup(self):
        conn = _Connection()
        hm._ensure_engine_table(conn, "jarvis_strategy_trades_15m")
        index_sql = [sql for sql, _ in conn.statements if "legacy_sync_idx" in sql]
        self.assertEqual(len(index_sql), 1)
        self.assertIn("(asset,strategy,direction,opened_at)", index_sql[0])

    def test_startup_restore_starts_live_sync_after_successful_restore(self):
        with patch.dict("os.environ", {"LEGACY_HISTORY_EXPORT_URL": "https://legacy.example/api/v1/internal/history-export"}):
            lock_conn = MagicMock()
            lock_conn.autocommit = True
            lock_conn.execute.return_value.fetchone.return_value = (True,)
            with patch.object(hm, "_connect", side_effect=[lock_conn, _Connection()]):
                with patch.object(hm, "_table_exists", return_value=False):
                    with patch.object(hm, "restore_from_legacy", return_value={"ok": True}) as restore:
                        with patch.object(hm, "_start_legacy_history_sync") as start_sync:
                            result = hm.startup_restore_if_configured()
        self.assertEqual(result, {"ok": True})
        restore.assert_called_once_with()
        start_sync.assert_called_once_with()

    def test_sqlite_archive_import_uses_bulk_idempotent_insert(self):
        conn = _Connection()
        page = {
            "rows": [{
                "id": 101,
                "source_id": "legacy-row-101",
                "source_table": "observations",
                "row_data": {"asset": "BTC", "timeframe": "5"},
            }],
            "total": 791293,
            "has_more": False,
        }
        with patch.object(hm, "_ensure_legacy_archive_schema"):
            with patch.object(hm, "_refresh_historical_performance_summary", return_value={"skipped": True}):
                with patch.object(hm, "urlopen", return_value=io.BytesIO(json.dumps(page).encode())):
                    result = hm._import_legacy_sqlite_rows(
                        conn, "https://legacy.example/api/v1/internal/history-export", "test-token"
                    )
        self.assertEqual(result, {
            "inserted": 1,
            "source_total": 791293,
            "pages": 1,
            "last_source_row_id": 101,
            "performance_summary": {"skipped": True},
        })
        insert_sql = [sql for sql, _ in conn.statements if "jsonb_to_recordset" in sql]
        self.assertEqual(len(insert_sql), 1)
        self.assertIn("ON CONFLICT(source_id) DO NOTHING", insert_sql[0])
        self.assertEqual(conn.commits, 2)

    def test_performance_summary_refresh_rebuilds_and_counts_flips(self):
        conn = _Connection()
        with patch.object(hm, "_table_exists", return_value=True):
            result = hm._refresh_historical_performance_summary(conn)
        self.assertEqual(result, {"scanner_rows": 0, "summary_rows": 0})
        sql = "\n".join(statement for statement, _ in conn.statements)
        self.assertIn("TRUNCATE TABLE jarvis_historical_performance_summary", sql)
        self.assertIn("count(*) FILTER (WHERE result='FLIP')", sql)
        self.assertIn("legacy_historical_performance_summary_v2", sql)

    def test_practice_history_checks_existing_settled_call_before_insert(self):
        conn = _Connection()
        payload = {
            "practice_runs": [{
                "run_id": "old-run", "status": "running", "target_settled": 200,
                "max_calls": 400, "started_at": "2026-12-02T19:46:42Z",
                "finished_at": None, "last_scan_at": "2026-12-08T10:00:00Z",
                "error_count": 0,
            }],
            "practice_calls": [{
                "run_id": "old-run", "asset": "BTC", "symbol": "BTCUSDT",
                "timeframe_minutes": 15, "strategy": "primary", "tier": "Legacy",
                "direction": "UP", "evidence_score": 70, "entry_price": 90000,
                "entry_at": "2026-12-08T10:00:00Z", "settle_at": "2026-12-08T10:15:00Z",
                "exit_price": 90100, "gross_return_pct": 0.1, "net_return_pct": 0.08,
                "outcome": "WIN", "evidence": {}, "settled_at": "2026-12-08T10:15:00Z",
                "created_at": "2026-12-08T10:00:00Z", "position_notional": 10,
                "quantity": 0.0001, "stop_price": 89700, "target_price": 90500,
                "stop_distance_pct": 0.3, "target_distance_pct": 0.5,
                "peak_return_pct": 0.12, "exit_reason": "target", "realized_pnl": 0.01,
            }],
        }
        result = hm._import_practice_history(conn, payload)
        self.assertEqual(result, {"runs": 1, "calls": 1})
        duplicate_check = [sql for sql, _ in conn.statements if "SELECT 1 FROM obsidian_practice_calls" in sql]
        self.assertEqual(len(duplicate_check), 1)
        self.assertIn("entry_price=%s::numeric", duplicate_check[0])


if __name__ == "__main__":
    unittest.main()
