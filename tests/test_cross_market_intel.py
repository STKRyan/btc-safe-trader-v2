import unittest
from unittest.mock import patch
from urllib.parse import urlparse, parse_qs

import cross_market_intel as intel


class CoinGlassEndpointContractTests(unittest.TestCase):
    def setUp(self):
        self.old_key = intel._COINGLASS_KEY
        self.old_probe = intel._COINGLASS_AUTH_PROBE
        intel._COINGLASS_KEY = "unit-test-secret"
        intel._COINGLASS_AUTH_PROBE = None
        intel._COINGLASS_CACHE.clear()

    def tearDown(self):
        intel._COINGLASS_KEY = self.old_key
        intel._COINGLASS_AUTH_PROBE = self.old_probe
        intel._COINGLASS_CACHE.clear()

    def test_exchange_list_endpoints_use_their_documented_query_contracts(self):
        seen = []

        def fake_get_json(url, headers=None):
            seen.append((url, headers))
            path = urlparse(url).path
            if path.endswith("/funding-rate/exchange-list"):
                data = [
                    {"symbol": "BTC", "exchange": "All", "funding_rate": 0.001},
                    {"symbol": "ETH", "exchange": "All", "funding_rate": 0.002},
                ]
            else:
                data = [{"symbol": "BTC", "exchange": "All", "open_interest_usd": 100}]
            return {"code": "0", "msg": "success", "data": data}

        with patch.object(intel, "_get_json", side_effect=fake_get_json):
            result = intel._coinglass("BTC")

        self.assertEqual(result["status"], "LIVE")
        self.assertEqual([row["symbol"] for row in result["funding"]], ["BTC"])
        urls = {urlparse(url).path: parse_qs(urlparse(url).query) for url, _ in seen}
        self.assertEqual(urls["/api/futures/funding-rate/exchange-list"], {})
        self.assertEqual(urls["/api/futures/open-interest/exchange-list"], {"symbol": ["BTC"]})
        self.assertEqual(
            urls["/api/futures/liquidation/exchange-list"],
            {"symbol": ["BTC"], "range": ["1h"]},
        )
        for _, headers in seen:
            self.assertEqual(headers["CG-API-KEY"], "unit-test-secret")

    def test_business_error_message_is_preserved_without_exposing_key(self):
        def fake_get_json(url, headers=None):
            return {"code": "401", "msg": "Endpoint permission denied"}

        with patch.object(intel, "_get_json", side_effect=fake_get_json):
            result = intel._coinglass("ETH")

        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIn("Endpoint permission denied", result["errors"][0])
        self.assertNotIn("unit-test-secret", repr(result))

    def test_auth_rejection_is_cached_across_other_assets(self):
        seen = []

        def fake_get_json(url, headers=None):
            seen.append(url)
            return {"code": "401", "msg": "Upgrade plan"}

        with patch.object(intel, "_get_json", side_effect=fake_get_json):
            first = intel._coinglass("BTC")
            first_call_count = len(seen)
            seen.clear()
            second = intel._coinglass("ETH")

        self.assertEqual(first["status"], "UNAVAILABLE")
        self.assertGreater(first_call_count, 0)
        self.assertEqual(second["status"], "UNAVAILABLE")
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
