from __future__ import annotations

import unittest

from obsidian_paper_guidance import build_position_guidance, update_scalp_trailing_stop


class PaperPositionGuidanceTests(unittest.TestCase):
    def test_up_position_stays_in_while_between_stop_and_target(self):
        result = build_position_guidance(direction="UP", entry_price=100, mark_price=100.5,
            stop_price=99, target_price=102)
        self.assertEqual(result["action"], "STAY_IN")
        self.assertIn("stop and target", result["reason"])

    def test_down_position_detects_near_stop(self):
        result = build_position_guidance(direction="DOWN", entry_price=100, mark_price=100.8,
            stop_price=101, target_price=98)
        self.assertEqual(result["action"], "EXIT")

    def test_target_reached_is_reported_before_hold(self):
        result = build_position_guidance(direction="UP", entry_price=100, mark_price=102,
            stop_price=99, target_price=102)
        self.assertEqual(result["action"], "TAKE_PROFIT")

    def test_scalp_first_profit_review_is_not_a_guaranteed_exit(self):
        result = build_position_guidance(direction="UP", entry_price=100, mark_price=101.35,
            stop_price=99.65, target_price=110, strategy="scalp", peak_return_pct=1.0)
        self.assertEqual(result["action"], "PROTECT")
        self.assertIn("not guaranteed", result["reason"])

    def test_scalp_trailing_stop_arms_at_one_percent_net_and_locks_profit(self):
        result = update_scalp_trailing_stop(direction="UP", entry_price=100,
            mark_price=101.31, stop_price=99.65)
        self.assertTrue(result["trail_active"])
        self.assertGreater(result["stop_price"], 100)
        self.assertGreater(result["protected_net_floor_pct"], 0)

    def test_scalp_trailing_stop_never_moves_backwards(self):
        up = update_scalp_trailing_stop(direction="UP", entry_price=100,
            mark_price=102, stop_price=101, peak_return_pct=1.0, trail_active=True)
        self.assertGreaterEqual(up["stop_price"], 101)
        down = update_scalp_trailing_stop(direction="DOWN", entry_price=100,
            mark_price=98, stop_price=99, peak_return_pct=1.0, trail_active=True)
        self.assertLessEqual(down["stop_price"], 99)

    def test_scalp_with_trailing_stop_can_stay_in(self):
        result = build_position_guidance(direction="UP", entry_price=100, mark_price=101.2,
            stop_price=100.8, target_price=110, strategy="scalp",
            peak_return_pct=1.4, trail_active=True)
        self.assertEqual(result["action"], "STAY_IN")
        self.assertIn("trailing stop", result["reason"])


if __name__ == "__main__":
    unittest.main()
