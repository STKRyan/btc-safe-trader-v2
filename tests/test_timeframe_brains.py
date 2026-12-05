import unittest
from unittest.mock import patch

import obsidian_signal_brains as brains
import obsidian_practice_worker as practice_worker


def candles(direction, base):
    rows = []
    for index in range(100):
        move = index * 0.3 + 0.003 * index * index
        close = base + move if direction == "UP" else base - move
        open_price = close - 0.1 if direction == "UP" else close + 0.1
        rows.append([
            index * 300000, str(open_price), str(close + 0.2),
            str(close - 0.2), str(close), "100", (index + 1) * 300000 - 1,
        ])
    return rows


class TimeframeBrainTests(unittest.TestCase):
    def test_upside_retest_is_in_progress_until_a_closed_candle_confirms(self):
        rows = []
        # Build a stable range with a resistance near 101.
        for i in range(15):
            rows.append([i, "100", "101", "99", "100", "10"])
        # Completed breakout close above resistance.
        rows.append([15, "100.8", "102", "100.7", "101.5", "20"])
        # Latest completed candle retests the level but closes on it.
        rows.append([16, "101.4", "101.6", "100.95", "101.02", "15"])
        result = practice_worker.detect_level_retest(rows)
        self.assertEqual(result["status"], "IN_PROGRESS")
        self.assertEqual(result["direction"], "UP")

    def test_upside_retest_confirmation_and_failure_are_distinguished(self):
        base = [[i, "100", "101", "99", "100", "10"] for i in range(15)]
        base.append([15, "100.8", "102", "100.7", "101.5", "20"])
        confirmed = practice_worker.detect_level_retest(base + [[16, "101.2", "102", "100.95", "101.5", "15"]])
        failed = practice_worker.detect_level_retest(base + [[16, "101.2", "101.3", "99.8", "99.9", "15"]])
        self.assertEqual(confirmed["status"], "CONFIRMED")
        self.assertEqual(failed["status"], "FAILED")

    def test_malformed_or_insufficient_candles_do_not_create_a_retest(self):
        self.assertIsNone(practice_worker.detect_level_retest([]))
        self.assertIsNone(practice_worker.detect_level_retest([[0, "bad", "1", "0.5", "0.8"] for _ in range(20)]))

    def test_five_minute_call_abstains_when_fifteen_minute_context_opposes(self):
        five = candles("DOWN", 200)
        fifteen = candles("UP", 100)

        def fake_get(_url, params):
            return five if params["interval"] == "5m" else fifteen

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 5)

        self.assertEqual(result["timeframe_minutes"], 5)
        self.assertEqual(result["decision"], "VETO")

    def test_fifteen_minute_primary_call_is_not_flipped_by_short_term_context(self):
        five = candles("DOWN", 200)
        fifteen = candles("UP", 100)

        def fake_get(_url, params):
            return five if params["interval"] == "5m" else fifteen

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 15)

        self.assertEqual(result["timeframe_minutes"], 15)
        self.assertEqual(result["decision"], "UP")

    def test_distinct_existing_bots_are_combined_once_per_source(self):
        rows = [
            ({"asset": "BTC", "timeframe": "15m", "source": "btc-bot", "side": "UP", "strength": 82}, 2),
            ({"asset": "BTC", "timeframe": 15, "source": "btc-bot", "side": "DOWN", "strength": 90}, 4),
            ({"asset": "BTC", "timeframe": 15, "source": "crypto-radar", "side": "UP", "strength": 76}, 5),
            ({"asset": "BTC", "timeframe": 15, "source": "gold-radar", "side": "DOWN", "strength": 91}, 6),
        ]
        result = brains.adjudicate_bot_signals(rows, 15)
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "UP")
        self.assertEqual(result["source_count"], 3)
        self.assertEqual(result["support_count"], 2)

    def test_conflicting_bot_sources_create_a_veto(self):
        rows = [
            ({"timeframe": 5, "source": "btc-bot", "side": "UP", "strength": 80}, 1),
            ({"timeframe": 5, "source": "crypto-radar", "side": "DOWN", "strength": 85}, 2),
        ]
        result = brains.adjudicate_bot_signals(rows, 5)
        self.assertTrue(result["conflict"])
        self.assertIsNone(result["side"])

    def test_stale_bot_signal_is_ignored(self):
        rows = [
            ({"timeframe": 5, "source": "btc-bot", "side": "UP", "strength": 90}, 120),
        ]
        result = brains.adjudicate_bot_signals(rows, 5)
        self.assertFalse(result["available"])

    def test_external_bot_initial_call_is_prioritized_over_secondary_side(self):
        rows = [
            ({"timeframe": 15, "venue": "POLYMARKET", "initial_call": "UP",
              "side": "DOWN", "score": 74}, 1),
        ]
        result = brains.adjudicate_bot_signals(rows, 15)
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "UP")


if __name__ == "__main__":
    unittest.main()
