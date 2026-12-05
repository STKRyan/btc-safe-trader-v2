import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
from sports_catalog import normalize_sports_catalog


class SportsCatalogTests(unittest.TestCase):
    def test_normalizes_provider_sports(self):
        result = normalize_sports_catalog([
            {"key": "basketball_nba", "title": "NBA", "group": "Basketball", "active": True},
            {"key": "americanfootball_nfl", "title": "NFL", "group": "American Football"},
        ])
        self.assertEqual([row["key"] for row in result],
                         ["basketball_nba", "americanfootball_nfl"])
        self.assertEqual(result[0]["title"], "NBA")
        self.assertEqual(result[1]["active"], True)

    def test_empty_or_malformed_catalog_is_safe(self):
        self.assertEqual(normalize_sports_catalog(None), [])
        self.assertEqual(normalize_sports_catalog({"sports": []}), [])
        self.assertEqual(normalize_sports_catalog([None, "nba", {}]), [])

    def test_filters_inactive_and_invalid_keys(self):
        result = normalize_sports_catalog([
            {"key": "basketball_nba", "active": False},
            {"key": "../private", "active": True},
            {"key": "americanfootball_nfl", "active": "inactive"},
            {"key": "icehockey_nhl", "active": True},
        ])
        self.assertEqual([row["key"] for row in result], ["icehockey_nhl"])

    def test_deduplicates_provider_keys_case_insensitively(self):
        result = normalize_sports_catalog([
            {"key": "basketball_nba", "title": "NBA"},
            {"key": "BASKETBALL_NBA", "title": "Duplicate"},
        ])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "NBA")

    def test_falls_back_to_readable_title_and_group(self):
        result = normalize_sports_catalog([{"key": "rugby_union"}])
        self.assertEqual(result[0]["title"], "Rugby Union")
        self.assertEqual(result[0]["group"], "Other")


if __name__ == "__main__":
    unittest.main()
