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
        self.assertEqual(set(STRATEGIES), {"SCALP", "SNIPE", "FLIP"})
        self.assertEqual(len({item["horizon"] for item in STRATEGIES.values()}), 3)
        self.assertTrue(all(item["threshold"] >= 65 for item in STRATEGIES.values()))

    def test_five_and_fifteen_minute_engines_have_separate_ledgers(self):
        five = IndependentStrategyEngine(5)
        fifteen = IndependentStrategyEngine(15)
        self.assertEqual(five.timeframe, 5)
        self.assertEqual(fifteen.timeframe, 15)
        self.assertNotEqual(five.table, fifteen.table)
        self.assertEqual(five.table, "jarvis_strategy_trades_5m")
        self.assertEqual(fifteen.table, "jarvis_strategy_trades_15m")

    def test_live_strategy_scoreboard_keeps_historical_settled_rows(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / "web" / "strategy_engine.py").read_text()
        migration = (Path(__file__).resolve().parents[1] / "migrations" / "024_jarvis_strategy_engine_scoreboard_reset.sql").read_text()
        # Historical wins/losses remain part of the live scoreboard. A reset
        # marker/filter would hide valid settled outcomes from the user's record.
        self.assertNotIn("jarvis_strategy_engine_scoreboard_resets", source)
        self.assertIn("WHERE asset=%s AND strategy=%s AND status='CLOSED'", source)
        self.assertNotIn("t.closed_at >= r.reset_at", source)
        self.assertIn("VALUES ('SCALP'), ('SNIPE'), ('FLIP')", migration)
        self.assertNotIn("DELETE FROM", migration)
        self.assertNotIn("TRUNCATE", migration)

    def test_empty_live_strategy_record_reports_zero_percent(self):
        engine = IndependentStrategyEngine()
        engine.db_url = ""
        self.assertEqual(engine._stats("BTC", "SCALP")["win_rate"], 0.0)

    def test_strategy_evidence_is_two_sided_not_a_win_probability(self):
        source = open("web/strategy_engine.py", encoding="utf-8").read()
        self.assertIn('"up_evidence_pct": up_evidence', source)
        self.assertIn('"down_evidence_pct": down_evidence', source)
        self.assertIn('Scores are evidence meters, never win-probability estimates.', source)

    def test_specialist_engines_track_all_seven_assets_independently(self):
        from web.strategy_engine import ASSETS
        import time

        engine = IndependentStrategyEngine(5)
        engine.db_url = ""
        for index, asset in enumerate(sorted(ASSETS)):
            self.assertIsNone(engine.update({
                "type": "spot_trade", "symbol": f"{asset}USDT",
                "price": 100.0 + index, "received_ts": time.time() + index * 0.001,
            }))
        self.assertEqual(set(engine.prices), ASSETS)
        self.assertEqual(len(engine.active), 0)

    def test_specialist_engines_accept_btc_for_both_supported_horizons(self):
        five = IndependentStrategyEngine(5)
        fifteen = IndependentStrategyEngine(15)
        self.assertEqual(five.timeframe, 5)
        self.assertEqual(fifteen.timeframe, 15)
        self.assertEqual(five.table, "jarvis_strategy_trades_5m")
        self.assertEqual(fifteen.table, "jarvis_strategy_trades_15m")


if __name__ == "__main__":
    unittest.main()
