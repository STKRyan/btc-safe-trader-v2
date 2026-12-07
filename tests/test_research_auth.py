import os
import unittest
from unittest.mock import patch

from research_auth import (
    RESEARCH_HEADER,
    internal_research_authorized,
    internal_research_headers,
)


class InternalResearchAuthTests(unittest.TestCase):
    def test_only_exact_research_route_accepts_internal_token(self):
        with patch.dict(os.environ, {"OBSIDIAN_RESEARCH_TOKEN": "test-secret"}):
            self.assertTrue(internal_research_authorized(
                "/api/v1/market/research", "test-secret"
            ))
            self.assertTrue(internal_research_authorized(
                "/api/v1/jarvis/initial-call", "test-secret"
            ))
            self.assertTrue(internal_research_authorized(
                "/api/v1/jarvis/worker-notification", "test-secret"
            ))
            self.assertTrue(internal_research_authorized(
                "/api/v1/jarvis/worker-strategy-update", "test-secret"
            ))
            self.assertTrue(internal_research_authorized(
                "/api/v1/jarvis/worker-strategy-update/", "test-secret"
            ))
            self.assertFalse(internal_research_authorized(
                "/api/v1/parlays/games", "test-secret"
            ))
            self.assertFalse(internal_research_authorized(
                "/api/v1/market/research", "wrong-secret"
            ))

    def test_worker_header_is_private_and_omitted_without_token(self):
        with patch.dict(os.environ, {"OBSIDIAN_RESEARCH_TOKEN": "test-secret"}):
            self.assertEqual(
                internal_research_headers(),
                {RESEARCH_HEADER: "test-secret"},
            )
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(internal_research_headers(), {})


if __name__ == "__main__":
    unittest.main()
