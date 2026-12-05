import unittest

from jarvis_learning import evaluate_pattern_history, research_proposal_status


class JarvisLearningTests(unittest.TestCase):
    def test_small_sample_never_vetoes(self):
        result = evaluate_pattern_history([("LOSS", -0.5)] * 8)
        self.assertFalse(result["veto"])
        self.assertEqual(result["lesson"], "COLLECTING_EVIDENCE")

    def test_mature_losing_pattern_is_vetoed(self):
        rows = [("WIN", 0.2)] * 4 + [("LOSS", -0.4)] * 26
        result = evaluate_pattern_history(rows)
        self.assertTrue(result["veto"])
        self.assertEqual(result["lesson"], "UNDERPERFORMING_PATTERN")

    def test_profitable_pattern_is_not_vetoed(self):
        rows = [("WIN", 0.3)] * 24 + [("LOSS", -0.2)] * 6
        result = evaluate_pattern_history(rows)
        self.assertFalse(result["veto"])
        self.assertEqual(result["lesson"], "PROMISING_NEEDS_MORE_VALIDATION")

    def test_ties_are_not_counted(self):
        result = evaluate_pattern_history([("TIE", 0.0), ("WIN", 0.2)])
        self.assertEqual(result["sample"], 1)

    def test_code_never_promotes_without_approval(self):
        result = research_proposal_status(500, 500)
        self.assertEqual(result["status"], "READY_FOR_HUMAN_REVIEW")
        self.assertFalse(result["automatic_production_edits"])
        self.assertTrue(result["requires_owner_approval"])


if __name__ == "__main__":
    unittest.main()
