import unittest

from live_market_tape import adaptive_large_trade_threshold


class AdaptiveLargeTradeThresholdTests(unittest.TestCase):
    def test_threshold_uses_four_times_recent_market_median(self):
        trades = [
            (98.0, "BUY", 100.0, 10.0),
            (99.0, "SELL", 100.0, 15.0),
            (99.5, "BUY", 100.0, 20.0),
        ]
        self.assertEqual(adaptive_large_trade_threshold(trades, now=100.0), 6000.0)

    def test_threshold_has_a_minimum_when_history_is_empty(self):
        self.assertEqual(adaptive_large_trade_threshold([], now=100.0), 5000.0)

    def test_stale_trades_do_not_raise_the_threshold(self):
        trades = [(20.0, "BUY", 1000.0, 100.0)]
        self.assertEqual(adaptive_large_trade_threshold(trades, now=100.0), 5000.0)


if __name__ == "__main__":
    unittest.main()
