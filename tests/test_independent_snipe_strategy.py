import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:5432/unused")

import obsidian_practice_worker as worker


class IndependentSnipeStrategyTests(unittest.TestCase):
    def setUp(self):
        self.market = {
            "symbol": "BTCUSDT", "price": 90000.0, "direction": "UP",
            "evidence_quality": 84.0, "suggested_stop_distance_pct": 0.3,
            "atr_pct": 0.2,
        }
        self.chart = {
            "decision": "VETO", "snipe_candidate": True,
            "snipe_direction": "UP", "evidence_quality": 88.0,
            "sweep": "LOW_SWEEP_RECLAIM",
        }

    @patch.object(worker, "market_research_snapshot", return_value={"available": False})
    @patch.object(worker, "build_context_brain", return_value={"high_impact_news_risk": False})
    @patch.object(worker, "bot_brain_snapshot", return_value={"available": False, "conflict": False})
    @patch.object(worker, "okx_flow_snapshot", return_value={"available": False})
    @patch.object(worker, "challenge_brain", return_value={"decision": "VETO"})
    @patch.object(worker, "chart_brain")
    @patch.object(worker, "market_brain")
    def test_snipe_can_qualify_without_general_chart_or_primary_call(
        self, market_brain, chart_brain, *_mocks
    ):
        market_brain.return_value = self.market
        chart_brain.return_value = self.chart

        result = worker.snipe_strategy_decision("BTC", 5, object())

        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertTrue(result["snipe_candidate"])
        self.assertEqual(result["brain_consensus"]["votes"], 2)
        self.assertEqual(result["brain_consensus"]["reason"], "Independent snipe evidence agrees")

    @patch.object(worker, "chart_brain")
    @patch.object(worker, "market_brain")
    def test_snipe_rejects_disagreeing_independent_sources(self, market_brain, chart_brain):
        market_brain.return_value = self.market
        chart_brain.return_value = {**self.chart, "snipe_direction": "DOWN"}

        result = worker.snipe_strategy_decision("BTC", 5)

        self.assertIsNone(result)

    @patch.object(worker, "chart_brain")
    @patch.object(worker, "market_brain")
    def test_snipe_rejects_missing_sweep_setup(self, market_brain, chart_brain):
        market_brain.return_value = self.market
        chart_brain.return_value = {**self.chart, "snipe_candidate": False}

        result = worker.snipe_strategy_decision("BTC", 5)

        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
