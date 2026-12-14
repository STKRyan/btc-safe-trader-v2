import unittest
from unittest.mock import Mock

from jarvis_signal_bridge import build_signal, publish_confirmed_signal, _LAST_SENT


class JarvisSignalBridgeTests(unittest.TestCase):
    def setUp(self):
        _LAST_SENT.clear()

    def good_payload(self):
        return build_signal(
            asset="BTC", timeframe=5, side="UP", confidence=82,
            entry=0.51, market_id="market-123", market_slug="btc-updown-5m",
            flip_risk=22, votes=4, depth_usd=2500, spread=0.01,
        )

    def test_builds_timestamped_paper_only_confirmed_signal(self):
        payload = self.good_payload()
        self.assertTrue(payload["confirmed"])
        self.assertEqual(payload["status"], "confirmed")
        self.assertTrue(payload["paper_only"])
        self.assertTrue(payload["timestamp"].endswith("+00:00"))
        self.assertEqual(payload["timeframe"], 5)

    def test_rejects_low_confidence_or_invalid_entry(self):
        args = dict(asset="BTC", timeframe=5, side="UP", confidence=64,
                    entry=0.51, market_id="m", market_slug="s",
                    flip_risk=20, votes=4, depth_usd=2000, spread=0.01)
        self.assertIsNone(build_signal(**args))
        args["confidence"] = 80
        args["entry"] = 1.2
        self.assertIsNone(build_signal(**args))

    def test_requires_three_votes_and_supported_timeframe(self):
        args = dict(asset="BTC", timeframe=5, side="UP", confidence=80,
                    entry=0.51, market_id="m", market_slug="s",
                    flip_risk=20, votes=2, depth_usd=2000, spread=0.01)
        self.assertIsNone(build_signal(**args))
        args["votes"] = 4
        args["timeframe"] = 10
        self.assertIsNone(build_signal(**args))

    def test_posts_with_bearer_token_and_deduplicates(self):
        payload = self.good_payload()
        sender = Mock()
        sender.return_value.raise_for_status.return_value = None
        self.assertTrue(publish_confirmed_signal(
            payload, url="https://jarvis.example/api/internal/signals",
            token="test-secret", post=sender,
        ))
        self.assertEqual(sender.call_args.kwargs["headers"]["Authorization"], "Bearer test-secret")
        self.assertFalse(publish_confirmed_signal(
            payload, url="https://jarvis.example/api/internal/signals",
            token="test-secret", post=sender,
        ))
        self.assertEqual(sender.call_count, 1)

    def test_signal_id_includes_asset(self):
        payload = build_signal(
            asset="ETH", timeframe=15, side="DOWN", confidence=80,
            entry=0.42, market_id="m2", market_slug="eth-updown-15m",
            flip_risk=30, votes=3, depth_usd=2000, spread=0.01,
        )
        self.assertTrue(payload["id"].startswith("eth:"))

    def test_rejects_stale_timestamp_and_non_paper_payload(self):
        payload = self.good_payload()
        payload["timestamp"] = "2000-01-01T00:00:00+00:00"
        sender = Mock()
        self.assertFalse(publish_confirmed_signal(
            payload, url="https://jarvis.example/api/internal/signals",
            token="test-secret", post=sender,
        ))
        payload = self.good_payload()
        payload["paper_only"] = False
        self.assertFalse(publish_confirmed_signal(
            payload, url="https://jarvis.example/api/internal/signals",
            token="test-secret", post=sender,
        ))
        sender.assert_not_called()

    def test_rejects_nonfinite_signal_fields(self):
        args = dict(asset="BTC", timeframe=5, side="UP", confidence=float("nan"),
                    entry=0.51, market_id="m", market_slug="s",
                    flip_risk=20, votes=4, depth_usd=2000, spread=0.01)
        self.assertIsNone(build_signal(**args))

    def test_rejects_non_https_destination(self):
        self.assertFalse(publish_confirmed_signal(
            self.good_payload(), url="http://jarvis.example/hook",
            token="test-secret", post=Mock(),
        ))


if __name__ == "__main__":
    unittest.main()
