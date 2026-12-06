import unittest

from web.strategy_engine import IndependentStrategyEngine


class StrategySessionFallbackTests(unittest.TestCase):
    def test_quick_and_risk_hold_use_separate_ledgers_and_targets(self):
        quick = IndependentStrategyEngine(5, "QUICK")
        risk = IndependentStrategyEngine(5, "RISK_HOLD")
        self.assertNotEqual(quick.table, risk.table)
        self.assertGreater(risk.specs["SCALP"]["target_pct"], quick.specs["SCALP"]["target_pct"])
        self.assertGreater(risk.specs["SCALP"]["max_hold_seconds"], quick.specs["SCALP"]["max_hold_seconds"])
        self.assertGreater(risk.specs["SCALP"]["threshold"], quick.specs["SCALP"]["threshold"])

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

    def test_five_and_fifteen_minute_engines_have_separate_ledgers(self):
        five = IndependentStrategyEngine(5)
        fifteen = IndependentStrategyEngine(15)
        self.assertEqual(five.timeframe, 5)
        self.assertEqual(fifteen.timeframe, 15)
        self.assertNotEqual(five.table, fifteen.table)
        self.assertEqual(five.table, "jarvis_strategy_trades_5m")
        self.assertEqual(fifteen.table, "jarvis_strategy_trades_15m")

    def test_strategy_evidence_is_two_sided_not_a_win_probability(self):
        source = open("web/strategy_engine.py", encoding="utf-8").read()
        self.assertIn('"up_evidence_pct": up_evidence', source)
        self.assertIn('"down_evidence_pct": down_evidence', source)
        self.assertIn('Scores are evidence meters, never win-probability estimates.', source)


if __name__ == "__main__":
    unittest.main()
