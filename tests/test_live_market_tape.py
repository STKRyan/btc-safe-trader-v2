import unittest
from collections import deque
from unittest.mock import patch

import live_market_tape as tape


class PolymarketBookPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.token = "test-persistent-book-token"

    def tearDown(self):
        with tape._LOCK:
            tape._STATE.pop(self.token, None)

    def seed_book(self, history):
        with tape._LOCK:
            tape._STATE[self.token] = {
                "trades": deque(maxlen=600),
                "bids": [(100.0, 300.0), (99.9, 20.0), (99.8, 20.0)],
                "asks": [(101.0, 100.0), (101.1, 20.0), (101.2, 20.0)],
                "bid": 100.0,
                "ask": 101.0,
                "imbalance": 0.4,
                "book_ts": 1000.0,
                "quote_ts": 1000.0,
                "book_history": deque(history, maxlen=1200),
            }

    def test_persistent_bid_pressure_is_recognized(self):
        history = [
            (996.0, 0.4, 0.10, 100.0, 30000.0, 101.0, 10100.0),
            (997.0, 0.4, 0.10, 100.0, 30000.0, 101.0, 10100.0),
            (998.0, 0.4, 0.10, 100.0, 30000.0, 101.0, 10100.0),
            (999.0, 0.4, 0.10, 100.0, 30000.0, 101.0, 10100.0),
            (1000.0, 0.4, 0.10, 100.0, 30000.0, 101.0, 10100.0),
        ]
        self.seed_book(history)
        with patch.object(tape.time, "time", return_value=1000.0):
            result = tape.streamed_book_stats(self.token)
        self.assertEqual(result["persistent_book_side"], "UP")
        self.assertEqual(result["persistent_wall_side"], "UP")
        self.assertGreaterEqual(result["book_persistence_pct"], 60)
        self.assertGreaterEqual(result["wall_persistence_pct"], 60)
        self.assertGreater(result["persistent_imbalance"], 0)

    def test_one_snapshot_wall_is_not_treated_as_persistent(self):
        history = [
            (996.0, 0.0, 0.10, 100.0, 30000.0, 101.0, 10100.0),
            (997.0, 0.0, 0.00, 99.9, 1000.0, 101.0, 10100.0),
            (998.0, 0.0, 0.00, 99.9, 1000.0, 101.0, 10100.0),
            (999.0, 0.0, 0.00, 99.9, 1000.0, 101.0, 10100.0),
            (1000.0, 0.4, 0.10, 100.0, 30000.0, 101.0, 10100.0),
        ]
        self.seed_book(history)
        with patch.object(tape.time, "time", return_value=1000.0):
            result = tape.streamed_book_stats(self.token)
        self.assertIsNone(result["persistent_book_side"])
        self.assertEqual(result["persistent_wall_side"], "NONE")
        self.assertEqual(result["persistent_imbalance"], 0.0)


if __name__ == "__main__":
    unittest.main()
