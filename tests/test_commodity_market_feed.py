import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))

import app as dashboard_app


class CommodityFeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_15_minute_commodity_feed_returns_four_source_labeled_markets(self):
        now = int(datetime.now(timezone.utc).timestamp())
        fixture = {
            "chart": {
                "result": [{
                    "timestamp": [now - 900, now],
                    "indicators": {"quote": [{"close": [100.0, 101.0]}]},
                    "meta": {"marketState": "REGULAR"},
                }]
            }
        }
        dashboard_app._commodity_market_cache = None
        with patch("app._request_json", return_value=fixture):
            result = await dashboard_app.commodities_15m()

        self.assertTrue(result["ok"])
        self.assertEqual(result["timeframe_minutes"], 15)
        self.assertEqual(
            {row["asset"] for row in result["markets"]},
            {"GOLD", "SILVER", "COPPER", "NATURAL_GAS"},
        )
        self.assertTrue(all(row["price"] == 101.0 for row in result["markets"]))
        self.assertTrue(all(row["status"] == "LIVE" for row in result["markets"]))
        self.assertTrue(all(row["source"] == "Yahoo Finance" for row in result["markets"]))
        self.assertIn("do not have a connected executable order book", result["disclaimer"])


if __name__ == "__main__":
    unittest.main()
