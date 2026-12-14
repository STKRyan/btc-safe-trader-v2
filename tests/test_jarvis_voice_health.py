import json
import os
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "web"))
import app


class JarvisVoiceHealthTests(unittest.TestCase):
    def setUp(self):
        self.old_health = os.environ.pop("JARVIS_VOICE_HEALTH_URL", None)
        self.old_announce = os.environ.pop("JARVIS_VOICE_ANNOUNCEMENT_URL", None)

    def tearDown(self):
        for key, value in (
            ("JARVIS_VOICE_HEALTH_URL", self.old_health),
            ("JARVIS_VOICE_ANNOUNCEMENT_URL", self.old_announce),
        ):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_unconfigured_voice_service_is_nonfatal(self):
        self.assertEqual(app._jarvis_voice_health()["status"], "not_configured")

    def test_connected_voice_service_health(self):
        os.environ["JARVIS_VOICE_HEALTH_URL"] = "http://jarvis-voice:10000"
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "voice_channel_id": "1575642619349041244",
            "connected": True,
            "queue_depth": 2,
        }).encode()
        with patch.object(app, "urlopen", return_value=response):
            result = app._jarvis_voice_health()
        self.assertEqual(result["status"], "connected")
        self.assertTrue(result["connected"])
        self.assertEqual(result["queue_depth"], 2)

    def test_voice_failure_does_not_raise(self):
        os.environ["JARVIS_VOICE_HEALTH_URL"] = "http://jarvis-voice:10000"
        with patch.object(app, "urlopen", side_effect=TimeoutError):
            result = app._jarvis_voice_health()
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["connected"])

    def test_rejects_wrong_voice_channel(self):
        os.environ["JARVIS_VOICE_HEALTH_URL"] = "http://jarvis-voice:10000"
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({
            "voice_channel_id": "123",
            "connected": True,
        }).encode()
        with patch.object(app, "urlopen", return_value=response):
            result = app._jarvis_voice_health()
        self.assertEqual(result["status"], "channel_mismatch")
        self.assertFalse(result["connected"])


if __name__ == "__main__":
    unittest.main()
