import unittest

from website_three_brain import adjudicate_three_brains, build_context_brain


class WebsiteThreeBrainTests(unittest.TestCase):
    def test_context_brain_requires_two_independent_sources(self):
        result = build_context_brain(
            {"available": True, "fresh": True, "decision": "UP", "evidence_quality": 82},
            {"available": True, "direction": "UP", "flow_pct": 8, "book_imbalance": 0.08},
            {"available": False},
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "UP")
        self.assertEqual(result["support_count"], 2)

    def test_kraken_orderbook_counts_as_independent_context_source(self):
        result = build_context_brain(
            {"available": True, "fresh": True, "decision": "UP", "evidence_quality": 82},
            {"available": False},
            {"available": False},
            kraken={"available": True, "fresh": True, "direction": "UP", "confidence": 76},
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "UP")
        self.assertEqual(result["support_count"], 2)
        self.assertIn("KRAKEN", [source["name"] for source in result["sources"]])

    def test_context_brain_abstains_on_conflict(self):
        result = build_context_brain(
            {"available": True, "decision": "UP", "evidence_quality": 82},
            {"available": True, "direction": "DOWN", "flow_pct": -8, "book_imbalance": -0.08},
            {"available": False},
        )
        self.assertFalse(result["available"])
        self.assertIsNone(result["side"])

    def test_high_impact_web_headline_blocks_context_brain(self):
        result = build_context_brain(
            {"available": True, "decision": "UP", "evidence_quality": 84},
            {"available": True, "direction": "UP", "flow_pct": 8, "book_imbalance": 0.08},
            {"available": False},
            {"ok": True, "articles": [{"title": "Major exchange hacked; withdrawals suspended"}]},
        )
        self.assertTrue(result["high_impact_news_risk"])
        self.assertFalse(result["available"])
        self.assertIsNone(result["side"])

    def test_stale_web_headline_is_ignored(self):
        result = build_context_brain(
            {"available": True, "decision": "UP", "evidence_quality": 86},
            {"available": True, "direction": "UP", "flow_pct": 8, "book_imbalance": 0.08},
            {"available": False},
            {"ok": True, "articles": [{
                "title": "Old exchange hack report",
                "published": "Mon, 01 Jan 2001 00:00:00 GMT"
            }]},
        )
        self.assertFalse(result["high_impact_news_risk"])
        self.assertTrue(result["available"])

    def test_macro_headline_reduces_context_quality_without_forcing_direction(self):
        result = build_context_brain(
            {"available": True, "decision": "UP", "evidence_quality": 86},
            {"available": True, "direction": "UP", "flow_pct": 8, "book_imbalance": 0.08},
            {"available": False},
            {"ok": True, "articles": [{"title": "Federal Reserve rate decision expected today"}]},
        )
        self.assertTrue(result["available"])
        self.assertTrue(result["research"]["macro_event_watch"])
        self.assertLess(result["evidence_quality"], 86)

    def test_two_of_three_majority_confirms(self):
        result = adjudicate_three_brains(
            {"name": "FLOW", "available": True, "side": "UP", "evidence_quality": 86},
            {"name": "CHART", "available": True, "side": "UP", "evidence_quality": 88},
            {"name": "CONTEXT", "available": True, "side": "DOWN", "evidence_quality": 81},
        )
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["votes"], 2)

    def test_one_brain_cannot_force_a_call(self):
        result = adjudicate_three_brains(
            {"name": "FLOW", "available": True, "side": "UP", "evidence_quality": 90},
            {"name": "CHART", "available": False},
            {"name": "CONTEXT", "available": False},
        )
        self.assertFalse(result["confirmed"])
        self.assertIsNone(result["direction"])

    def test_stale_brain_abstains(self):
        result = adjudicate_three_brains(
            {"name": "FLOW", "available": True, "fresh": True, "side": "UP", "evidence_quality": 90},
            {"name": "CHART", "available": True, "fresh": False, "side": "UP", "evidence_quality": 90},
            {"name": "CONTEXT", "available": True, "fresh": True, "side": "DOWN", "evidence_quality": 90},
        )
        self.assertFalse(result["confirmed"])


if __name__ == "__main__":
    unittest.main()
