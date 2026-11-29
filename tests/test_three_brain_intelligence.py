import unittest
from three_brain_intelligence import adjudicate_snipes, contract_quality, settled_brain_score

GOOD = {"bid": 0.48, "ask": 0.49, "depth_usd": 5000, "quote_age_seconds": 1}


class ThreeBrainTests(unittest.TestCase):
    def run_vote(self, reports, legacy=True, risk=10, okx=None):
        return adjudicate_snipes(
            *reports[:3], okx_brain=okx,
            up_contract=GOOD, down_contract=GOOD,
            up_flip_risk=risk, down_flip_risk=risk,
            legacy_gate_passed=legacy,
        )

    def test_three_of_three_confirm_and_ignore_okx(self):
        reports = [
            {"side": "UP", "confidence": 90},
            {"side": "UP", "confidence": 85},
            {"side": "UP", "confidence": 80},
        ]
        x = self.run_vote(reports, okx={"side": "DOWN", "confidence": 99})
        self.assertEqual(x["up"]["status"], "CONFIRMED")
        self.assertEqual(x["up"]["votes"], 3)
        self.assertEqual(len(x["brains"]), 3)
        self.assertNotIn("OKX", [brain["name"] for brain in x["brains"]])

    def test_two_of_three_is_risky(self):
        reports = [
            {"side": "UP", "confidence": 95},
            {"side": "UP", "confidence": 90},
            {"side": "DOWN", "confidence": 80},
        ]
        self.assertEqual(self.run_vote(reports)["up"]["status"], "RISKY")

    def test_stale_brain_abstains(self):
        reports = [
            {"side": "UP", "confidence": 90},
            {"side": "UP", "confidence": 85},
            {"side": "UP", "confidence": 80, "fresh": False},
        ]
        x = self.run_vote(reports)
        self.assertEqual(x["up"]["votes"], 2)
        self.assertEqual(x["up"]["status"], "RISKY")

    def test_legacy_brain_gate_does_not_veto_snipe_verdict(self):
        reports = [{"side": "DOWN", "confidence": 95}] * 3
        self.assertEqual(self.run_vote(reports, legacy=False)["down"]["status"], "CONFIRMED")

    def test_two_votes_never_confirm(self):
        reports = [
            {"side": "UP", "confidence": 95},
            {"side": "UP", "confidence": 95},
            {"side": "DOWN", "confidence": 95},
        ]
        x = self.run_vote(reports)
        self.assertEqual(x["up"]["status"], "RISKY")
        self.assertEqual(x["down"]["status"], "RISKY")

    def test_quality_and_scoring(self):
        self.assertFalse(contract_quality({
            "bid": 0.48, "ask": 0.49, "depth_usd": 100, "quote_age_seconds": 20
        })[0])
        self.assertEqual(settled_brain_score("UP", "DOWN")["result"], "LOSS")


if __name__ == "__main__":
    unittest.main()
