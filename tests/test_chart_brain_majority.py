import unittest

from obsidian_signal_brains import _chart_majority


class ChartBrainMajorityTests(unittest.TestCase):
    def test_three_of_five_votes_need_higher_timeframe_confirmation(self):
        checks = {
            "macd": "UP", "rsi": "UP", "ema_trend": "UP",
            "vwap": "DOWN", "higher_timeframe_trend": "UP",
        }
        self.assertEqual(_chart_majority(checks, "UP"), "UP")
        self.assertIsNone(_chart_majority(checks, "DOWN"))

    def test_two_votes_do_not_create_a_chart_call(self):
        checks = {
            "macd": "UP", "rsi": "UP", "ema_trend": "DOWN",
            "vwap": None, "higher_timeframe_trend": "DOWN",
        }
        self.assertIsNone(_chart_majority(checks, "UP"))

    def test_three_down_votes_are_supported_when_context_agrees(self):
        checks = {
            "macd": "DOWN", "rsi": "DOWN", "ema_trend": "DOWN",
            "vwap": "UP", "higher_timeframe_trend": "DOWN",
        }
        self.assertEqual(_chart_majority(checks, "DOWN"), "DOWN")


if __name__ == "__main__":
    unittest.main()
