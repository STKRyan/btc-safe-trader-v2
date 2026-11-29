import unittest
from three_brain_intelligence import adjudicate_snipes, contract_quality, settled_brain_score
GOOD={"bid":0.48,"ask":0.49,"depth_usd":5000,"quote_age_seconds":1}
class FourBrainTests(unittest.TestCase):
    def run_vote(self,r,legacy=True,risk=10):
        return adjudicate_snipes(*r[:3],okx_brain=r[3],up_contract=GOOD,down_contract=GOOD,up_flip_risk=risk,down_flip_risk=risk,legacy_gate_passed=legacy)
    def test_three_of_four_confirm(self):
        r=[{"side":"UP","confidence":90},{"side":"UP","confidence":85},{"side":"UP","confidence":80},{"side":"DOWN","confidence":75}]
        x=self.run_vote(r); self.assertEqual(x["up"]["status"],"CONFIRMED"); self.assertEqual(x["up"]["votes"],3); self.assertEqual(len(x["brains"]),4)
    def test_two_of_four_is_risky(self):
        r=[{"side":"UP","confidence":95},{"side":"UP","confidence":90},{"side":"DOWN","confidence":80},{"side":None,"confidence":0}]
        self.assertEqual(self.run_vote(r)["up"]["status"],"RISKY")
    def test_stale_brain_abstains(self):
        r=[{"side":"UP","confidence":90},{"side":"UP","confidence":85},{"side":"UP","confidence":80},{"side":"UP","confidence":99,"fresh":False}]
        x=self.run_vote(r); self.assertEqual(x["up"]["votes"],3); self.assertNotIn("OKX",x["up"]["supporting_brains"])
    def test_majority_cannot_bypass_legacy_gate(self):
        r=[{"side":"DOWN","confidence":95}]*4; self.assertEqual(self.run_vote(r,legacy=False)["down"]["status"],"RISKY")
    def test_two_votes_never_confirm(self):
        r=[{"side":"UP","confidence":95},{"side":"UP","confidence":95},{"side":"DOWN","confidence":95},{"side":"DOWN","confidence":95}]
        x=self.run_vote(r); self.assertEqual(x["up"]["status"],"RISKY"); self.assertEqual(x["down"]["status"],"RISKY")
    def test_quality_and_scoring(self):
        self.assertFalse(contract_quality({"bid":.48,"ask":.49,"depth_usd":100,"quote_age_seconds":20})[0])
        self.assertEqual(settled_brain_score("UP","DOWN")["result"],"LOSS")
if __name__=="__main__": unittest.main()
