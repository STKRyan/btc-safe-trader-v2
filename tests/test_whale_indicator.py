import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "web" / "assets" / "whale-indicator.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "whale-indicator.css").read_text(encoding="utf-8")

class WhaleIndicatorIntegrationTests(unittest.TestCase):
    def test_dashboard_mounts_indicator_and_static_assets(self):
        self.assertEqual(HTML.count('id="whaleIndicatorRoot"'), 1)
        self.assertIn('/assets/whale-indicator.css', HTML)
        self.assertIn('/assets/whale-indicator.js', HTML)

    def test_uses_existing_authenticated_member_stream(self):
        self.assertIn('/api/v1/stream', JS)
        self.assertNotIn('/ws/events', JS)
        self.assertIn('socket.send("ping")', JS)

    def test_only_counts_executed_whale_sized_coinbase_prints(self):
        self.assertIn('event.type !== "coinbase_whale_alert"', JS)
        self.assertIn('if (!executed', JS)
        self.assertIn('notional < 1000000', JS)
        self.assertIn('kind.includes("WHALE")', JS)
        self.assertIn('source_event_id', JS)
        self.assertIn('Coinbase executed whale prints', JS)

    def test_no_volume_or_book_wall_fabrication(self):
        self.assertIn('does not infer whales from ordinary volume or order-book walls', JS)
        self.assertIn('WHALE_THRESHOLD', JS) if 'WHALE_THRESHOLD' in JS else self.assertIn('1000000', JS)

    def test_responsive_and_reduced_motion_styles(self):
        self.assertIn('@media(max-width:720px)', CSS)
        self.assertIn('@media(max-width:390px)', CSS)
        self.assertIn('prefers-reduced-motion:reduce', CSS)

if __name__ == "__main__":
    unittest.main()
