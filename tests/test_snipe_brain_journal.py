import sqlite3
import unittest

from poly_multi_asset_bot import brain_accuracy_stats, record_brain_predictions


class BrainAccuracyJournalTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""
            CREATE TABLE brain_vote_journal (
                market_id TEXT NOT NULL DEFAULT '',
                asset TEXT NOT NULL DEFAULT '',
                timeframe INTEGER NOT NULL DEFAULT 5,
                side TEXT NOT NULL DEFAULT 'UP',
                brain TEXT NOT NULL,
                vote TEXT NOT NULL DEFAULT 'UP',
                result TEXT,
                status TEXT NOT NULL DEFAULT 'OPEN',
                winning_side TEXT,
                created_at TEXT NOT NULL DEFAULT '',
                resolved_at TEXT,
                UNIQUE(market_id,asset,timeframe,side,brain)
            )
        """)

    def tearDown(self):
        self.db.close()

    def test_scores_only_settled_predictions_by_brain(self):
        rows = [
            ("market-1", "ORDERFLOW", "WIN", "RESOLVED"),
            ("market-2", "ORDERFLOW", "LOSS", "RESOLVED"),
            ("market-3", "CHART", "WIN", "RESOLVED"),
            ("market-4", "CONTRACT", "LOSS", "RESOLVED"),
            ("market-5", "OKX", "WIN", "RESOLVED"),
            ("market-6", "MAJORITY", "WIN", "RESOLVED"),
            ("market-7", "MAJORITY", None, "OPEN"),
        ]
        self.db.executemany(
            "INSERT INTO brain_vote_journal(market_id,brain,result,status) VALUES(?,?,?,?)",
            rows,
        )
        stats = brain_accuracy_stats(self.db)
        self.assertEqual(stats["ORDERFLOW"]["sample"], 2)
        self.assertEqual(stats["ORDERFLOW"]["accuracy"], 50.0)
        self.assertEqual(stats["CHART"]["accuracy"], 100.0)
        self.assertEqual(stats["CONTRACT"]["accuracy"], 0.0)
        self.assertEqual(stats["OKX"]["accuracy"], 100.0)
        self.assertEqual(stats["MAJORITY"]["sample"], 1)
        self.assertIsNone(stats["ORDERFLOW"].get("missing"))

    def test_records_each_brain_and_only_the_three_vote_majority(self):
        adjudication = {
            "brains": [
                {"name": "ORDERFLOW", "side": "UP"},
                {"name": "CHART", "side": "UP"},
                {"name": "CONTRACT", "side": "UP"},
                {"name": "OKX", "side": "DOWN"},
            ],
            "up": {"votes": 3},
            "down": {"votes": 1},
        }
        record_brain_predictions(self.db, "BTC", 5, {"id": "market-1"}, adjudication)
        rows = self.db.execute(
            "SELECT brain,vote FROM brain_vote_journal ORDER BY brain"
        ).fetchall()
        self.assertEqual([(row["brain"], row["vote"]) for row in rows], [
            ("CHART", "UP"),
            ("CONTRACT", "UP"),
            ("MAJORITY", "UP"),
            ("OKX", "DOWN"),
            ("ORDERFLOW", "UP"),
        ])

    def test_unsettled_predictions_do_not_inflate_accuracy(self):
        self.db.execute(
            "INSERT INTO brain_vote_journal(brain,result,status) VALUES('CHART',NULL,'OPEN')"
        )
        stats = brain_accuracy_stats(self.db)
        self.assertEqual(stats["CHART"]["sample"], 0)
        self.assertIsNone(stats["CHART"]["accuracy"])


if __name__ == "__main__":
    unittest.main()
