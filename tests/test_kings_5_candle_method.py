import unittest
from kings_5_candle_method import (
    evaluate_five_candle_method, simulate_paper_exit, paper_trade_record
)

NOW = 1_800_000_000.0

def bullish_candles():
    return [
        {"open": 100+i, "high": 102+i, "low": 99+i, "close": 101.8+i,
         "volume": 100 if i < 4 else 180, "closed_at": NOW-3600+i*900}
        for i in range(5)
    ]

class KingsFiveCandleTests(unittest.TestCase):
    def test_rejects_other_assets_and_timeframes(self):
        self.assertEqual(evaluate_five_candle_method("ETH", 15, bullish_candles(), now=NOW)["status"], "OUT_OF_SCOPE")
        self.assertEqual(evaluate_five_candle_method("BTC", 5, bullish_candles(), now=NOW)["status"], "OUT_OF_SCOPE")

    def test_requires_exactly_five_completed_candles(self):
        result = evaluate_five_candle_method("BTC", 15, bullish_candles()[:4], now=NOW)
        self.assertEqual(result["status"], "NO_CALL")

    def test_paper_stake_is_limited_to_ten_to_fifty(self):
        with self.assertRaises(ValueError):
            simulate_paper_exit("BUY", 100, 110, 9)
        with self.assertRaises(ValueError):
            simulate_paper_exit("BUY", 100, 110, 51)

    def test_paper_pnl_is_hypothetical(self):
        result = simulate_paper_exit("BUY", 100, 110, 20)
        self.assertAlmostEqual(result["pnl_usd"], 2.0)
        self.assertEqual(result["result"], "WIN")

if __name__ == "__main__":
    unittest.main()
