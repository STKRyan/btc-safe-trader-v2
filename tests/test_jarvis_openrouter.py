import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import jarvis_openrouter as router


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class OpenRouterTests(unittest.TestCase):
    def setUp(self):
        router._cache.clear()
        router._daily_date = None
        router._daily_count = 0

    def test_missing_key_disables_review_without_network(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(router, "urlopen") as call:
            result = router.review_market_context({"ok": True, "asset": "BTC"})
        self.assertFalse(result["available"])
        call.assert_not_called()

    def test_review_is_advisory_and_uses_free_router(self):
        response = {"choices": [{"message": {"content": json.dumps({
            "summary": "Mixed public context",
            "concerns": ["Headline is not independently verified"],
            "missing_data": ["Funding data"],
            "disagreement": "No directional conclusion",
            "no_trade_warning": True,
            "direction": "UP"
        })}}]}
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-secret"}, clear=True), patch.object(
            router, "urlopen", return_value=FakeResponse(response)
        ) as call:
            result = router.review_market_context({
                "ok": True, "asset": "BTC",
                "market": {"last_price": "100"},
                "articles": [{"title": "Test headline"}],
            })
        self.assertTrue(result["available"])
        self.assertTrue(result["advisory_only"])
        self.assertNotIn("direction", result)
        request = call.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["model"], "openrouter/free")

    def test_result_is_cached_per_asset(self):
        response = {"choices": [{"message": {"content": json.dumps({
            "summary": "Cached", "concerns": [], "missing_data": [],
            "disagreement": "", "no_trade_warning": False
        })}}]}
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-secret"}, clear=True), patch.object(
            router, "urlopen", return_value=FakeResponse(response)
        ) as call:
            router.review_market_context({"ok": True, "asset": "ETH"})
            cached = router.review_market_context({"ok": True, "asset": "ETH"})
        self.assertTrue(cached["cached"])
        self.assertEqual(call.call_count, 1)

    def test_daily_budget_blocks_extra_calls(self):
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-secret"}, clear=True), patch.object(
            router, "urlopen"
        ) as call:
            router._daily_date = datetime.now(timezone.utc).date()
            router._daily_count = router.MAX_DAILY_REQUESTS
            result = router.review_market_context({"ok": True, "asset": "SOL"})
        self.assertFalse(result["available"])
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
