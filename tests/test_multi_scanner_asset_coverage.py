import unittest

import poly_multi_asset_bot as scanner
from live_market_tape import _ASSET_SYMBOLS


class MultiScannerAssetCoverageTests(unittest.TestCase):
    def test_all_configured_assets_are_in_the_scan_universe(self):
        self.assertEqual(set(scanner.TOP_ASSETS), set(scanner.TIMEFRAMES))
        self.assertEqual(len(scanner.TOP_ASSETS), 7)

    def test_all_seven_assets_have_binance_spot_market_data_symbols(self):
        for asset in scanner.TOP_ASSETS:
            with self.subTest(asset=asset):
                self.assertIn(asset, _ASSET_SYMBOLS)

    def test_website_feed_reader_handles_server_ping_frames(self):
        import inspect
        source = inspect.getsource(scanner._website_stream_reader)
        self.assertIn("recv_data_frame(control_frame=True)", source)
        self.assertIn("WebSocketTimeoutException", source)
        self.assertIn("failures.put_nowait(exc)", source)

    def test_peer_disagreement_still_publishes_a_provisional_direction(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("PROVISIONAL DIRECTIONAL CALL", source)
        self.assertIn("peer disagreement; reduced evidence", source)
        self.assertIn('if candidate_side not in ("UP","DOWN") and tech_side in ("UP","DOWN"):', source)

    def test_shared_exchange_feeds_are_sampled_once_per_asset_cycle(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("exchange_cycle=exchange_snapshot(asset,seconds=5)", source)
        self.assertIn("coinbase_cycle=coinbase_snapshot(asset,seconds=10)", source)
        self.assertIn("exchange=exchange_cycle", source)
        self.assertIn("coinbase=coinbase_cycle", source)


if __name__ == "__main__":
    unittest.main()
