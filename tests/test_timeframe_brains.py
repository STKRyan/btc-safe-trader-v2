import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://localhost/jarvis_test")
import obsidian_practice_worker as worker
import obsidian_signal_brains as brains


def candles(direction, base):
    rows = []
    for index in range(100):
        move = index * 0.3 + 0.003 * index * index
        close = base + move if direction == "UP" else base - move
        open_price = close - 0.1 if direction == "UP" else close + 0.1
        rows.append([
            index * 300000, str(open_price), str(close + 0.2),
            str(close - 0.2), str(close), "100", (index + 1) * 300000 - 1,
        ])
    return rows


class TimeframeBrainTests(unittest.TestCase):
    def test_five_minute_call_abstains_when_fifteen_minute_context_opposes(self):
        five = candles("DOWN", 200)
        fifteen = candles("UP", 100)

        def fake_get(_url, params):
            return five if params["interval"] == "5m" else fifteen

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 5)

        self.assertEqual(result["timeframe_minutes"], 5)
        self.assertEqual(result["decision"], "VETO")

    def test_fifteen_minute_primary_call_is_not_flipped_by_short_term_context(self):
        five = candles("DOWN", 200)
        fifteen = candles("UP", 100)

        def fake_get(_url, params):
            return five if params["interval"] == "5m" else fifteen

        with patch.object(brains, "_get", side_effect=fake_get):
            result = brains.chart_brain("BTC", 15)

        self.assertEqual(result["timeframe_minutes"], 15)
        self.assertEqual(result["decision"], "UP")


    def test_practice_positions_are_locked_per_asset_and_timeframe(self):
        class Cursor:
            def fetchone(self):
                return None
        class Conn:
            def execute(self, sql, params):
                self.sql, self.params = sql, params
                return Cursor()
        conn = Conn()
        worker.has_open_practice_call(conn, "run-1", "BTC", 15)
        self.assertIn("timeframe_minutes=%s", conn.sql)
        self.assertEqual(conn.params, ("run-1", "BTC", 15))
        worker.latest_practice_exit(conn, "run-1", "BTC", 5)
        self.assertIn("timeframe_minutes=%s", conn.sql)
        self.assertEqual(conn.params, ("run-1", "BTC", 5))

    def test_fifteen_minute_candidate_wins_near_tie_but_five_minute_remains_active(self):
        five = {"timeframe": 5, "risk_adjusted_score": 80, "brain_votes": 3}
        fifteen = {"timeframe": 15, "risk_adjusted_score": 79, "brain_votes": 2}
        self.assertIs(worker.select_best_horizon_candidate([five, fifteen]), fifteen)
        stronger_five = {"timeframe": 5, "risk_adjusted_score": 84, "brain_votes": 3}
        self.assertIs(worker.select_best_horizon_candidate([stronger_five, fifteen]), stronger_five)

    def test_distinct_existing_bots_are_combined_once_per_source(self):
        rows = [
            ({"asset": "BTC", "timeframe": "15m", "source": "btc-bot", "side": "UP", "strength": 82}, 2),
            ({"asset": "BTC", "timeframe": 15, "source": "btc-bot", "side": "DOWN", "strength": 90}, 4),
            ({"asset": "BTC", "timeframe": 15, "source": "crypto-radar", "side": "UP", "strength": 76}, 5),
            ({"asset": "BTC", "timeframe": 15, "source": "gold-radar", "side": "DOWN", "strength": 91}, 6),
        ]
        result = brains.adjudicate_bot_signals(rows, 15)
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "UP")
        self.assertEqual(result["source_count"], 3)
        self.assertEqual(result["support_count"], 2)

    def test_conflicting_bot_sources_create_a_veto(self):
        rows = [
            ({"timeframe": 5, "source": "btc-bot", "side": "UP", "strength": 80}, 1),
            ({"timeframe": 5, "source": "crypto-radar", "side": "DOWN", "strength": 85}, 2),
        ]
        result = brains.adjudicate_bot_signals(rows, 5)
        self.assertTrue(result["conflict"])
        self.assertIsNone(result["side"])

    def test_stale_bot_signal_is_ignored(self):
        rows = [
            ({"timeframe": 5, "source": "btc-bot", "side": "UP", "strength": 90}, 120),
        ]
        result = brains.adjudicate_bot_signals(rows, 5)
        self.assertFalse(result["available"])

    def test_external_bot_initial_call_is_prioritized_over_secondary_side(self):
        rows = [
            ({"timeframe": 15, "venue": "POLYMARKET", "initial_call": "UP",
              "side": "DOWN", "score": 74}, 1),
        ]
        result = brains.adjudicate_bot_signals(rows, 15)
        self.assertTrue(result["available"])
        self.assertEqual(result["side"], "UP")


    def test_initial_forecast_does_not_reverse_on_a_non_unanimous_majority(self):
        evidence = {
            "direction": "DOWN",
            "brain_consensus": {"votes": 2, "active_brains": 3},
            "evidence_score": 90,
            "flip_risk_meter_pct": 25,
            "secondary_veto": {},
        }
        self.assertFalse(worker.initial_reversal_is_confirmed("UP", evidence))

    def test_initial_forecast_reverses_only_after_unanimous_high_quality_confirmation(self):
        evidence = {
            "direction": "DOWN",
            "brain_consensus": {"votes": 3, "active_brains": 3},
            "evidence_score": 82,
            "flip_risk_meter_pct": 35,
            "secondary_veto": {},
        }
        self.assertTrue(worker.initial_reversal_is_confirmed("UP", evidence))

    def test_initial_forecast_reversal_stays_blocked_by_opposing_venue(self):
        evidence = {
            "direction": "DOWN",
            "brain_consensus": {"votes": 3, "active_brains": 3},
            "evidence_score": 92,
            "flip_risk_meter_pct": 20,
            "secondary_veto": {"opposing_venue": True},
        }
        self.assertFalse(worker.initial_reversal_is_confirmed("UP", evidence))


if __name__ == "__main__":
    unittest.main()
