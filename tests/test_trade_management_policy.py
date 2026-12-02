import unittest

from poly_multi_asset_bot import (
    SCALP_MAX_TARGET_ROI,
    SCALP_MIN_TARGET_ROI,
    normalize_trade_controls,
    scalp_entry_price_supported,
    scalp_profit_action,
)


class TradeManagementPolicyTests(unittest.TestCase):
    def test_scalp_target_is_always_between_20_and_50_percent(self):
        low, stop_low = normalize_trade_controls("SCALP", 0.05, -0.40)
        high, stop_high = normalize_trade_controls("SCALP", 0.90, -0.08)
        self.assertEqual(low, SCALP_MIN_TARGET_ROI)
        self.assertEqual(high, SCALP_MAX_TARGET_ROI)
        self.assertEqual(stop_low, -0.14)
        self.assertEqual(stop_high, -0.08)

    def test_stop_can_never_exceed_14_percent_or_be_positive(self):
        self.assertEqual(normalize_trade_controls("HOLD", 0.10, -0.30)[1], -0.14)
        self.assertEqual(normalize_trade_controls("SCALP", 0.20, 0.05)[1], -0.08)

    def test_full_contract_range_is_evaluated_but_target_needs_headroom(self):
        self.assertFalse(scalp_entry_price_supported(0.01, 0.20))
        self.assertTrue(scalp_entry_price_supported(0.02, 0.20))
        self.assertTrue(scalp_entry_price_supported(0.50, 0.20))
        self.assertFalse(scalp_entry_price_supported(0.85, 0.20))
        self.assertFalse(scalp_entry_price_supported(0.99, 0.20))
        self.assertFalse(scalp_entry_price_supported(0.0, 0.20))
        self.assertFalse(scalp_entry_price_supported(1.0, 0.20))

    def test_scalp_sells_half_at_target_and_keeps_runner_open(self):
        action, fraction = scalp_profit_action(0.22, 0.20, 0.61, 0.60, False)
        self.assertEqual(action, "SCALP_TARGET_PARTIAL")
        self.assertEqual(fraction, 0.5)

        action, fraction = scalp_profit_action(0.28, 0.20, 0.65, 0.64, True)
        self.assertEqual(action, "SCALP_RUNNER_HOLD")
        self.assertEqual(fraction, 0.0)

    def test_scalp_exits_runner_after_profit_giveback(self):
        action, fraction = scalp_profit_action(0.24, 0.20, 0.65, 0.62, True)
        self.assertEqual(action, "SCALP_TRAILING_EXIT")
        self.assertEqual(fraction, 1.0)

    def test_no_scalp_partial_is_taken_before_target(self):
        action, fraction = scalp_profit_action(0.12, 0.30, 0.56, 0.55, False)
        self.assertEqual(action, "SCALP_HOLD")
        self.assertEqual(fraction, 0.0)

    def test_confirmed_recovery_keeps_the_scalp_runner_open(self):
        action, fraction = scalp_profit_action(
            0.24, 0.20, 0.65, 0.60, True, recovery_confirmed=True
        )
        self.assertEqual(action, "SCALP_RUNNER_HOLD")
        self.assertEqual(fraction, 0.0)


if __name__ == "__main__":
    unittest.main()
