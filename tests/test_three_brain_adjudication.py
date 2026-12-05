import unittest

from website_three_brain import build_context_brain, adjudicate_three_brains


def brain(name, side, quality=90, available=True):
    return {
        "name": name, "available": available, "fresh": True,
        "side": side, "confidence": quality, "evidence_quality": quality,
    }


class ThreeBrainSafetyTests(unittest.TestCase):
    def test_two_of_three_majority_selects_one_direction(self):
        result = adjudicate_three_brains(
            brain("A", "UP"), brain("B", "UP"), brain("C", "DOWN")
        )
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["up_votes"], 2)
        self.assertEqual(result["down_votes"], 1)

    def test_split_vote_never_emits_a_direction(self):
        result = adjudicate_three_brains(
            brain("A", "UP"), brain("B", "DOWN"), brain("C", None, available=False)
        )
        self.assertFalse(result["confirmed"])
        self.assertIsNone(result["direction"])

    def test_unavailable_brain_does_not_count_as_a_vote(self):
        result = adjudicate_three_brains(
            brain("A", "DOWN"), brain("B", "DOWN"), brain("C", "UP", available=False)
        )
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["direction"], "DOWN")
        self.assertEqual(result["active_brains"], 2)

    def test_context_brain_requires_two_independent_confirmations(self):
        result = build_context_brain(
            {"available": True, "fresh": True, "decision": "UP", "evidence_quality": 90},
            {"available": False},
            {"available": False},
            {},
        )
        self.assertFalse(result["available"])
        self.assertIsNone(result["side"])

    def test_high_impact_research_risk_blocks_context(self):
        result = build_context_brain(
            {"available": True, "fresh": True, "decision": "UP", "evidence_quality": 90},
            {"available": True, "fresh": True, "direction": "UP", "evidence_quality": 90},
            {"available": False},
            {"available": True, "articles": [{"title": "Exchange withdrawals suspended after security breach"}]},
        )
        self.assertTrue(result["high_impact_news_risk"])
        self.assertFalse(result["available"])
        self.assertIsNone(result["side"])


if __name__ == "__main__":
    unittest.main()
