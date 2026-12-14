import unittest

from web.notification_policy import classify_notification, signal_notification_event


class NotificationPolicyTests(unittest.TestCase):
    def test_risk_hold_call_and_exit_use_same_high_priority_alert_pipeline(self):
        call = classify_notification({
            "event_type": "RISK_HOLD_CALL", "asset": "BTC", "strategy": "SNIPE",
            "action": "RISK HOLD", "confirmed": True,
            "evidence_fingerprint": "risk-hold-entry-1",
            "entry": 90000, "target": 91800, "stop": 88700,
        })
        exit_alert = classify_notification({
            "event_type": "RISK_HOLD_EXIT", "asset": "BTC", "strategy": "SNIPE",
            "action": "EXIT", "confirmed": True,
            "evidence_fingerprint": "risk-hold-exit-1",
        })
        self.assertEqual(call["importance"], "high")
        self.assertEqual(call["sound_profile"], "strong")
        self.assertEqual(exit_alert["importance"], "critical")
        self.assertEqual(exit_alert["sound_profile"], "urgent")

    def test_confirmed_buy_entry_is_high_priority(self):
        result = classify_notification({
            "event_type": "BUY_CONFIRMATION", "asset": "BTC", "action": "BUY",
            "confirmed": True, "evidence_fingerprint": "book-42",
            "entry": 90000, "target": 90400, "stop": 89750,
        })
        self.assertEqual(result["importance"], "high")
        self.assertEqual(result["sound_profile"], "buy")
        self.assertEqual(result["entry"], 90000)

    def test_stop_exit_is_critical(self):
        result = classify_notification({
            "event_type": "STOP_HIT", "asset": "ETH", "action": "EXIT",
            "evidence_fingerprint": "stop-9",
        })
        self.assertEqual(result["importance"], "critical")
        self.assertEqual(result["sound_profile"], "urgent")

    def test_sweep_has_high_priority_and_keeps_market_type(self):
        result = classify_notification({
            "event_type": "BUY_SWEEP", "market_id": "BTC-USD",
            "market_type": "crypto", "evidence_fingerprint": "trades-1",
        })
        self.assertEqual(result["importance"], "high")
        self.assertEqual(result["market_type"], "crypto")

    def test_large_executed_buy_and_sell_have_distinct_sound_profiles(self):
        buy = classify_notification({
            "type": "spot_trade", "event_type": "LARGE_BUY", "symbol": "BTCUSDT",
            "side": "BUY", "price": 90000, "quantity": 0.2,
            "evidence_fingerprint": "btc-buy-1",
        })
        sell = classify_notification({
            "type": "spot_trade", "event_type": "LARGE_SELL", "symbol": "BTCUSDT",
            "side": "SELL", "price": 90000, "quantity": 0.2,
            "evidence_fingerprint": "btc-sell-1",
        })
        self.assertEqual(buy["importance"], "high")
        self.assertEqual(buy["sound_profile"], "buy")
        self.assertEqual(sell["importance"], "high")
        self.assertEqual(sell["sound_profile"], "sell")


    def test_whale_battle_and_rug_pull_risk_are_separate_alert_types(self):
        battle = classify_notification({
            "type": "market_event", "event_type": "WHALE_BATTLE",
            "asset": "BTC", "source_event_id": "btc-whale-battle-1",
            "title": "BTC · WHALE BATTLE", "reason": "Large executed buys and sells are competing.",
        })
        rug = classify_notification({
            "type": "market_event", "event_type": "RUG_PULL_RISK",
            "asset": "SOL", "source_event_id": "sol-rug-risk-1",
            "title": "SOL · POTENTIAL RUG-PULL RISK",
            "reason": "Bid depth collapsed while price and sell flow moved down.",
        })
        self.assertEqual(battle["event_type"], "WHALE_BATTLE")
        self.assertEqual(rug["event_type"], "RUG_PULL_RISK")
        self.assertNotEqual(battle["event_type"], rug["event_type"])

    def test_sports_pick_uses_same_notification_contract(self):
        result = classify_notification({
            "event_type": "ENTRY_CONFIRMATION", "market_id": "game-123",
            "market_type": "sports", "strategy": "moneyline",
            "action": "BUY", "entry_confirmed": True,
            "evidence_fingerprint": "odds-17", "odds": "+120",
        })
        self.assertEqual(result["market_type"], "sports")
        self.assertEqual(result["odds"], "+120")

    def test_no_notification_for_routine_or_unconfirmed_action_change(self):
        self.assertIsNone(classify_notification({
            "type": "signal_update", "asset": "BTC", "action": "BUY",
            "confirmed": False, "evidence_fingerprint": "same",
        }, {"action": "WAIT"}))

    def test_no_notification_without_evidence_identity(self):
        self.assertIsNone(classify_notification({
            "event_type": "BUY_CONFIRMATION", "action": "BUY", "confirmed": True,
        }))

    def test_confirmed_signal_can_use_stable_evidence_snapshot_without_random_id(self):
        event = {
            "type": "signal_update", "asset": "BTC", "timeframe": 5,
            "strategy": "primary", "action": "BUY", "signal_confirmed": True,
            "signal_confidence": 72, "entry": 90000,
        }
        first = classify_notification(event)
        second = classify_notification(dict(event, received_ts=9999999999))
        self.assertIsNotNone(first)
        self.assertEqual(first["id"], second["id"])

    def test_parlays_stay_quiet_except_major_leg_or_news_events(self):
        routine = {
            "event_type": "BUY_CONFIRMATION", "market_id": "game-123",
            "strategy": "sports_parlay", "action": "BUY", "confirmed": True,
            "evidence_fingerprint": "routine-1",
        }
        self.assertIsNone(classify_notification(routine))
        major = dict(routine, event_type="PARLAY_LEG_INVALID", evidence_fingerprint="injury-2")
        self.assertEqual(classify_notification(major)["importance"], "high")

    def test_protection_retest_and_flip_alerts_are_high_priority(self):
        for event_type in ("PROTECT_PROFIT", "RETEST_FAILED", "FLIP_WARNING"):
            with self.subTest(event_type=event_type):
                result = classify_notification({
                    "event_type": event_type, "asset": "ETH",
                    "timeframe": 15, "reason": "Market structure weakened.",
                })
                self.assertIsNotNone(result)
                self.assertEqual(result["importance"], "high")

    def test_hold_and_retest_confirmation_are_soft_market_alerts(self):
        for event_type in ("HOLD_CONFIRMATION", "STAY_IN_CONFIRMATION", "RETEST_CONFIRMED"):
            with self.subTest(event_type=event_type):
                result = classify_notification({
                    "event_type": event_type, "asset": "BTC",
                    "timeframe": 5, "reason": "Trend remains supported.",
                })
                self.assertIsNotNone(result)
                self.assertEqual(result["importance"], "standard")

    def test_duplicate_event_has_stable_id(self):
        event = {"event_type": "SELL_CONFIRMATION", "asset": "SOL",
                 "action": "SELL", "confirmed": True,
                 "evidence_fingerprint": "snapshot-88"}
        self.assertEqual(classify_notification(event)["id"], classify_notification(event)["id"])


    def test_initial_four_brain_call_alerts_on_new_three_of_four_consensus(self):
        event = {
            "type": "signal_update", "asset": "BTC", "timeframe": 5,
            "initial_call": "UP", "initial_votes": 3, "side": "UP",
            "signal_confidence": 76, "contract_id": "btc-5m",
        }
        alert = signal_notification_event(event, {"initial_call": "WAIT"})
        self.assertEqual(alert["event_type"], "BUY_CONFIRMATION")
        self.assertEqual(alert["action"], "BUY")
        self.assertEqual(classify_notification(alert)["importance"], "high")
        self.assertIsNone(signal_notification_event(event, {"initial_call": "UP", "initial_votes": 3}))

    def test_initial_call_alerts_when_same_side_reaches_three_vote_threshold(self):
        event = {
            "type": "signal_update", "asset": "SOL", "timeframe": 5,
            "initial_call": "DOWN", "initial_votes": 3, "side": "DOWN",
            "signal_confidence": 73, "contract_id": "sol-5m",
        }
        alert = signal_notification_event(event, {
            "initial_call": "DOWN", "initial_votes": 2, "side": "DOWN",
        })
        self.assertEqual(alert["event_type"], "SELL_CONFIRMATION")

    def test_later_forecast_direction_change_is_a_flip_warning(self):
        event = {
            "type": "signal_update", "asset": "ETH", "timeframe": 15,
            "initial_call": "UP", "initial_votes": 3, "side": "DOWN",
            "signal_confidence": 74, "contract_id": "eth-15m",
        }
        alert = signal_notification_event(event, {
            "initial_call": "UP", "initial_votes": 3, "side": "UP",
        })
        self.assertEqual(alert["event_type"], "FLIP_WARNING")
        self.assertEqual(alert["action"], "CAUTION")

    def test_snipe_confirmation_alert_fires_only_on_transition(self):
        event = {
            "type": "signal_update", "asset": "BTC", "timeframe": 5,
            "contract_id": "btc-5m", "side": "UP", "snipe_confirmed": True,
        }
        alert_event = signal_notification_event(event, {"snipe_confirmed": False})
        self.assertEqual(alert_event["event_type"], "SNIPE_CONFIRMED")
        self.assertEqual(classify_notification(alert_event)["importance"], "high")
        self.assertIsNone(signal_notification_event(event, {"snipe_confirmed": True}))
        selected = dict(event, snipe_confirmed=False, snipe_selected_side="UP", snipe_selected_status="CONFIRMED")
        selected_alert = signal_notification_event(selected, {"snipe_selected_side": "UP", "snipe_selected_status": "BUILDING"})
        self.assertEqual(selected_alert["event_type"], "SNIPE_CONFIRMED")
        self.assertIsNone(signal_notification_event(selected, {"snipe_selected_side": "UP", "snipe_selected_status": "CONFIRMED"}))

    def test_scalp_candidate_alert_fires_once_with_a_confirmed_opportunity_ding(self):
        event = {
            "type": "signal_update", "asset": "ETH", "timeframe": 15,
            "contract_id": "eth-15m", "side": "DOWN", "scalp_call_qualified": True,
        }
        alert_event = signal_notification_event(event, {"scalp_call_qualified": False})
        self.assertEqual(alert_event["event_type"], "SCALP_CANDIDATE")
        notification = classify_notification(alert_event)
        self.assertEqual(notification["importance"], "high")
        self.assertEqual(notification["sound_profile"], "strong")
        self.assertIsNone(signal_notification_event(event, {"scalp_call_qualified": True}))

    def test_position_protection_and_exit_changes_create_risk_alerts(self):
        cases = (
            ("FAST PROTECTIVE EXIT · HARD STOP", "STOP_HIT"),
            ("PROTECT OPEN PROFIT · MARKET TURNING", "PROTECT_PROFIT"),
            ("TARGET EXIT · PROFIT CAP", "TARGET_HIT"),
            ("FAST SIGNAL INVALIDATION EXIT", "RISK_EXIT"),
        )
        for position_action, expected in cases:
            with self.subTest(position_action=position_action):
                event = {"type": "signal_update", "asset": "SOL", "timeframe": 5,
                         "contract_id": "sol-5m", "position_action": position_action}
                prior = {"position_action": "HOLD"}
                alert_event = signal_notification_event(event, prior)
                self.assertEqual(alert_event["event_type"], expected)
                self.assertIsNotNone(classify_notification(alert_event))


    def test_strategy_setup_is_informational_and_uses_a_quiet_ding(self):
        result = classify_notification({
            "event_type": "STRATEGY_SETUP", "asset": "BTC",
            "strategy": "SCALP", "action": "CAUTION",
            "reason": "Waiting for fresh order-book confirmation.",
            "evidence_fingerprint": "btc-scalp-setup-1",
        })
        self.assertEqual(result["importance"], "standard")
        self.assertEqual(result["sound_profile"], "soft")

    def test_low_priority_updates_are_silent(self):
        result = classify_notification({
            "event_type": "HOLD_CONFIRMATION", "asset": "BTC",
            "timeframe": 5, "reason": "Trend remains supported.",
        })
        self.assertEqual(result["importance"], "standard")
        self.assertEqual(result["sound_profile"], "silent")

    def test_strategy_entry_and_exit_alert_types_are_supported(self):
        for event_type, importance in (
            ("SCALP_CANDIDATE", "high"),
            ("SNIPE_CONFIRMED", "high"),
            ("MAJOR_REVERSAL", "high"),
            ("HOLD_CONFIRMATION", "standard"),
            ("PROTECT_PROFIT", "high"),
            ("RISK_EXIT", "critical"),
            ("TARGET_HIT", "high"),
            ("STOP_HIT", "critical"),
        ):
            with self.subTest(event_type=event_type):
                result = classify_notification({
                    "event_type": event_type, "asset": "BTC",
                    "strategy": "SCALP", "action": "EXIT" if event_type in {"RISK_EXIT", "STOP_HIT"} else "BUY",
                    "entry": 90000, "target": 90400, "stop": 89750,
                    "evidence_fingerprint": "test-" + event_type,
                })
                self.assertEqual(result["importance"], importance)


if __name__ == "__main__":
    unittest.main()
