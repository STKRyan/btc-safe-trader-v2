import unittest
from unittest.mock import patch

from obsidian_signal_brains import (
    BINANCE, OKX, _chart_majority, _fetch_chart_rows,
)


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

    def test_chart_candles_fall_back_to_okx_when_binance_is_unavailable(self):
        rows = [
            [str(1_700_000_000_000 + i * 300_000), "100", "102", "99", "101", "50", "50", "50", "1"]
            for i in range(100)
        ]

        def fake_get(url, params=None):
            if url.startswith(BINANCE):
                raise OSError("Binance public endpoint unavailable")
            if url.startswith(OKX):
                return {"code": "0", "data": list(reversed(rows))}
            raise AssertionError("Unexpected provider")

        with patch("obsidian_signal_brains._get", side_effect=fake_get):
            result, provider = _fetch_chart_rows("BTC", "5m", 100)

        self.assertEqual(provider, "OKX")
        self.assertEqual(len(result), 100)
        self.assertEqual(result[0][4], "101")

    def test_chart_candles_prefer_binance_when_it_is_healthy(self):
        rows = [[i, "100", "102", "99", "101", "50"] for i in range(100)]

        def fake_get(url, params=None):
            if url.startswith(BINANCE):
                return rows
            raise AssertionError("OKX should not be requested when Binance is healthy")

        with patch("obsidian_signal_brains._get", side_effect=fake_get):
            result, provider = _fetch_chart_rows("ETH", "15m", 100)

        self.assertEqual(provider, "BINANCE")
        self.assertEqual(len(result), 100)


if __name__ == "__main__":
    unittest.main()
