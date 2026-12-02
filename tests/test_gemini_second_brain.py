import os
import unittest
from unittest.mock import patch

import gemini_second_brain as gemini


class GeminiSecondBrainTests(unittest.TestCase):
    def test_market_allowlist_drops_private_fields(self):
        packet = {
            "asset": "BTC", "timeframe_minutes": 5, "candidate_side": "UP",
            "candidate_confidence": 72, "api_key": "do-not-send",
            "email": "member@example.com", "account_id": "private",
        }
        safe = gemini.sanitize_market_packet(packet)
        self.assertEqual(safe["candidate_side"], "UP")
        self.assertNotIn("api_key", safe)
        self.assertNotIn("email", safe)
        self.assertNotIn("account_id", safe)

    def test_market_packet_rejects_invalid_direction_or_timeframe(self):
        with self.assertRaises(ValueError):
            gemini.sanitize_market_packet({"candidate_side": "LONG", "timeframe_minutes": 5})
        with self.assertRaises(ValueError):
            gemini.sanitize_market_packet({"candidate_side": "UP", "timeframe_minutes": 60})

    def test_code_diff_redacts_email_and_api_key(self):
        safe = gemini.sanitize_code_diff(
            "owner@example.com\\nGEMINI_API_KEY=AIza123456789012345678901234"
        )
        self.assertNotIn("owner@example.com", safe)
        self.assertNotIn("AIza123456789012345678901234", safe)
        self.assertIn("[REDACTED]", safe)

    def test_trade_review_fails_closed_when_disabled(self):
        with patch.dict(os.environ, {"GEMINI_SECOND_BRAIN_ENABLED": "false", "GEMINI_API_KEY": "x"}):
            result = gemini.review_trade_candidate({
                "asset": "BTC", "timeframe_minutes": 5, "candidate_side": "UP"
            })
        self.assertEqual(result["status"], "REVIEW")
        self.assertTrue(result["veto"])

    def test_code_review_does_not_call_api_when_disabled(self):
        with patch.dict(os.environ, {"GEMINI_SECOND_BRAIN_ENABLED": "false"}, clear=False):
            with patch.object(gemini, "_generate", side_effect=AssertionError("must not call")):
                result = gemini.review_code_diff("print('safe')")
        self.assertEqual(result["status"], "UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
