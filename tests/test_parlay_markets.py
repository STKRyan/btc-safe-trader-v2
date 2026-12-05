import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
from parlay_markets import normalize_market


NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
FRESH = (NOW - timedelta(seconds=20)).isoformat()


class NormalizeMarketTests(unittest.TestCase):
    def test_exact_yes_no_is_binary(self):
        result = normalize_market("h2h", [
            {"name": "Yes", "price": -110},
            {"name": "No", "price": -110},
        ], FRESH, now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["outcome_type"], "binary_yes_no")

    def test_team_moneyline_keeps_team_names(self):
        result = normalize_market("h2h", [
            {"name": "Chicago Bulls", "price": -120},
            {"name": "Boston Celtics", "price": 105},
        ], FRESH, now=NOW)
        self.assertEqual(result["outcome_type"], "team_moneyline")
        self.assertEqual([x["name"] for x in result["outcomes"]],
                         ["Chicago Bulls", "Boston Celtics"])

    def test_over_under_is_not_yes_no(self):
        result = normalize_market("totals", [
            {"name": "Over", "price": -110, "point": 220.5},
            {"name": "Under", "price": -110, "point": 220.5},
        ], FRESH, now=NOW)
        self.assertEqual(result["outcome_type"], "over_under")
        self.assertEqual(result["outcomes"][0]["name"], "Over")

    def test_spread_keeps_team_names_and_points(self):
        result = normalize_market("spreads", [
            {"name": "Chicago Bulls", "price": -110, "point": -3.5},
            {"name": "Boston Celtics", "price": -110, "point": 3.5},
        ], FRESH, now=NOW)
        self.assertEqual(result["outcome_type"], "team_spread")
        self.assertEqual(result["outcomes"][0]["point"], -3.5)

    def test_three_way_market_is_not_forced_to_binary(self):
        result = normalize_market("h2h", [
            {"name": "Home", "price": 120},
            {"name": "Draw", "price": 220},
            {"name": "Away", "price": 200},
        ], FRESH, now=NOW)
        self.assertEqual(result["outcome_type"], "multi_outcome")

    def test_rejects_stale_quote(self):
        result = normalize_market("h2h", [
            {"name": "A", "price": -110}, {"name": "B", "price": -110},
        ], (NOW - timedelta(minutes=10)).isoformat(), now=NOW)
        self.assertEqual(result, {"ok": False, "reason": "stale_quote"})

    def test_rejects_missing_timestamp(self):
        result = normalize_market("h2h", [
            {"name": "A", "price": -110}, {"name": "B", "price": -110},
        ], None, now=NOW)
        self.assertEqual(result["reason"], "missing_or_invalid_quote_timestamp")

    def test_rejects_invalid_prices_and_duplicate_outcomes(self):
        bad_price = normalize_market("h2h", [
            {"name": "A", "price": 0}, {"name": "B", "price": -110},
        ], FRESH, now=NOW)
        duplicate = normalize_market("h2h", [
            {"name": "A", "price": -110}, {"name": "a", "price": 105},
        ], FRESH, now=NOW)
        self.assertEqual(bad_price["reason"], "invalid_or_missing_price")
        self.assertEqual(duplicate["reason"], "missing_or_duplicate_outcome")

    def test_rejects_malformed_and_future_quotes(self):
        malformed = normalize_market("h2h", ["A", "B"], FRESH, now=NOW)
        future = normalize_market("h2h", [
            {"name": "A", "price": -110}, {"name": "B", "price": -110},
        ], (NOW + timedelta(minutes=5)).isoformat(), now=NOW)
        self.assertEqual(malformed["reason"], "malformed_outcome")
        self.assertEqual(future["reason"], "quote_timestamp_in_future")


if __name__ == "__main__":
    unittest.main()
