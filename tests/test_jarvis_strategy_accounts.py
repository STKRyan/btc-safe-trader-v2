import unittest

from jarvis_strategy_accounts import (
    STRATEGIES, STARTING_BALANCE_USD, PROFIT_GOAL_USD,
    stake_for_account, strategy_gate, streak_review,
)


class JarvisIndependentAccountTests(unittest.TestCase):
    def test_six_independent_strategy_accounts_are_defined(self):
        self.assertEqual(STRATEGIES, ("initial", "risky", "scalp", "snipe", "flip", "hold"))
        self.assertEqual(STARTING_BALANCE_USD, 100.0)
        self.assertEqual(PROFIT_GOAL_USD, 500.0)

    def test_stakes_stay_inside_one_to_ten_dollar_range(self):
        self.assertEqual(stake_for_account({"balance": 100}), 10.0)
        self.assertEqual(stake_for_account({"balance": 500}), 10.0)
        self.assertEqual(stake_for_account({"balance": 50}), 5.0)
        self.assertEqual(stake_for_account({"balance": 10}), 1.0)
        self.assertIsNone(stake_for_account({"balance": 9.99}))

    def test_risky_strategy_requires_three_brain_high_quality_agreement(self):
        good = {"direction": "UP", "evidence_score": 86,
                "brain_consensus": {"votes": 3}}
        bad = {"direction": "UP", "evidence_score": 90,
               "brain_consensus": {"votes": 2}}
        self.assertTrue(strategy_gate("risky", good)[0])
        self.assertFalse(strategy_gate("risky", bad)[0])

    def test_flip_requires_an_actual_opposite_call(self):
        evidence = {"direction": "DOWN", "evidence_score": 85,
                    "brain_consensus": {"votes": 2}}
        self.assertTrue(strategy_gate("flip", evidence, previous_direction="UP")[0])
        self.assertFalse(strategy_gate("flip", evidence, previous_direction="DOWN")[0])
        self.assertFalse(strategy_gate("flip", evidence)[0])

    def test_hold_requires_higher_timeframe_structure_alignment(self):
        evidence = {"direction": "UP", "timeframe_minutes": 60, "evidence_score": 85,
                    "brain_consensus": {"votes": 2},
                    "brain1": {"shared_evidence": {"binance_flow": {
                        "market_structure": {"trend": "UP"}}}}}
        self.assertTrue(strategy_gate("hold", evidence)[0])
        evidence["brain1"]["shared_evidence"]["binance_flow"]["market_structure"]["trend"] = "DOWN"
        self.assertFalse(strategy_gate("hold", evidence)[0])

    def test_fresh_baseline_learning_gate_is_available(self):
        from jarvis_strategy_accounts import account_learning_gate, learning_review
        self.assertTrue(callable(account_learning_gate))
        self.assertTrue(callable(learning_review))

    def test_scoreboard_preserves_full_history_and_learning(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        source = (root / "jarvis_strategy_accounts.py").read_text()
        migration = (root / "migrations" / "023_jarvis_strategy_performance_reset.sql").read_text()
        self.assertIn("display_reset_v2_at", source)
        self.assertIn("WHERE p.status='CLOSED'", source)
        self.assertNotIn("p.closed_at >= a.baseline_at", source)
        self.assertIn('"win_rate_pct": round(100 * int(wins or 0) / decisive, 1) if decisive else None', source)
        self.assertNotIn("SET display_reset_v2_at=now()", source)
        self.assertNotIn("e.recorded_at >= a.display_reset_v2_at", source)
        self.assertNotIn("SET performance_reset_at = now()", migration)
        self.assertNotIn("DELETE FROM", migration)
        self.assertNotIn("TRUNCATE", migration)

    def test_streak_review_does_not_count_flips_as_wins(self):
        self.assertEqual(streak_review(["WIN", "FLIP", "WIN", "LOSS"]),
                         {"current_win_streak": 2, "best_win_streak": 2})


if __name__ == "__main__":
    unittest.main()
