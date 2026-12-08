import unittest
from pathlib import Path


class WebPushSchemaMigrationTests(unittest.TestCase):
    def test_repair_migration_adds_columns_used_by_push_handlers(self):
        sql = Path("migrations/027_web_push_subscription_schema_repair.sql").read_text(encoding="utf-8")
        self.assertIn("ADD COLUMN IF NOT EXISTS session_token_hash", sql)
        self.assertIn("ADD COLUMN IF NOT EXISTS created_at", sql)
        self.assertIn("ADD COLUMN IF NOT EXISTS updated_at", sql)
        self.assertIn("ON jarvis_web_push_subscriptions(user_id)", sql)


if __name__ == "__main__":
    unittest.main()
