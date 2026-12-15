import datetime
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from market_history_context import (
    clear_historical_market_context_cache,
    load_historical_market_context,
)


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)


class FakeConnection:
    def __init__(self, rows=None, sample_rows=None, error=None):
        self.rows = list(rows or [])
        self.sample_rows = list(sample_rows or [])
        self.error = error
        self.calls = 0

    def execute(self, query, params):
        self.calls += 1
        self.asserted_asset = params[0]
        if self.error:
            raise self.error
        return FakeResult(self.sample_rows if "resolved" in query else self.rows)


class UndefinedTableError(Exception):
    sqlstate = "42P01"


class HistoricalMarketContextTests(unittest.TestCase):
    def setUp(self):
        clear_historical_market_context_cache()

    def test_returns_provider_and_resolution_coverage_without_vote(self):
        first = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        latest = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)
        conn = FakeConnection(
            rows=[
                ("polymarket", 5, 120, 3, first, latest),
                ("polymarket", 180, 40, 3, first, latest),
                ("kalshi", 60, 80, 2, first, latest),
            ],
            sample_rows=[("market-1", "token-1", "Bitcoin Up or Down", "Yes", 1.0, latest)],
        )
        result = load_historical_market_context(conn, "btc", 5, now=100.0)
        self.assertTrue(result["available"])
        self.assertEqual(result["asset"], "BTC")
        self.assertEqual(result["observation_count"], 240)
        self.assertEqual(len(result["coverage"]), 3)
        self.assertFalse(result["used_for_vote"])
        self.assertEqual(result["resolved_samples"][0]["final_probability"], 1.0)
        self.assertEqual(result["resolved_samples"][0]["outcome"], "Yes")
        self.assertEqual(conn.asserted_asset, "BTC")

    def test_missing_archive_table_abstains_cleanly(self):
        conn = FakeConnection(error=UndefinedTableError("missing"))
        result = load_historical_market_context(conn, "ETH", 15, now=100.0)
        self.assertFalse(result["available"])
        self.assertFalse(result["used_for_vote"])
        self.assertIn("not been created", result["reason"])

    def test_optional_archive_query_error_does_not_break_scanner_context(self):
        class QueryError(Exception):
            sqlstate = "XX000"
        result = load_historical_market_context(
            FakeConnection(error=QueryError("temporary")), "DOGE", 5, now=100.0
        )
        self.assertFalse(result["available"])
        self.assertFalse(result["used_for_vote"])
        self.assertIn("unavailable", result["reason"])

    def test_empty_archive_reports_no_rows(self):
        result = load_historical_market_context(FakeConnection(), "SOL", 5, now=100.0)
        self.assertFalse(result["available"])
        self.assertEqual(result["observation_count"], 0)

    def test_coverage_is_cached_per_asset_but_timeframe_is_updated(self):
        conn = FakeConnection([("kalshi", 60, 10, 1, None, None)])
        first = load_historical_market_context(conn, "BTC", 5, now=100.0)
        second = load_historical_market_context(conn, "BTC", 15, now=200.0)
        self.assertEqual(conn.calls, 2)
        self.assertEqual(first["timeframe_minutes"], 5)
        self.assertEqual(second["timeframe_minutes"], 15)


if __name__ == "__main__":
    unittest.main()
