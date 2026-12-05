import unittest

from web.notification_policy import classify_notification


class NotificationPolicyTests(unittest.TestCase):
    def test_confirmed_buy_entry_is_high_priority(self):
        result = classify_notification({
            "event_type": "BUY_CONFIRMATION", "asset": "BTC", "action": "BUY",
            "confirmed": True, "evidence_fingerprint": "book-42",
            "entry": 90000, "target": 90400, "stop": 89750,
        })
        self.assertEqual(result["importance"], "high")
        self.assertEqual(result["sound_profile"], "strong")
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

    def test_duplicate_event_has_stable_id(self):
        event = {"event_type": "SELL_CONFIRMATION", "asset": "SOL",
                 "action": "SELL", "confirmed": True,
                 "evidence_fingerprint": "snapshot-88"}
        self.assertEqual(classify_notification(event)["id"], classify_notification(event)["id"])

    def test_whale_and_retest_events_are_audible_high_priority(self):
        for event_type in ("WHALE_BUY", "WHALE_SELL", "RETEST_CONFIRMED", "RETEST_FAILED"):
            with self.subTest(event_type=event_type):
                result = classify_notification({
                    "event_type": event_type, "asset": "BTC",
                    "evidence_fingerprint": event_type + "-evidence",
                })
                self.assertEqual(result["importance"], "high")
                self.assertEqual(result["sound_profile"], "strong")

    def test_rug_pull_and_trailing_stop_are_urgent(self):
        for event_type in ("RUG_PULL_RISK", "TRAILING_STOP_HIT", "SCALP_STOP_HIT"):
            with self.subTest(event_type=event_type):
                result = classify_notification({
                    "event_type": event_type, "asset": "ETH",
                    "evidence_fingerprint": event_type + "-evidence",
                })
                self.assertEqual(result["importance"], "critical")
                self.assertEqual(result["sound_profile"], "urgent")


if __name__ == "__main__":
    unittest.main()
