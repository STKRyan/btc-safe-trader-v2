import unittest

from jarvis_insane_engine import evaluate_insane_candidate


def sample(**overrides):
    data = {
        "timeframe_minutes": 5,
        "direction": "UP",
        "evidence_score": 91,
        "brain_consensus": {"votes": 3},
        "venue_confirmations": 2,
        "snipe_candidate": True,
        "scalp_candidate": True,
        "microstructure": {
            "large_print_book_confirmed": True,
            "directional_signal": "UP",
        },
    }
    data.update(overrides)
    return data


class InsaneEngineTests(unittest.TestCase):
    def test_snipe_requires_5m_and_sweep_candidate(self):
        self.assertTrue(evaluate_insane_candidate(sample(), "snipe")["approved"])
        self.assertFalse(evaluate_insane_candidate(sample(snipe_candidate=False), "snipe")["approved"])
        self.assertFalse(evaluate_insane_candidate(sample(timeframe_minutes=15), "snipe")["approved"])

    def test_scalp_requires_independent_5m_candidate(self):
        self.assertTrue(evaluate_insane_candidate(sample(), "scalp")["approved"])
        self.assertFalse(evaluate_insane_candidate(sample(scalp_candidate=False), "scalp")["approved"])

    def test_whale_call_requires_large_print_and_book_confirmation(self):
        self.assertTrue(evaluate_insane_candidate(sample(), "whale")["approved"])
        self.assertFalse(evaluate_insane_candidate(sample(microstructure={"large_print_book_confirmed": False}), "whale")["approved"])

    def test_hold_requires_three_brain_higher_horizon(self):
        data = sample(timeframe_minutes=15, snipe_candidate=False, scalp_candidate=False)
        self.assertTrue(evaluate_insane_candidate(data, "hold")["approved"])
        data["brain_consensus"] = {"votes": 2}
        self.assertFalse(evaluate_insane_candidate(data, "hold")["approved"])

    def test_mixed_selects_a_strategy_that_passed_its_own_gate(self):
        result = evaluate_insane_candidate(sample(), "mixed")
        self.assertTrue(result["approved"])
        self.assertEqual(result["selected_strategy"], "snipe")


if __name__ == "__main__":
    unittest.main()
