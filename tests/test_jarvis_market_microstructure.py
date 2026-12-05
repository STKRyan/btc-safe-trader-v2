import unittest

from jarvis_market_microstructure import (
    analyze_large_trades, analyze_book_concentration, combine_microstructure,
)


class MarketMicrostructureTests(unittest.TestCase):
    def test_large_buyer_prints_are_not_a_whale_identity_claim(self):
        rows = []
        for i in range(30):
            rows.append({"p": "100", "q": "1", "m": False if i >= 26 else True})
        result = analyze_large_trades(rows)
        self.assertTrue(result["available"])
        self.assertFalse(result["identity_verified"])
        self.assertIn(result["direction"], (None, "UP", "DOWN"))

    def test_insufficient_tape_does_not_invent_large_prints(self):
        result = analyze_large_trades([{"p": "100", "q": "1"}] * 5)
        self.assertFalse(result["available"])
        self.assertIsNone(result["direction"])

    def test_single_large_book_level_is_only_a_potential_wall(self):
        result = analyze_book_concentration(
            [["100", "100"], ["99", "1"], ["98", "1"]], side="bid"
        )
        self.assertTrue(result["potential_wall"])
        self.assertFalse(result["persistence_verified"])

    def test_large_prints_need_book_confirmation_before_directional_use(self):
        prints = {"direction": "UP", "available": True}
        bid = {"potential_wall": True}
        ask = {"potential_wall": False}
        result = combine_microstructure(prints, bid, ask)
        self.assertTrue(result["large_print_book_confirmed"])
        self.assertEqual(result["directional_signal"], "UP")

    def test_unconfirmed_wall_never_creates_direction(self):
        result = combine_microstructure(
            {"direction": None}, {"potential_wall": True}, {"potential_wall": False}
        )
        self.assertIsNone(result["directional_signal"])


if __name__ == "__main__":
    unittest.main()
