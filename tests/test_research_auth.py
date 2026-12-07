import hashlib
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

    def test_worker_fingerprint_allowlist_accepts_only_full_sha256_on_internal_routes(self):
        digest = hashlib.sha256(b"worker-secret").hexdigest()
        with patch.dict(os.environ, {
            "JARVIS_WORKER_SHARED_TOKEN": "web-secret",
            "OBSIDIAN_WORKER_TOKEN_SHA256_ALLOWLIST": digest,
        }, clear=True):
            self.assertTrue(internal_research_authorized(
                "/api/v1/jarvis/initial-call", "worker-secret"
            ))
            self.assertFalse(internal_research_authorized(
                "/api/v1/parlays/games", "worker-secret"
            ))
            self.assertFalse(internal_research_authorized(
                "/api/v1/jarvis/initial-call", "wrong-secret"
            ))

    def test_normal_member_routes_do_not_emit_worker_auth_denial_noise(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"JARVIS_WORKER_SHARED_TOKEN": "web-secret"}, clear=True):
            with patch("builtins.print") as logger:
                self.assertFalse(internal_research_authorized(
                    "/api/v1/paper/dashboard", ""
                ))
                logger.assert_not_called()

    def test_root_and_web_auth_modules_stay_identical(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / "research_auth.py"
        web = Path(__file__).resolve().parents[1] / "web" / "research_auth.py"
        self.assertEqual(root.read_text(encoding="utf-8"), web.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
