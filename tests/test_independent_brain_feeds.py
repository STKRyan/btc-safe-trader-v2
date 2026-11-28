import unittest
from unittest.mock import patch

import independent_brain_feeds as feeds


class CoinbaseFeedTests(unittest.TestCase):
    def test_snapshot_requires_fresh_book_and_trades(self):
        product = "BTC-USD"
        with feeds._LOCK:
            feeds._STATE[product] = {
                "trades": __import__("collections").deque(
                    [(feeds.time.time(), "BUY", 60000.0, 0.1)], maxlen=500),
                "bids": [(59999.0, 2.0)], "asks": [(60001.0, 2.0)],
                "book_ts": feeds.time.time(), "trade_ts": feeds.time.time(),
                "last_price": 60000.0, "last_error": None,
            }
        result = feeds.coinbase_snapshot("BTC", seconds=10)
        self.assertTrue(result["available"])
        self.assertEqual(result["source"], "COINBASE")
        self.assertGreater(result["depth_usd"], 1000)
        self.assertEqual(result["trade_count"], 1)

    def test_unknown_asset_abstains(self):
        result = feeds.coinbase_snapshot("HYPE")
        self.assertFalse(result["available"])
        self.assertIsNone(result["net_flow_pct"])

    def test_poll_parses_book_and_trade_data(self):
        calls = []
        now = "2026-11-28T18:00:00Z"
        def fake(path, params):
            calls.append(path)
            if path.endswith("/book"):
                return {"bids": [["99", "3"]], "asks": [["101", "2"]]}
            return [{"side": "BUY", "price": "100", "size": "1", "time": now}]
        with patch.object(feeds.time, "time", return_value=1795888800.0):
            self.assertTrue(feeds._poll_product("BTC", "BTC-USD", fake))
        self.assertEqual(len(calls), 2)
        self.assertIn("/book", calls[0])


if __name__ == "__main__":
    unittest.main()
