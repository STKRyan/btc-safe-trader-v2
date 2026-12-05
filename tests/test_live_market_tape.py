import unittest
from collections import deque
from unittest.mock import patch

import live_market_tape
from live_market_tape import adaptive_large_trade_threshold, exchange_snapshot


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

    def test_exchange_snapshot_reports_full_buy_sell_counts_and_notionals(self):
        state = {
            "trades": deque([
                (999.0, "BUY", 100.0, 10.0),
                (999.2, "SELL", 100.0, 5.0),
                (999.4, "BUY", 100.0, 2.0),
            ], maxlen=3000),
            "bids": [(99.0, 10.0)], "asks": [(101.0, 10.0)],
            "bid": 99.0, "ask": 101.0, "book_ts": 999.5, "quote_ts": 999.5,
            "candles": deque(), "book_history": deque(),
            "last_price": 100.0, "last_price_ts": 999.4,
        }
        with patch.dict(live_market_tape._BX_STATE, {"btcusdt": state}, clear=True), patch(
            "live_market_tape.time.time", return_value=1000.0
        ):
            result = exchange_snapshot("BTC", seconds=60)
        self.assertEqual(result["trade_count"], 3)
        self.assertEqual(result["buy_trade_count"], 2)
        self.assertEqual(result["sell_trade_count"], 1)
        self.assertEqual(result["buy_notional"], 1200.0)
        self.assertEqual(result["sell_notional"], 500.0)

    def test_stale_trades_do_not_raise_the_threshold(self):
        trades = [(20.0, "BUY", 1000.0, 100.0)]
        self.assertEqual(adaptive_large_trade_threshold(trades, now=100.0), 5000.0)


if __name__ == "__main__":
    unittest.main()
