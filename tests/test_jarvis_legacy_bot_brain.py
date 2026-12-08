import unittest

from obsidian_signal_brains import adjudicate_bot_signals, legacy_bot_signal_report


class LegacyBotBrainTests(unittest.TestCase):
    def test_btc_5m_history_can_qualify_without_counting_flips_as_losses(self):
        report = legacy_bot_signal_report(
            {
                "bot": "multi", "side": "UP", "initial_side": "UP",
                "score": 4, "market_score": 0.45, "flip_risk": 40,
                "timeframe": 5,
            },
            {"wins": 35, "losses": 14, "flips": 6},
        )
        self.assertIsNotNone(report)
        self.assertEqual(report["history_sample"], 49)
        self.assertEqual(report["history_flips"], 6)
        self.assertEqual(report["history_win_rate"], 71.4)
        self.assertEqual(report["confidence"], 65.0)

    def test_btc_15m_history_is_evaluated_separately(self):
        report = legacy_bot_signal_report(
            {
                "bot": "multi", "side": "DOWN", "initial_side": "DOWN",
                "score": -4, "market_score": -0.4, "flip_risk": 45,
                "timeframe": 15,
            },
            {"wins": 24, "losses": 12, "flips": 6},
        )
        self.assertIsNotNone(report)
        self.assertEqual(report["history_sample"], 36)
        self.assertEqual(report["history_win_rate"], 66.7)

    def test_low_reliability_or_small_samples_do_not_vote(self):
        event = {
            "bot": "multi", "side": "UP", "initial_side": "UP",
            "score": 4, "market_score": 0.4, "flip_risk": 40,
        }
        self.assertIsNone(legacy_bot_signal_report(
            event, {"wins": 66, "losses": 71, "flips": 13}
        ))
        self.assertIsNone(legacy_bot_signal_report(
            event, {"wins": 5, "losses": 1, "flips": 1}
        ))

    def test_flip_risk_and_disagreement_veto_legacy_vote(self):
        base = {
            "bot": "multi", "side": "UP", "initial_side": "UP",
            "score": 4, "market_score": 0.4, "flip_risk": 50,
        }
        history = {"wins": 35, "losses": 14, "flips": 6}
        self.assertIsNone(legacy_bot_signal_report(base, history))
        opposing = dict(base, flip_risk=40, market_score=-0.5)
        self.assertIsNone(legacy_bot_signal_report(opposing, history))
        mismatched = dict(base, flip_risk=40, side="UP", score=-4)
        self.assertIsNone(legacy_bot_signal_report(mismatched, history))

    def test_legacy_bot_report_requires_explicit_bot_identity(self):
        report = legacy_bot_signal_report(
            {
                "side": "UP", "initial_side": "UP", "score": 4,
                "market_score": 0.4, "flip_risk": 40,
            },
            {"wins": 35, "losses": 14, "flips": 6},
        )
        self.assertIsNone(report)


if __name__ == "__main__":
    unittest.main()
