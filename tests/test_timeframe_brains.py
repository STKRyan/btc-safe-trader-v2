import unittest
from unittest.mock import patch

import obsidian_signal_brains as brains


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
    def test_five_minute_brain_is_independent_of_fifteen_minute_direction(self):
        micro = candles("DOWN", 200)
        five = candles("DOWN", 200)
        fifteen = candles("UP", 100)

        def fake_get(_url, params):
            return {"1m": micro, "5m": five, "15m": fifteen}[params["interval"]]

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 5)

        self.assertEqual(result["timeframe_minutes"], 5)
        self.assertEqual(result["source"], "FAST_5M")
        self.assertFalse(result["higher_timeframe_context_is_veto"])
        self.assertEqual(result["decision"], "DOWN")

    def test_five_minute_brain_reads_only_its_own_fast_horizons(self):
        requested = []
        micro = candles("UP", 200)
        five = candles("UP", 200)

        def fake_get(_url, params):
            requested.append(params["interval"])
            return {"1m": micro, "5m": five}[params["interval"]]

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 5)

        self.assertEqual(result["decision"], "UP")
        self.assertEqual(set(requested), {"1m", "5m"})
        self.assertNotIn("15m", requested)

    def test_fifteen_minute_primary_call_is_not_flipped_by_short_term_context(self):
        five = candles("DOWN", 200)
        fifteen = candles("UP", 100)

        def fake_get(_url, params):
            return five if params["interval"] == "5m" else fifteen

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 15)

        self.assertEqual(result["timeframe_minutes"], 15)
        self.assertEqual(result["decision"], "UP")

    def test_fast_brain_abstains_when_feed_fails(self):
        with patch.object(brains, "_get", side_effect=TimeoutError("feed timeout")):
            result = brains.chart_brain("BTC", 5)
        self.assertEqual(result["decision"], "VETO")
        self.assertEqual(result["source"], "FAST_5M")

    def test_fast_brain_abstains_when_candle_history_is_incomplete(self):
        with patch.object(brains, "_get", return_value=[]):
            result = brains.chart_brain("BTC", 5)
        self.assertEqual(result["decision"], "VETO")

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
