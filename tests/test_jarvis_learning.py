import unittest

from jarvis_learning import (
    classify_outcome, market_structure, strategy_stats,
    counterfactual_market_move, initial_reversal_pending,
)


class JarvisLearningTests(unittest.TestCase):
    def test_flip_is_not_rewritten_as_win_or_loss(self):
        self.assertEqual(classify_outcome(-0.8, "CONFIRMED_REVERSAL_EXIT"), "FLIP")
        self.assertEqual(classify_outcome(0.7, "TAKE_PROFIT"), "WIN")
        self.assertEqual(classify_outcome(-0.4, "STOP_LOSS"), "LOSS")

    def test_strategy_streaks_use_only_decisive_outcomes(self):
        stats = strategy_stats([("WIN",), ("FLIP",), ("WIN",), ("LOSS",), ("WIN",)])
        self.assertEqual(stats["wins"], 3)
        self.assertEqual(stats["losses"], 1)
        self.assertEqual(stats["flips"], 1)
        self.assertEqual(stats["current_win_streak"], 2)
        self.assertEqual(stats["best_win_streak"], 2)
        self.assertEqual(stats["win_rate_pct"], 75.0)

    def test_flip_position_has_its_own_normal_win_loss_record(self):
        stats = strategy_stats([("WIN",), ("LOSS",)])
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 1)
        self.assertEqual(stats["win_rate_pct"], 50.0)

    def test_paper_positions_allow_a_distinct_flip_strategy(self):
        from pathlib import Path
        migration = (Path(__file__).resolve().parents[1] / "migrations" / "020_jarvis_flip_positions.sql").read_text()
        self.assertIn("'flip'", migration)
        worker = (Path(__file__).resolve().parents[1] / "obsidian_practice_worker.py").read_text()
        self.assertIn('strategy="FLIP"', worker)
        self.assertIn('JARVIS_FLIP_ENTRY', worker)

    def test_primary_initial_strategy_is_allowed_on_paper_positions(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        learning = (root / "jarvis_learning.py").read_text()
        migration = (root / "migrations" / "020_jarvis_flip_positions.sql").read_text()
        self.assertIn('STRATEGIES = ("INITIAL", "RISKY", "SNIPE", "SCALP", "FLIP", "HOLD")', learning)
        self.assertIn("strategy TEXT NOT NULL", learning)
        self.assertIn("RISKY", learning)
        self.assertIn("CHECK (strategy IN ('initial','scalp','snipe','hold','mixed','flip'))", migration)
        self.assertIn("DROP CONSTRAINT IF EXISTS obsidian_member_paper_positions_strategy_check", migration)

    def test_scoreboard_includes_all_preserved_learning_journal_rows(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        source = (root / "jarvis_learning.py").read_text()
        accounts = (root / "jarvis_strategy_accounts.py").read_text()
        migration = (root / "migrations" / "023_jarvis_strategy_performance_reset.sql").read_text()
        self.assertIn("jarvis_strategy_journal", source)
        self.assertIn("j.settled_at IS NOT NULL", source)
        self.assertNotIn("j.settled_at >= a.display_reset_v2_at", source)
        self.assertIn("complete immutable journal", source)
        self.assertIn("ORDER BY j.settled_at DESC", source)
        self.assertNotIn("ORDER BY j.settled_at DESC LIMIT 500", source)
        self.assertNotIn("ORDER BY e.recorded_at DESC,e.id DESC LIMIT 500", accounts)
        self.assertIn("baseline_at", accounts)
        self.assertNotIn("DELETE FROM jarvis_strategy_journal", migration)
        self.assertNotIn("TRUNCATE", migration)

    def test_missing_closed_positions_are_backfilled_into_journal_idempotently(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / "jarvis_learning.py").read_text()
        self.assertIn("def sync_closed_positions_to_journal", source)
        self.assertIn("FROM obsidian_member_paper_positions p", source)
        self.assertIn("ON CONFLICT(user_id,position_id,strategy) DO NOTHING", source)
        self.assertIn("COALESCE(p.closed_at,p.created_at,now())", source)
        self.assertIn("sync_closed_positions_to_journal(conn, user_id, asset=asset)", source)

    def test_no_verified_sample_is_not_reported_as_zero_percent(self):
        stats = strategy_stats([])
        self.assertIsNone(stats["win_rate_pct"])

    def test_market_structure_detects_higher_highs_and_lows(self):
        closes = [1, 2, 3, 4, 3, 4, 5, 6]
        highs = [2, 3, 4, 5, 4, 5, 6, 7]
        lows = [0, 1, 2, 3, 2, 3, 4, 5]
        result = market_structure(closes, highs, lows)
        self.assertEqual(result["structure"], "HH_HL")
        self.assertEqual(result["trend"], "UP")

    def test_market_structure_requires_enough_data(self):
        self.assertEqual(market_structure([1, 2, 3])["structure"], "INSUFFICIENT_DATA")

    def test_no_trade_review_identifies_counterfactual_missed_move(self):
        result = counterfactual_market_move(100.0, 102.0, "DOWN")
        self.assertEqual(result["best_side"], "UP")
        self.assertAlmostEqual(result["best_move_pct"], 2.0, places=4)
        self.assertLess(result["candidate_return_pct"], 0)
        self.assertTrue(result["missed_opportunity"])

    def test_no_trade_review_does_not_claim_a_missed_opportunity_for_flat_market(self):
        result = counterfactual_market_move(100.0, 100.05, None)
        self.assertFalse(result["missed_opportunity"])
        self.assertLess(result["best_move_pct"], 0.20)

    def test_no_trade_review_marks_aligned_candidate_as_not_missed(self):
        result = counterfactual_market_move(100.0, 102.0, "UP")
        self.assertGreater(result["candidate_return_pct"], 0)
        self.assertFalse(result["missed_opportunity"])


    def test_adaptive_lean_floor_uses_only_relevant_reviewed_abstentions(self):
        from jarvis_learning import adaptive_lean_quality_floor
        missed = adaptive_lean_quality_floor([
            {"reason": "No 2-of-3 majority", "samples": 10, "missed_opportunities": 8},
            {"reason": "High-impact news risk", "samples": 100, "missed_opportunities": 100},
        ])
        self.assertEqual(missed["quality_floor"], 60.0)
        self.assertEqual(missed["samples"], 10)
        self.assertTrue(missed["adjusted"])
        avoided = adaptive_lean_quality_floor([
            {"reason": "Majority quality is below 65", "samples": 10, "missed_opportunities": 1},
        ])
        self.assertEqual(avoided["quality_floor"], 70.0)
        insufficient = adaptive_lean_quality_floor([
            {"reason": "No 2-of-3 majority", "samples": 9, "missed_opportunities": 8},
        ])
        self.assertEqual(insufficient["quality_floor"], 65.0)
        self.assertFalse(insufficient["adjusted"])

    def test_initial_reversal_uses_two_of_three_majority_and_minimum_score(self):
        self.assertFalse(initial_reversal_pending("UP", "DOWN", 2, 2, 85))
        self.assertFalse(initial_reversal_pending("UP", "DOWN", 2, 3, 90))
        self.assertTrue(initial_reversal_pending("UP", "DOWN", 2, 2, 74))
        self.assertFalse(initial_reversal_pending("UP", "UP", 2, 3, 70))


if __name__ == "__main__":
    unittest.main()
