from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BillingCycleTests(unittest.TestCase):
    def test_checkout_keeps_plan_prices_and_uses_two_month_interval(self):
        source = (ROOT / "web" / "billing.py").read_text(encoding="utf-8")
        self.assertIn('"standard": {"amount": 1500', source)
        self.assertIn('"premium": {"amount": 2500', source)
        self.assertIn('"insane": {"amount": 3500', source)
        self.assertIn('"line_items[0][price_data][recurring][interval]": "month"', source)
        self.assertIn('"line_items[0][price_data][recurring][interval_count]": "2"', source)
        self.assertNotIn('"line_items[0][price_data][recurring][interval_count]": "1"', source)

    def test_public_and_owner_billing_status_expose_two_month_cycle(self):
        source = (ROOT / "web" / "billing.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(source.count('"interval_count": 2'), 2)
        self.assertGreaterEqual(source.count('"interval_label": "2 months"'), 2)

    def test_checkout_pricing_ui_states_two_month_period(self):
        source = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("$15 <small>/ 2 months</small>", source)
        self.assertIn("$25 <small>/ 2 months</small>", source)
        self.assertIn("$35 <small>/ 2 months</small>", source)
        self.assertNotIn("$15/month", source)
        self.assertNotIn("$25/month", source)
        self.assertNotIn("$35/month", source)


if __name__ == "__main__":
    unittest.main()
