import os
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:5432/unused")

import obsidian_practice_worker as worker


class OneTimePremiumGrantTests(unittest.TestCase):
    def test_one_time_month_grant_is_audited_and_does_not_touch_stripe(self):
        source = Path(worker.__file__).read_text(encoding="utf-8")
        self.assertIn("OBSIDIAN_ONE_TIME_PREMIUM_GRANT_EMAIL", source)
        self.assertIn("now()+interval '30 days'", source)
        self.assertIn("membership.premium_month_granted", source)
        self.assertIn("app_temporary_membership_grants", source)
        self.assertIn("obsidian_one_time_membership_grants", source)
        self.assertNotIn("STRIPE_SECRET_KEY", source[source.index("def apply_configured_one_time_premium_grant"):source.index("def main():")])


class OwnerPaperPreferenceFallbackTests(unittest.TestCase):
    def test_owner_and_premium_accounts_are_not_skipped_without_saved_preferences(self):
        source = Path(worker.__file__).read_text(encoding="utf-8")
        self.assertIn("LEFT JOIN obsidian_member_paper_preferences p ON p.user_id=u.id", source)
        self.assertIn("lower(u.email)=lower(%s)", source)
        self.assertIn("ARRAY['initial','risky','scalp','snipe','flip','hold']::text[]", source)
        self.assertIn('strategy_slots = sum(len(set(["initial"] + list(row[2] or []))) for row in members)', source)
        self.assertIn('requested_strategy in ("hold", "mixed")', source)
        self.assertIn('primary_initial=(requested_strategy == "initial")', source)
        self.assertIn('INITIAL uses the live 2-of-3 majority', source)
        self.assertNotIn('OBSIDIAN_INITIAL_HIGH_FLIP_CALL', source)
        self.assertIn('flip_risk_meter_pct', source)
        self.assertNotIn('selected_strategy == "initial" and high_flip', source)
        self.assertIn("ARRAY[5,15,60,240]::integer[]", source)


    def test_scalp_does_not_relabel_high_flip_fallback_as_scalp(self):
        source = Path(worker.__file__).read_text(encoding="utf-8")
        start = source.index('elif requested_strategy == "scalp":')
        end = source.index('elif requested_strategy in ("risky", "flip", "hold"):', start)
        scalp_branch = source[start:end]
        self.assertIn("scalp_strategy_decision(asset, timeframe, conn)", scalp_branch)
        self.assertNotIn("high_flip_fallback_decision", scalp_branch)

    def test_scalp_and_flip_are_btc_only_while_snipe_covers_all_seven(self):
        source = Path(worker.__file__).read_text(encoding="utf-8")
        self.assertIn('if requested_strategy in ("scalp", "flip") and asset != "BTC":', source)
        self.assertIn('if requested_strategy in ("scalp", "flip") and not specialist_market_allowed(asset, timeframe):', source)
        self.assertIn('if closed and flip_evidence and specialist_market_allowed(asset, timeframe):', source)
        self.assertIn('if specialist_market_allowed(display_asset, display_tf)', source)
        self.assertIn('if asset not in MEMBER_ASSETS or timeframe not in (5, 15):', source)

    def test_snipe_market_gate_allows_all_seven_assets_on_fast_horizons(self):
        for asset in ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE"):
            self.assertTrue(worker.snipe_market_allowed(asset, 5))
            self.assertTrue(worker.snipe_market_allowed(asset, 15))
            self.assertFalse(worker.snipe_market_allowed(asset, 60))

    def test_member_scanner_honors_five_second_refresh_setting(self):
        source = Path(worker.__file__).read_text(encoding="utf-8")
        self.assertIn('SCAN_SECONDS = max(5, int(os.getenv("PRACTICE_SCAN_SECONDS", "5")))', source)

    def test_specialist_market_gate_allows_only_btc_five_and_fifteen(self):
        self.assertTrue(worker.specialist_market_allowed("BTC", 5))
        self.assertTrue(worker.specialist_market_allowed("btc", 15))
        for asset, timeframe in (
            ("ETH", 5), ("SOL", 15), ("BTC", 1), ("BTC", 60), ("BTC", 240),
        ):
            with self.subTest(asset=asset, timeframe=timeframe):
                self.assertFalse(worker.specialist_market_allowed(asset, timeframe))


class RunScopedLearningGateTests(unittest.TestCase):
    def test_learning_gate_only_reads_outcomes_from_the_active_run(self):
        class Cursor:
            def fetchall(self):
                return [("LOSS",)] * 10

        class Connection:
            def __init__(self):
                self.sql = None
                self.params = None

            def execute(self, sql, params):
                self.sql = sql
                self.params = params
                return Cursor()

        conn = Connection()
        allowed, sample, rate = worker.learned_pattern_gate(
            conn, "restored-run", "BTC", 5, "UP"
        )
        self.assertFalse(allowed)
        self.assertEqual(sample, 10)
        self.assertEqual(rate, 0.0)
        self.assertIn("WHERE run_id=%s AND asset=%s", conn.sql)
        self.assertEqual(conn.params, ("restored-run", "BTC", 5, "UP"))

    def test_worker_detects_terminated_database_session(self):
        self.assertTrue(worker._is_connection_closed_error(Exception("the connection is closed")))
        self.assertTrue(worker._is_connection_closed_error(Exception("server closed the connection unexpectedly")))
        self.assertFalse(worker._is_connection_closed_error(Exception("connection timeout expired")))


class LegacyMajorityHistoryTests(unittest.TestCase):
    def test_legacy_multi_brain_uses_asset_and_timeframe_majority_history(self):
        class Cursor:
            def fetchall(self):
                return []

        class Connection:
            def execute(self, *_args):
                return Cursor()

        broad_history = {
            "multi": {"wins": 765, "losses": 726, "flips": 438,
                      "sample": 1491, "win_rate": 51.3},
        }
        original_history = {
            "INITIAL_MAJORITY": {"wins": 30, "losses": 10, "sample": 40, "win_rate": 75.0},
        }
        with patch.object(worker, "_legacy_bot_history_stats", return_value=broad_history), \
             patch.object(worker, "_legacy_brain_vote_stats", return_value=original_history):
            result = worker.bot_brain_snapshot(Connection(), "BTC", 5)
        self.assertEqual(result["legacy_majority_history"]["basis"], "INITIAL_MAJORITY")
        self.assertEqual(result["historical_reliability"]["multi"]["win_rate"], 75.0)
        self.assertEqual(
            result["historical_reliability"]["multi"]["history_source"],
            "original_brain_vote_journal:INITIAL_MAJORITY",
        )

    def test_original_multi_signed_score_can_vote_with_strong_market_history(self):
        class Cursor:
            def fetchall(self):
                return [("multi", "DOWN", "DOWN", -2, 0, 36, 15)]

        class Connection:
            def execute(self, *_args):
                return Cursor()

        broad_history = {"multi": {"wins": 765, "losses": 726, "flips": 438,
                                   "sample": 1491, "win_rate": 51.3}}
        original_history = {
            "INITIAL_MAJORITY": {"wins": 30, "losses": 10, "sample": 40, "win_rate": 75.0},
        }
        with patch.object(worker, "_legacy_bot_history_stats", return_value=broad_history), \
             patch.object(worker, "_legacy_brain_vote_stats", return_value=original_history):
            result = worker.bot_brain_snapshot(Connection(), "BTC", 5)
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "DOWN")
        self.assertEqual(result["sources"][0]["source"], "multi")
        self.assertEqual(result["legacy_majority_history"]["win_rate"], 75.0)

    def test_legacy_multi_falls_back_to_majority_when_initial_sample_is_small(self):
        class Cursor:
            def fetchall(self):
                return []

        class Connection:
            def execute(self, *_args):
                return Cursor()

        original_history = {
            "INITIAL_MAJORITY": {"wins": 10, "losses": 0, "sample": 10, "win_rate": 100.0},
            "MAJORITY": {"wins": 32, "losses": 8, "sample": 40, "win_rate": 80.0},
        }
        with patch.object(worker, "_legacy_bot_history_stats", return_value={"multi": {}}), \
             patch.object(worker, "_legacy_brain_vote_stats", return_value=original_history):
            result = worker.bot_brain_snapshot(Connection(), "BNB", 5)
        self.assertEqual(result["legacy_majority_history"]["basis"], "MAJORITY")
        self.assertEqual(result["historical_reliability"]["multi"]["win_rate"], 80.0)


class InitialMajorityCallTests(unittest.TestCase):
    @patch.object(worker, "market_research_snapshot", return_value={"available": False})
    @patch.object(worker, "build_context_brain", return_value={
        "name": "SECONDARY VETO REVIEW", "available": True, "fresh": True,
        "side": "DOWN", "confidence": 84.0, "high_impact_news_risk": False,
        "reason": "Cross-venue sources oppose the primary direction",
    })
    @patch.object(worker, "bot_brain_snapshot", return_value={
        "available": True, "side": "DOWN", "conflict": True, "source_count": 2,
    })
    @patch.object(worker, "okx_flow_snapshot", return_value={"available": True, "direction": "DOWN"})
    @patch.object(worker, "challenge_brain", return_value={"available": True, "fresh": True, "decision": "DOWN"})
    @patch.object(worker, "chart_brain", return_value={
        "decision": "UP", "evidence_quality": 86.0, "checks": {"macd": "UP"},
        "observed_at": 1234567890,
    })
    @patch.object(worker, "market_brain", return_value={
        "symbol": "BTCUSDT", "price": 90000.0, "direction": "UP",
        "evidence_quality": 88.0, "suggested_stop_distance_pct": 0.3,
        "atr_pct": 0.2, "observed_at": "fresh",
    })
    def test_initial_keeps_two_of_three_majority_and_marks_secondary_veto_as_risk(
        self, *_mocks
    ):
        result = worker.three_brain_decision("BTC", 5, object(), primary_initial=True)
        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["brain_consensus"]["votes"], 2)
        self.assertEqual(result["brain_consensus"]["down_votes"], 1)
        self.assertEqual(result["risk_tier"], "HIGH_FLIP_RISK")
        self.assertGreaterEqual(result["flip_risk_meter_pct"], 60)
        self.assertTrue(result["secondary_veto"]["bot_conflict"])
        self.assertIn("not a probability", result["risk_reason"].lower())

    @patch.object(worker, "market_research_snapshot", return_value={"available": False})
    @patch.object(worker, "build_context_brain", return_value={
        "name": "SECONDARY VETO REVIEW", "available": False, "fresh": True,
        "side": None, "confidence": 0.0, "high_impact_news_risk": False,
        "reason": "No independent secondary direction",
    })
    @patch.object(worker, "bot_brain_snapshot", return_value={"available": False, "conflict": False})
    @patch.object(worker, "okx_flow_snapshot", return_value={"available": False})
    @patch.object(worker, "challenge_brain", return_value={"available": False, "fresh": False, "decision": "VETO"})
    @patch.object(worker, "chart_brain", return_value={
        "decision": "UP", "evidence_quality": 86.0, "checks": {"macd": "UP"},
        "observed_at": 1234567890,
    })
    @patch.object(worker, "market_brain", return_value={
        "symbol": "BTCUSDT", "price": 90000.0, "direction": "UP",
        "evidence_quality": 88.0, "suggested_stop_distance_pct": 0.3,
        "atr_pct": 0.2, "observed_at": "fresh",
    })
    def test_initial_calls_on_two_fresh_brains_when_secondary_abstains(self, *_mocks):
        result = worker.three_brain_decision("BTC", 5, object(), primary_initial=True)
        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["brain_consensus"]["votes"], 2)
        self.assertEqual(result["risk_tier"], "STANDARD")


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



class IndependentScalpStrategyTests(unittest.TestCase):
    def setUp(self):
        self.market = {
            "symbol": "BTCUSDT", "price": 90000.0, "direction": "UP",
            "evidence_quality": 86.0, "suggested_stop_distance_pct": 0.3,
            "atr_pct": 0.2,
        }
        self.chart = {
            "decision": "UP", "evidence_quality": 88.0,
            "checks": {"macd": "UP", "rsi": "UP", "ema_trend": "UP"},
        }

    @patch.object(worker, "market_research_snapshot", return_value={"available": False})
    @patch.object(worker, "build_context_brain", return_value={"high_impact_news_risk": False})
    @patch.object(worker, "bot_brain_snapshot", return_value={"available": False, "conflict": False})
    @patch.object(worker, "okx_flow_snapshot", return_value={"available": False})
    @patch.object(worker, "challenge_brain", return_value={"decision": "VETO"})
    @patch.object(worker, "chart_brain")
    @patch.object(worker, "market_brain")
    def test_scalp_qualifies_without_initial_three_brain_call(
        self, market_brain, chart_brain, *_mocks
    ):
        market_brain.return_value = self.market
        chart_brain.return_value = self.chart

        result = worker.scalp_strategy_decision("BTC", 5, object())

        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertFalse(result["snipe_candidate"])
        self.assertEqual(result["brain_consensus"]["votes"], 2)

    @patch.object(worker, "chart_brain")
    @patch.object(worker, "market_brain")
    def test_scalp_rejects_opposing_market_and_chart(self, market_brain, chart_brain):
        market_brain.return_value = self.market
        chart_brain.return_value = {**self.chart, "decision": "DOWN"}

        self.assertIsNone(worker.scalp_strategy_decision("BTC", 5))

    def test_market_quality_score_supports_confirmed_two_of_three_majority(self):
        self.assertGreaterEqual(worker.market_evidence_quality(2, 0, [0.7, 0.5, 0.0]), 85.0)
        self.assertEqual(worker.market_evidence_quality(1, 0, [1.0, 1.0, 1.0]), 0.0)


class HighFlipFallbackTests(unittest.TestCase):
    def _patch_fallback(self, market=None, chart=None):
        from unittest.mock import patch
        return [
            patch.object(worker, "market_brain", return_value=market),
            patch.object(worker, "chart_brain", return_value=chart),
            patch.object(worker, "fetch_json", return_value={"price": "90000"}),
            patch.object(worker, "challenge_brain", return_value={"decision": "VETO"}),
            patch.object(worker, "okx_flow_snapshot", return_value={"available": False}),
            patch.object(worker, "bot_brain_snapshot", return_value={"available": False, "conflict": False}),
            patch.object(worker, "market_research_snapshot", return_value={"available": False}),
            patch.object(worker, "build_context_brain", return_value={"high_impact_news_risk": False}),
        ]

    def test_one_brain_chart_alignment_creates_explicit_high_flip_call(self):
        chart = {"decision": "VETO", "evidence_quality": 80,
                 "checks": {"macd": "UP", "rsi": "UP", "ema_trend": "DOWN",
                            "vwap": None, "higher_timeframe_trend": "UP"}}
        patches = self._patch_fallback(chart=chart)
        for item in patches:
            item.start()
        try:
            result = worker.high_flip_fallback_decision("BTC", 5, object())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["risk_tier"], "HIGH_FLIP_RISK")
        self.assertEqual(result["brain_consensus"]["votes"], 1)
        self.assertLessEqual(result["evidence_score"], 64)
        self.assertGreaterEqual(result["flip_risk_meter_pct"], 60)
        self.assertLessEqual(result["flip_risk_meter_pct"], 85)
        self.assertIn("not a probability", result["risk_reason"])

    def test_initial_fallback_can_use_one_indicator_with_matching_higher_timeframe(self):
        chart = {"decision": "VETO", "evidence_quality": 62,
                 "checks": {"macd": "UP", "rsi": None, "ema_trend": None,
                            "vwap": None, "higher_timeframe_trend": "UP"}}
        patches = self._patch_fallback(chart=chart)
        for item in patches:
            item.start()
        try:
            result = worker.high_flip_fallback_decision("BTC", 5, object(), min_indicator_votes=1)
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["risk_tier"], "HIGH_FLIP_RISK")
        self.assertGreaterEqual(result["flip_risk_meter_pct"], 80)

    def test_fallback_rejects_opposing_market_evidence(self):
        chart = {"decision": "VETO", "evidence_quality": 80,
                 "checks": {"macd": "UP", "rsi": "UP", "ema_trend": "DOWN",
                            "vwap": None, "higher_timeframe_trend": "UP"}}
        market = {"direction": "DOWN", "price": 90000}
        patches = self._patch_fallback(market=market, chart=chart)
        for item in patches:
            item.start()
        try:
            result = worker.high_flip_fallback_decision("BTC", 5, object())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertIsNone(result)

    def test_fallback_allows_two_of_three_market_indicators_with_one_opposing_as_high_risk(self):
        chart = {"decision": "VETO", "evidence_quality": 62,
                 "checks": {"macd": "UP", "rsi": None, "ema_trend": None,
                            "vwap": None, "higher_timeframe_trend": "UP"}}
        market = {"direction": "UP", "price": 90000,
                  "indicator_checks": {"price_structure": "DOWN",
                                       "aggressor_flow": "UP",
                                       "book_pressure": "UP"}}
        patches = self._patch_fallback(market=market, chart=chart)
        for item in patches:
            item.start()
        try:
            result = worker.high_flip_fallback_decision("BTC", 5, object(), min_indicator_votes=1)
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertIsNotNone(result)
        self.assertEqual(result["direction"], "UP")
        self.assertEqual(result["risk_tier"], "HIGH_FLIP_RISK")
        self.assertGreaterEqual(result["flip_risk_meter_pct"], 80)

    def test_fallback_rejects_opposing_binance_indicator_even_if_market_abstains(self):
        chart = {"decision": "VETO", "evidence_quality": 80,
                 "checks": {"macd": "UP", "rsi": "UP", "ema_trend": "DOWN",
                            "vwap": None, "higher_timeframe_trend": "UP"}}
        market = {"direction": None, "price": 90000,
                  "indicator_checks": {"aggressor_flow": "DOWN", "book_pressure": None}}
        patches = self._patch_fallback(market=market, chart=chart)
        for item in patches:
            item.start()
        try:
            result = worker.high_flip_fallback_decision("BTC", 5, object())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertIsNone(result)

    def test_fallback_does_not_invent_direction_without_two_indicators(self):
        chart = {"decision": "VETO", "evidence_quality": 70,
                 "checks": {"macd": "UP", "rsi": "DOWN", "ema_trend": None,
                            "vwap": None, "higher_timeframe_trend": "UP"}}
        patches = self._patch_fallback(chart=chart)
        for item in patches:
            item.start()
        try:
            result = worker.high_flip_fallback_decision("BTC", 5, object())
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
