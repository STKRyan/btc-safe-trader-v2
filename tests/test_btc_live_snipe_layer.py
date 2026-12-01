import unittest

from btc_live_snipe_layer import btc_live_second_opinion, btc_live_streak_guard


class BtcLiveSnipeLayerTests(unittest.TestCase):
    def test_second_opinion_confirms_aligned_up_momentum_and_book(self):
        result = btc_live_second_opinion(
            {"move1": 0.04, "move3": 0.06, "move10": 0.08, "rsi": 58,
             "range_position": 55, "score": 5},
            {"top3_imbalance": 0.20}, "UP"
        )
        self.assertEqual(result["side"], "UP")
        self.assertTrue(result["agrees"])
        self.assertLess(result["flip_risk"], 65)

    def test_second_opinion_blocks_repeated_market_flips(self):
        result = btc_live_second_opinion(
            {"move1": 0.04, "move3": 0.06, "move10": 0.08, "rsi": 58,
             "range_position": 55, "score": 5},
            {"top3_imbalance": 0.20}, "UP", market_flips=2
        )
        self.assertFalse(result["agrees"])

    def test_loss_patterns_raise_risk_and_can_pause(self):
        result = btc_live_second_opinion(
            {"move1": -0.03, "move3": 0.06, "move10": 0.08, "rsi": 75,
             "range_position": 92, "score": 2},
            {"top3_imbalance": -0.20}, "UP",
            loss_memory={"losses": 5, "patterns": {
                "momentum_conflict_rate": 0.8, "low_score_rate": 0.8,
                "range_exhaustion_rate": 0.8, "rsi_extreme_rate": 0.8
            }}
        )
        self.assertTrue(result["loss_pattern_pause"])
        self.assertFalse(result["agrees"])
        self.assertGreater(result["flip_risk"], 50)

    def test_streak_guard_requires_recovery(self):
        result = btc_live_streak_guard(loss_streak=2, recovery_wins=1, score=5,
                                       flip_risk=20, ask=0.4)
        self.assertTrue(result["blocked"])

    def test_streak_guard_preserves_three_win_streak(self):
        result = btc_live_streak_guard(win_streak=3, score=3,
                                       flip_risk=30, ask=0.4)
        self.assertTrue(result["blocked"])

    def test_streak_guard_allows_clean_setup(self):
        result = btc_live_streak_guard(score=5, flip_risk=25, ask=0.4)
        self.assertFalse(result["blocked"])


if __name__ == "__main__":
    unittest.main()
