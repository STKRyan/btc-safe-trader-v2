import unittest
from unittest.mock import Mock, patch
import jarvis_event_router as router

class JarvisRoutingTests(unittest.TestCase):
    def setUp(self):
        router._verified_at = 0.0
        router._verified = False

    def test_text_gif_embed_uses_only_verified_text_webhook(self):
        verify = Mock()
        verify.json.return_value = {"channel_id": "1581837119977033810"}
        verify.raise_for_status.return_value = None
        sent = Mock()
        sent.raise_for_status.return_value = None
        payload = {"embeds": [{"title": "Jarvis GIF alert",
                               "image": {"url": "https://cdn.example.test/signal.gif"}}]}
        with patch.object(router, "WEBHOOK_URL", "https://discord.com/api/webhooks/test/secret"), \
             patch.object(router._session, "get", return_value=verify), \
             patch.object(router._session, "post", return_value=sent) as post, \
             patch.object(router._session, "patch") as patch_request:
            self.assertTrue(router.send_jarvis_webhook_alert(payload))
            post.assert_called_once()
            self.assertEqual(post.call_args.kwargs["json"], payload)
            patch_request.assert_not_called()

    def test_text_webhook_wrong_channel_fails_closed(self):
        verify = Mock()
        verify.json.return_value = {"channel_id": "999999999999"}
        verify.raise_for_status.return_value = None
        with patch.object(router, "WEBHOOK_URL", "https://discord.com/api/webhooks/test/secret"), \
             patch.object(router._session, "get", return_value=verify), \
             patch.object(router._session, "post") as post:
            self.assertFalse(router.send_jarvis_webhook_alert({"content": "test"}))
            post.assert_not_called()

    def test_voice_announcement_uses_separate_http_endpoint(self):
        response = Mock()
        response.raise_for_status.return_value = None
        with patch.object(router, "VOICE_URL", "https://voice.example.test"), \
             patch.object(router, "VOICE_TOKEN", "unit-test-token"), \
             patch.object(router._session, "post", return_value=response) as post:
            self.assertTrue(router.publish_jarvis_voice_announcement(
                "BTC take profit target hit", event_id="paper-event-42"))
            args, kwargs = post.call_args
            self.assertEqual(args[0], "https://voice.example.test/announce")
            self.assertEqual(kwargs["json"]["voice_channel_id"], "1575642619349041244")
            self.assertEqual(kwargs["json"]["category"], "TAKE_PROFIT")
            self.assertNotIn("discord.com/api/webhooks", args[0])

    def test_important_event_categories(self):
        cases = {
            "BTC BUY PAPER UP": "NEW_CALL",
            "confirmed flip to DOWN": "CONFIRMED_FLIP",
            "STRONG CONFIRMED REVERSAL": "CONFIRMED_FLIP",
            "TAKE PROFIT target hit": "TAKE_PROFIT",
            "BTC PROFIT TARGET +10%": "TAKE_PROFIT",
            "STOP LOSS protection": "STOP_LOSS_PROTECTION",
            "SCALP STOP exit": "STOP_LOSS_PROTECTION",
            "WHALE BUY detected": "WHALE_EVENT",
            "LIQUIDITY SWEEP detected": "MARKET_CHANGE",
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(router._voice_category(message), expected)

if __name__ == "__main__":
    unittest.main()
