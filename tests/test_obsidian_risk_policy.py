import unittest
from datetime import datetime, timedelta, timezone

from obsidian_risk_policy import (
    DAILY_LOSS_FRACTION,
    MAX_ALLOCATION_FRACTION,
    MAX_TRADE_NOTIONAL_USD,
    MIN_TRADE_NOTIONAL_USD,
    PAPER_STARTING_BALANCE,
    SCALP_RISK_FRACTION,
    NORMAL_RISK_FRACTION,
    SUPPORTED_HORIZONS_MINUTES,
    daily_loss_limit_hit,
    position_plan,
    reentry_allowed,
    select_best_candidate,
    valid_horizon,
)


class PaperRiskPolicyTests(unittest.TestCase):
    def test_supported_horizons_are_explicit(self):
        self.assertEqual(SUPPORTED_HORIZONS_MINUTES, (5, 15, 60, 240, 720, 1440))
        for horizon in SUPPORTED_HORIZONS_MINUTES:
            self.assertTrue(valid_horizon(horizon))
        self.assertFalse(valid_horizon(30))
        self.assertFalse(valid_horizon("24h"))

    def test_normal_position_respects_risk_and_allocation_caps(self):
        plan = position_plan(100, 50000, 8.0, "UP")
        self.assertIsNotNone(plan)
        self.assertGreaterEqual(plan.notional, MIN_TRADE_NOTIONAL_USD)
        self.assertLessEqual(plan.notional, MAX_TRADE_NOTIONAL_USD)
        self.assertLessEqual(plan.notional, 100 * MAX_ALLOCATION_FRACTION)
        self.assertLessEqual(plan.estimated_stop_loss, 100 * NORMAL_RISK_FRACTION + 1e-9)
        self.assertLessEqual(plan.estimated_stop_loss, 1.0 + 1e-9)

    def test_scalp_has_half_the_normal_risk_budget(self):
        normal = position_plan(1000, 50000, 12.0, "UP")
        scalp = position_plan(1000, 50000, 12.0, "DOWN", strategy="snipe")
        self.assertAlmostEqual(scalp.risk_budget, 1000 * SCALP_RISK_FRACTION)
        self.assertLess(scalp.notional, normal.notional)
        self.assertGreaterEqual(scalp.notional, MIN_TRADE_NOTIONAL_USD)
        self.assertLessEqual(normal.notional, MAX_TRADE_NOTIONAL_USD)

    def test_paper_trade_size_is_capped_and_skips_if_minimum_breaks_risk(self):
        small_account = position_plan(100, 50000, 8.0, "UP")
        larger_account = position_plan(10000, 50000, 0.5, "UP")
        lower_equity = position_plan(50, 50000, 8.0, "UP")
        too_risky = position_plan(100, 50000, 200.0, "UP")
        self.assertEqual(small_account.notional, 10.0)  # 10% allocation cap binds at $100 equity.
        self.assertIsNone(lower_equity)  # Never open below the requested $10 minimum.
        self.assertLessEqual(lower_equity.estimated_stop_loss, 50 * NORMAL_RISK_FRACTION + 1e-9)
        self.assertEqual(larger_account.notional, MAX_TRADE_NOTIONAL_USD)
        self.assertIsNone(too_risky)

    def test_target_is_net_1_5r_after_costs(self):
        plan = position_plan(100, 100, 1.0, "UP")
        gross_target_pct = plan.target_distance_pct
        net_target_pct = gross_target_pct - 0.30
        net_stop_pct = plan.stop_distance_pct + 0.30
        self.assertAlmostEqual(net_target_pct / net_stop_pct, 1.5)

    def test_invalid_inputs_fail_closed(self):
        self.assertIsNone(position_plan(100, 0, 1, "UP"))
        self.assertIsNone(position_plan(100, 100, 0, "UP"))
        self.assertIsNone(position_plan(100, 100, 1, "SIDEWAYS"))

    def test_daily_loss_circuit_breaker(self):
        self.assertFalse(daily_loss_limit_hit(100, -2.99))
        self.assertTrue(daily_loss_limit_hit(100, -3.00))
        self.assertTrue(daily_loss_limit_hit(0, 0))

    def test_reentry_requires_new_evidence_after_exit(self):
        exit_at = datetime.now(timezone.utc)
        self.assertFalse(reentry_allowed(exit_at, exit_at))
        self.assertFalse(reentry_allowed(exit_at, exit_at - timedelta(seconds=1)))
        self.assertTrue(reentry_allowed(exit_at, exit_at + timedelta(seconds=1)))

    def test_candidate_selection_never_overrides_veto(self):
        candidates = [
            {"timeframe_minutes": 1440, "direction": "UP", "confirmed": True,
             "safety_veto": True, "risk_adjusted_score": 99},
            {"timeframe_minutes": 60, "direction": "DOWN", "confirmed": True,
             "safety_veto": False, "risk_adjusted_score": 70},
            {"timeframe_minutes": 30, "direction": "UP", "confirmed": True,
             "safety_veto": False, "risk_adjusted_score": 100},
        ]
        self.assertEqual(select_best_candidate(candidates)["timeframe_minutes"], 60)
        self.assertIsNone(select_best_candidate([]))


if __name__ == "__main__":
    unittest.main()
