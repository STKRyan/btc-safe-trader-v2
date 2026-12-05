from datetime import datetime, timezone, timedelta
import unittest

from web.signal_contract import build_signal_contract, summarize_strategy_performance


NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)


def candidate(**overrides):
    value = {
        "strategy": "btc_scalp",
        "strategy_version": "2",
        "market_type": "crypto",
        "market_id": "BTC-USD-5m",
        "action": "BUY",
        "buy_rate": 68,
        "sell_rate": 32,
        "rates_calibrated": True,
        "rate_basis": "validated_out_of_sample_model",
        "entry": 90000,
        "target": 90400,
        "stop": 89750,
        "reason": "Fresh independent confirmation",
        "evidence": ["order_book_imbalance", "momentum_confirmation"],
        "evidence_fingerprint": "snapshot-001",
        "evidence_at": (NOW - timedelta(seconds=5)).isoformat(),
    }
    value.update(overrides)
    return value


class SignalContractTests(unittest.TestCase):
    def test_valid_fresh_signal_preserves_strategy_rates_and_plan(self):
        result = build_signal_contract(candidate(), now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "BUY")
        self.assertEqual((result["buy_rate"], result["sell_rate"]), (68, 32))
        self.assertEqual(result["entry"], 90000)
        self.assertTrue(result["data_fresh"])

    def test_retest_is_a_valid_first_class_action(self):
        result = build_signal_contract(
            candidate(
                action="RETEST",
                reason="Price is revisiting the prior breakout level",
                evidence=["support_retest_in_progress"],
            ),
            now=NOW,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "RETEST")
        self.assertTrue(result["data_fresh"])

    def test_uncalibrated_rates_are_never_invented(self):
        result = build_signal_contract(
            candidate(rates_calibrated=False, buy_rate=99, sell_rate=1), now=NOW
        )
        self.assertTrue(result["ok"])
        self.assertIsNone(result["buy_rate"])
        self.assertIsNone(result["sell_rate"])
        self.assertFalse(result["rates_calibrated"])

    def test_stale_signal_is_wait_and_rates_are_withheld(self):
        result = build_signal_contract(
            candidate(evidence_at=(NOW - timedelta(minutes=10)).isoformat()), now=NOW
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "WAIT")
        self.assertIsNone(result["buy_rate"])
        self.assertFalse(result["data_fresh"])

    def test_future_dated_evidence_is_not_actionable(self):
        result = build_signal_contract(
            candidate(evidence_at=(NOW + timedelta(seconds=10)).isoformat()), now=NOW
        )
        self.assertEqual(result["action"], "WAIT")
        self.assertFalse(result["data_fresh"])

    def test_rates_cannot_change_without_new_evidence_fingerprint(self):
        previous = build_signal_contract(candidate(), now=NOW)
        result = build_signal_contract(
            candidate(buy_rate=72, sell_rate=28), now=NOW, previous=previous
        )
        self.assertEqual(result, {"ok": False, "reason": "rates_changed_without_new_evidence"})

    def test_rates_need_explicit_calibration_and_valid_values(self):
        result = build_signal_contract(candidate(buy_rate=101), now=NOW)
        self.assertEqual(result, {"ok": False, "reason": "invalid_calibrated_rates"})

    def test_sports_contract_preserves_yes_no_side_not_crypto_semantics(self):
        result = build_signal_contract(
            candidate(
                market_type="sports",
                market_id="game-123-moneyline",
                outcome_side="YES - Home team",
                action="BUY",
            ),
            now=NOW,
        )
        self.assertEqual(result["market_type"], "sports")
        self.assertEqual(result["outcome_side"], "YES - Home team")

    def test_missing_evidence_fingerprint_rejected(self):
        result = build_signal_contract(candidate(evidence_fingerprint=""), now=NOW)
        self.assertEqual(result, {"ok": False, "reason": "missing_evidence_fingerprint"})


class StrategyPerformanceTests(unittest.TestCase):
    def test_only_settled_results_count_and_strategies_stay_separate(self):
        result = summarize_strategy_performance([
            {"strategy": "btc_scalp", "outcome": "WIN", "settled": True},
            {"strategy": "btc_scalp", "outcome": "LOSS", "settled": True},
            {"strategy": "btc_scalp", "outcome": "WIN", "settled": False},
            {"strategy": "sports_parlay", "outcome": "WIN", "settled": True},
            {"strategy": "sports_parlay", "outcome": "PUSH", "settled": True},
            {"strategy": "sports_parlay", "outcome": "VOID", "settled": True},
        ])
        self.assertEqual(result["btc_scalp"]["win_rate"], 50.0)
        self.assertEqual(result["sports_parlay"]["win_rate"], 100.0)
        self.assertEqual(result["sports_parlay"]["pushes"], 1)
        self.assertEqual(result["sports_parlay"]["voids"], 1)

    def test_no_decided_outcomes_has_no_fake_win_rate(self):
        result = summarize_strategy_performance([
            {"strategy": "new_strategy", "outcome": "PUSH", "settled": True}
        ])
        self.assertIsNone(result["new_strategy"]["win_rate"])


if __name__ == "__main__":
    unittest.main()
