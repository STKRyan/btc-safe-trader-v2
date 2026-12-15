import os
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from run_market_history_backfill import start_market_history_backfill_if_enabled


class HistoryBackfillRunnerTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {"JARVIS_HISTORY_BACKFILL": ""}), patch(
            "run_market_history_backfill.threading.Thread"
        ) as thread:
            self.assertIsNone(start_market_history_backfill_if_enabled())
            thread.assert_not_called()

    def test_enabled_starts_a_daemon_thread(self):
        with patch.dict(os.environ, {"JARVIS_HISTORY_BACKFILL": "enabled"}), patch(
            "run_market_history_backfill.threading.Thread"
        ) as thread:
            fake = thread.return_value
            self.assertIs(start_market_history_backfill_if_enabled(), fake)
            thread.assert_called_once()
            self.assertTrue(thread.call_args.kwargs["daemon"])
            fake.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
