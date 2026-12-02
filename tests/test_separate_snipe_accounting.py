import json
import sqlite3
import unittest

from poly_multi_asset_bot import (
    all_snipe_stats,
    asset_paper_stats,
    paper_trade_stats,
)


class SeparateSnipeAccountingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""
            CREATE TABLE calls (
                id INTEGER PRIMARY KEY,
                market_id TEXT NOT NULL,
                slug TEXT NOT NULL DEFAULT '',
                asset TEXT NOT NULL,
                timeframe INTEGER NOT NULL,
                status TEXT NOT NULL,
                pnl REAL,
                features TEXT NOT NULL DEFAULT '{}',
                resolved_at TEXT
            )
        """)
        self.db.execute("CREATE TABLE bot_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        rows = [
            ("hold-win", "BTC", 5, 12.0, {"trade_mode": "HOLD"}),
            ("hold-loss", "BTC", 15, -5.0, {"trade_mode": "HOLD"}),
            ("scalp-win", "BTC", 5, 4.0, {"trade_mode": "SCALP"}),
            ("scalp-loss", "ETH", 5, -2.0, {"trade_mode": "SCALP"}),
        ]
        for index, (market_id, asset, timeframe, pnl, features) in enumerate(rows, 1):
            self.db.execute(
                "INSERT INTO calls(id,market_id,asset,timeframe,status,pnl,features,resolved_at) "
                "VALUES(?,?,?,?,'RESOLVED',?,?,?)",
                (index, market_id, asset, timeframe, pnl, json.dumps(features), f"2026-12-0{index}T00:00:00+00:00"),
            )

    def tearDown(self):
        self.db.close()

    def test_regular_win_rate_excludes_scalps(self):
        stats = paper_trade_stats(self.db)
        self.assertEqual((stats["wins"], stats["losses"], stats["sample"]), (1, 1, 2))
        self.assertEqual(stats["win_rate"], 50.0)

    def test_scalp_results_are_available_separately(self):
        stats = paper_trade_stats(self.db, mode="SCALP")
        self.assertEqual((stats["wins"], stats["losses"], stats["sample"]), (1, 1, 2))
        self.assertEqual(stats["win_rate"], 50.0)

    def test_global_and_per_asset_snipe_standings_use_only_scalps(self):
        global_stats = all_snipe_stats(self.db)
        btc_stats = asset_paper_stats(self.db, "BTC", snipe=True)
        self.assertEqual((global_stats["wins"], global_stats["losses"]), (1, 1))
        self.assertEqual((btc_stats["wins"], btc_stats["losses"]), (1, 0))
        self.assertEqual(btc_stats["sample"], 1)


if __name__ == "__main__":
    unittest.main()
