import unittest

from three_brain_intelligence import adjudicate_snipes, contract_quality, settled_brain_score


GOOD = {"bid": 0.48, "ask": 0.49, "depth_usd": 5000, "quote_age_seconds": 1}


class ThreeBrainTests(unittest.TestCase):
    def run_vote(self, reports, legacy=True, risk=10):
        return adjudicate_snipes(
            *reports[:3],
            up_contract=GOOD,
            down_contract=GOOD,
            up_flip_risk=risk,
            down_flip_risk=risk,
            legacy_gate_passed=legacy,
        )

    def test_three_brains_confirm_with_all_safety_gates(self):
        reports = [
            {"side": "UP", "confidence": 90},
            {"side": "UP", "confidence": 85},
            {"side": "UP", "confidence": 80},
        ]
        result = self.run_vote(reports)
        self.assertEqual(result["up"]["status"], "CONFIRMED")
        self.assertEqual(result["up"]["votes"], 3)
        self.assertEqual(len(result["brains"]), 3)

    def test_two_of_three_can_confirm_when_all_gates_pass(self):
        reports = [
            {"side": "UP", "confidence": 95},
            {"side": "UP", "confidence": 90},
            {"side": "DOWN", "confidence": 80},
        ]
        self.assertEqual(self.run_vote(reports)["up"]["status"], "CONFIRMED")

    def test_stale_brain_abstains(self):
        reports = [
            {"side": "UP", "confidence": 90},
            {"side": "UP", "confidence": 85},
            {"side": "UP", "confidence": 80, "fresh": False},
        ]
        result = self.run_vote(reports)
        self.assertEqual(result["up"]["votes"], 2)
        self.assertEqual(result["up"]["status"], "CONFIRMED")

    def test_legacy_gate_blocks_confirmation(self):
        reports = [{"side": "DOWN", "confidence": 95}] * 3
        self.assertEqual(self.run_vote(reports, legacy=False)["down"]["status"], "RISKY")

    def test_high_flip_risk_blocks_confirmation(self):
        reports = [{"side": "UP", "confidence": 95}] * 3
        self.assertEqual(self.run_vote(reports, risk=80)["up"]["status"], "RISKY")

    def test_no_signal_means_no_snipe(self):
        reports = [{"side": None, "confidence": 0}] * 3
        self.assertEqual(self.run_vote(reports)["overall"], "NO SNIPE")

    def test_contract_quality_and_brain_loss_scoring(self):
        self.assertFalse(contract_quality({
            "bid": 0.48, "ask": 0.49, "depth_usd": 100, "quote_age_seconds": 20
        })[0])
        self.assertEqual(settled_brain_score("UP", "DOWN")["result"], "LOSS")


if __name__ == "__main__":
    unittest.main()
