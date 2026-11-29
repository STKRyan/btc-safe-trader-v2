import unittest

from three_brain_intelligence import adjudicate_snipes


class ThreeBrainSnipeTests(unittest.TestCase):
    def setUp(self):
        self.contract = {
            "bid": 0.50,
            "ask": 0.51,
            "depth_usd": 2500,
            "quote_age_seconds": 1,
            "min_depth_usd": 1000,
            "max_spread_pct": 2.5,
            "max_quote_age_seconds": 5,
        }

    def brain(self, side="UP", confidence=80):
        return {
            "available": True,
            "fresh": True,
            "side": side,
            "confidence": confidence,
            "reasons": ["fresh test evidence"],
        }

    def decide(self, orderflow=None, chart=None, contract_brain=None, okx=None,
               up_risk=20, legacy_gate_passed=True):
        return adjudicate_snipes(
            orderflow, chart, contract_brain, okx_brain=okx,
            up_contract=self.contract, down_contract=self.contract,
            up_flip_risk=up_risk, down_flip_risk=20,
            legacy_gate_passed=legacy_gate_passed,
        )

    def test_three_snipe_brains_confirm_without_okx_or_legacy_veto(self):
        result = self.decide(
            self.brain(), self.brain(), self.brain(),
            okx=self.brain("DOWN", 99), legacy_gate_passed=False,
        )
        self.assertEqual(result["up"]["status"], "CONFIRMED")
        self.assertEqual(result["up"]["votes"], 3)
        self.assertEqual(len(result["brains"]), 3)
        self.assertNotIn("OKX", [brain["name"] for brain in result["brains"]])

    def test_two_of_three_is_risky_not_confirmed(self):
        result = self.decide(self.brain(), self.brain(), None)
        self.assertEqual(result["up"]["status"], "RISKY")
        self.assertEqual(result["up"]["votes"], 2)

    def test_one_of_three_is_risky(self):
        result = self.decide(self.brain(), None, None)
        self.assertEqual(result["up"]["status"], "RISKY")
        self.assertEqual(result["up"]["votes"], 1)

    def test_no_directional_support_is_no_entry(self):
        result = self.decide(None, None, None)
        self.assertEqual(result["up"]["status"], "NONE")
        self.assertEqual(result["up"]["votes"], 0)

    def test_high_flip_risk_blocks_confirmation(self):
        result = self.decide(self.brain(), self.brain(), self.brain(), up_risk=70)
        self.assertNotEqual(result["up"]["status"], "CONFIRMED")


if __name__ == "__main__":
    unittest.main()
