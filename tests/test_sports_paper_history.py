import unittest

from web.sports_paper import sanitize_history


class SportsPaperHistoryTests(unittest.TestCase):
    def test_sanitizes_valid_slips_and_keeps_only_known_fields(self):
        result = sanitize_history([{
            "id": "slip-1",
            "sport": "NBA",
            "kind": "custom",
            "result": "WIN",
            "createdAt": "2026-12-05T12:00:00Z",
            "stake": 10,
            "legs": [{
                "eventId": "game-1",
                "selection": "Home team",
                "marketKey": "h2h",
                "best_odds": -110,
                "unexpected_secret": "must-not-be-stored",
            }],
            "api_key": "must-not-be-stored",
        }])
        self.assertEqual(result[0]["sport"], "nba")
        self.assertEqual(result[0]["result"], "WIN")
        self.assertEqual(result[0]["legs"][0]["best_odds"], -110.0)
        self.assertNotIn("api_key", result[0])
        self.assertNotIn("unexpected_secret", result[0]["legs"][0])

    def test_rejects_unsupported_sports(self):
        with self.assertRaises(ValueError):
            sanitize_history([{"id": "x", "sport": "mlb", "legs": [{"selection": "A"}]}])

    def test_rejects_more_than_ten_legs(self):
        with self.assertRaises(ValueError):
            sanitize_history([{
                "id": "x", "sport": "nba", "legs": [{}] * 11
            }])

    def test_rejects_more_than_one_hundred_slips(self):
        with self.assertRaises(ValueError):
            sanitize_history([{
                "id": str(i), "sport": "nba", "legs": [{}]
            } for i in range(101)])

    def test_deduplicates_slip_ids_and_normalizes_unknown_result(self):
        result = sanitize_history([
            {"id": "same", "sport": "nfl", "result": "UNKNOWN", "legs": [{}]},
            {"id": "same", "sport": "nfl", "result": "WIN", "legs": [{}]},
        ])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["result"], "PENDING")


if __name__ == "__main__":
    unittest.main()
