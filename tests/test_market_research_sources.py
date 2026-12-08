import unittest

from market_research_sources import coinpaprika_context_from_tickers


class CoinPaprikaFallbackTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {
                "id": "btc-bitcoin",
                "symbol": "BTC",
                "rank": 1,
                "circulating_supply": 19_000_000,
                "last_updated": "2026-12-07T18:00:00Z",
                "quotes": {"USD": {
                    "price": 90_000,
                    "market_cap": 1_700_000_000_000,
                    "volume_24h": 30_000_000_000,
                    "percent_change_1h": 0.2,
                    "percent_change_24h": 1.5,
                    "percent_change_7d": -2.0,
                }},
            },
            {
                "id": "hype-hyperliquid",
                "symbol": "HYPE",
                "rank": 10,
                "last_updated": "2026-12-07T18:00:00Z",
                "quotes": {"USD": {"price": 50, "market_cap": 10_000_000_000}},
            },
        ]

    def test_normalizes_market_context_for_asset(self):
        result = coinpaprika_context_from_tickers(self.rows, "BTC")
        self.assertEqual(result["source"], "CoinPaprika")
        self.assertEqual(result["price_usd"], 90_000)
        self.assertEqual(result["market_cap_rank"], 1)
        self.assertEqual(result["change_7d_pct"], -2.0)

    def test_hype_uses_exact_coin_id(self):
        result = coinpaprika_context_from_tickers(self.rows, "HYPE")
        self.assertEqual(result["price_usd"], 50)
        self.assertEqual(result["source"], "CoinPaprika")

    def test_missing_asset_is_not_guessed_from_ambiguous_symbol(self):
        with self.assertRaises(ValueError):
            coinpaprika_context_from_tickers(self.rows, "ETH")

    def test_invalid_asset_or_response_is_rejected(self):
        with self.assertRaises(ValueError):
            coinpaprika_context_from_tickers(self.rows, "UNKNOWN")
        with self.assertRaises(ValueError):
            coinpaprika_context_from_tickers({}, "BTC")


if __name__ == "__main__":
    unittest.main()
