import unittest

from web.strategy_engine import IndependentStrategyEngine


class StrategySessionFallbackTests(unittest.TestCase):
    def test_qualified_paper_plan_can_run_without_database_persistence(self):
        engine = IndependentStrategyEngine()
        engine.db_url = ""
        opened = engine._open_trade("BTC", "SCALP", "UP", 90000.0, 90405.0, 89775.0, 78)
        self.assertTrue(opened)
        plan = engine.active[("BTC", "SCALP")]
        self.assertIsNone(plan["id"])
        self.assertFalse(plan["persisted"])
        self.assertEqual(plan["entry"], 90000.0)

    def test_each_strategy_has_an_independent_horizon_and_threshold(self):
        from web.strategy_engine import STRATEGIES
        self.assertEqual(set(STRATEGIES), {"SCALP", "SNIPE", "FLIP", "HOLD"})
        self.assertEqual(len({item["horizon"] for item in STRATEGIES.values()}), 4)
        self.assertTrue(all(item["threshold"] >= 65 for item in STRATEGIES.values()))


if __name__ == "__main__":
    unittest.main()
