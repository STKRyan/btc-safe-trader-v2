import unittest
from unittest.mock import patch

import obsidian_signal_brains as brains


def candles(direction, base):
    rows = []
    for index in range(100):
        close = base + index * 0.5 if direction == "UP" else base - index * 0.5
        open_price = close - 0.1 if direction == "UP" else close + 0.1
        rows.append([
            index * 300000, str(open_price), str(close + 0.2),
            str(close - 0.2), str(close), "100", (index + 1) * 300000 - 1,
        ])
    return rows


class TimeframeBrainTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
