import unittest

from three_brain_intelligence import adjudicate_snipes, contract_quality, settled_brain_score


GOOD = {"bid": 0.48, "ask": 0.49, "depth_usd": 5000, "quote_age_seconds": 1}


class ThreeBrainTests(unittest.TestCase):
    def test_two_brains_and_all_safety_gates_confirm(self):
        result = adjudicate_snipes(
            {"side": "UP", "confidence": 90, "fresh": True},
            {"side": "UP", "confidence": 85, "fresh": True},
            {"side": "UP", "confidence": 80, "fresh": True},
            up_contract=GOOD, down_contract=GOOD,
            up_flip_risk=20, down_flip_risk=80,
            legacy_gate_passed=True,
        )
        self.assertEqual(result["up"]["status"], "CONFIRMED")
        self.assertEqual(result["down"]["status"], "NONE")

    def test_high_flip_risk_is_risky_not_confirmed(self):
        result = adjudicate_snipes(
            {"side": "UP", "confidence": 95},
            {"side": "UP", "confidence": 90},
            {"side": "DOWN", "confidence": 75},
            up_contract=GOOD, down_contract=GOOD,
            up_flip_risk=80, down_flip_risk=80,
            legacy_gate_passed=True,
        )
        self.assertEqual(result["up"]["status"], "RISKY")
        self.assertIn("SNIPE RISKY", result["up"]["label"])
        self.assertEqual(result["up"]["label"], "SNIPE RISKY — UP")

    def test_majority_cannot_bypass_legacy_gate(self):
        result = adjudicate_snipes(
            {"side": "DOWN", "confidence": 95},
            {"side": "DOWN", "confidence": 90},
            {"side": "DOWN", "confidence": 85},
            up_contract=GOOD, down_contract=GOOD,
            up_flip_risk=10, down_flip_risk=10,
            legacy_gate_passed=False,
        )
        self.assertEqual(result["down"]["status"], "RISKY")

    def test_no_signal_means_no_snipe(self):
        result = adjudicate_snipes(
            {"side": None, "confidence": 0},
            {"side": None, "confidence": 0},
            {"side": None, "confidence": 0},
            up_contract=GOOD, down_contract=GOOD,
            up_flip_risk=30, down_flip_risk=30,
            legacy_gate_passed=True,
        )
        self.assertEqual(result["overall"], "NO SNIPE")

    def test_stale_or_thin_contract_cannot_confirm(self):
        bad = {"bid": 0.48, "ask": 0.49, "depth_usd": 100, "quote_age_seconds": 20}
        ok, reason = contract_quality(bad)
        self.assertFalse(ok)
        self.assertTrue(reason)

    def test_brain_loss_scoring(self):
        self.assertEqual(settled_brain_score("UP", "DOWN")["result"], "LOSS")
        self.assertEqual(settled_brain_score("DOWN", "DOWN")["result"], "WIN")


if __name__ == "__main__":
    unittest.main()
