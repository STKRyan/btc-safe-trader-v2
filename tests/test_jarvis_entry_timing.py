import unittest

from jarvis_entry_timing import evaluate_entry_window


def evidence(score=94, votes=3, venues=2, atr=0.3):
    return {
        "evidence_score": score,
        "brain_consensus": {"votes": votes},
        "venue_confirmations": venues,
        "atr_pct": atr,
    }


class AdaptiveEntryTimingTests(unittest.TestCase):
    def test_strong_stable_setup_can_enter_early_after_two_scans(self):
        result = evaluate_entry_window(5, evidence(), 30, 2)
        self.assertTrue(result["ready"])
        self.assertEqual(result["wait_seconds"], 0)

    def test_five_minute_wait_never_exceeds_two_minutes(self):
        result = evaluate_entry_window(5, evidence(84, 2, 1, 1.2), 50, 2)
        self.assertFalse(result["ready"])
        self.assertLessEqual(result["wait_seconds"], 120)

    def test_fifteen_minute_wait_can_extend_to_five_minutes(self):
        result = evaluate_entry_window(15, evidence(84, 2, 1, 2.0), 100, 2)
        self.assertFalse(result["ready"])
        self.assertLessEqual(result["wait_seconds"], 300)
        self.assertGreater(result["wait_seconds"], 120)

    def test_no_entry_after_expiry_without_strong_confirmed_evidence(self):
        result = evaluate_entry_window(15, evidence(83, 2, 1), 301, 2)
        self.assertFalse(result["ready"])

    def test_requires_two_scan_confirmations(self):
        result = evaluate_entry_window(5, evidence(), 100, 1)
        self.assertFalse(result["ready"])

    def test_strong_confirmed_call_can_enter_at_maximum_wait_boundary(self):
        result = evaluate_entry_window(15, evidence(90, 3, 2), 300, 2)
        self.assertTrue(result["ready"])

    def test_hourly_and_four_hour_holds_remain_supported(self):
        result = evaluate_entry_window(60, evidence(90, 3, 2), 120, 2)
        self.assertTrue(result["ready"])

    def test_market_window_end_uses_active_candle_boundary(self):
        from jarvis_entry_timing import market_window_end_epoch
        self.assertEqual(market_window_end_epoch(5, 601), 900)
        self.assertEqual(market_window_end_epoch(15, 901), 1800)


if __name__ == "__main__":
    unittest.main()
