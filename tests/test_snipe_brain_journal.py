import sqlite3
import unittest

from poly_multi_asset_bot import brain_accuracy_stats


class BrainAccuracyJournalTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""
            CREATE TABLE brain_vote_journal (
                brain TEXT NOT NULL,
                result TEXT,
                status TEXT NOT NULL
            )
        """)

    def tearDown(self):
        self.db.close()

    def test_scores_only_settled_predictions_by_brain(self):
        rows = [
            ("ORDERFLOW", "WIN", "RESOLVED"),
            ("ORDERFLOW", "LOSS", "RESOLVED"),
            ("CHART", "WIN", "RESOLVED"),
            ("CONTRACT", "LOSS", "RESOLVED"),
            ("MAJORITY", "WIN", "RESOLVED"),
            ("MAJORITY", None, "OPEN"),
        ]
        self.db.executemany(
            "INSERT INTO brain_vote_journal(brain,result,status) VALUES(?,?,?)",
            rows,
        )
        stats = brain_accuracy_stats(self.db)
        self.assertEqual(stats["ORDERFLOW"]["sample"], 2)
        self.assertEqual(stats["ORDERFLOW"]["accuracy"], 50.0)
        self.assertEqual(stats["CHART"]["accuracy"], 100.0)
        self.assertEqual(stats["CONTRACT"]["accuracy"], 0.0)
        self.assertEqual(stats["MAJORITY"]["sample"], 1)
        self.assertIsNone(stats["ORDERFLOW"].get("missing"))

    def test_unsettled_predictions_do_not_inflate_accuracy(self):
        self.db.execute(
            "INSERT INTO brain_vote_journal(brain,result,status) VALUES('CHART',NULL,'OPEN')"
        )
        stats = brain_accuracy_stats(self.db)
        self.assertEqual(stats["CHART"]["sample"], 0)
        self.assertIsNone(stats["CHART"]["accuracy"])


if __name__ == "__main__":
    unittest.main()
