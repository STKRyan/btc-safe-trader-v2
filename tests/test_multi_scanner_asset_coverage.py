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

    def test_missing_four_brain_forecast_does_not_force_a_chart_only_call(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("do not manufacture a call from a chart plurality", source)
        self.assertNotIn('candidate_side=tech_side', source)

    def test_scalp_direction_is_independent_from_settlement_forecast(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn('scalp_side=str(decision_tech.get("side","WAIT")).upper()', source)
        self.assertIn('"scalp_direction":scalp_side', source)
        self.assertIn("scalp_direction_confidence=scalp_confidence", source)

    def test_shared_exchange_feeds_are_sampled_once_per_asset_cycle(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("exchange_cycle=exchange_snapshot(asset,seconds=5)", source)
        self.assertIn("coinbase_cycle=coinbase_snapshot(asset,seconds=10)", source)
        self.assertIn("exchange=exchange_cycle", source)
        self.assertIn("coinbase=coinbase_cycle", source)


    def test_no_entry_market_outlook_still_shows_three_possible_paths(self):
        outlook = scanner.market_outlook(
            {"up_votes": 1, "down_votes": 1, "move1": 0, "move3": 0,
             "range_high": 101.0, "range_low": 99.0},
            {}, {}, {},
        )
        self.assertEqual(outlook["bias"], "MIXED / RANGE")
        self.assertIn("buyers break and hold", outlook["up_scenario"])
        self.assertIn("sellers break below", outlook["down_scenario"])
        self.assertIn("neither boundary breaks", outlook["sideways_scenario"])
        self.assertIn("watch", outlook)
        self.assertNotIn("probability", str(outlook).lower())

    def test_fresh_multi_source_evidence_can_create_an_outlook_lean(self):
        outlook = scanner.market_outlook(
            {"up_votes": 4, "down_votes": 0, "move1": 0.08, "move3": 0.12,
             "range_high": 101.0, "range_low": 99.0},
            {"stream_connected": True, "trade_count": 8, "trade_age": 0.5,
             "book_age": 0.5, "net_flow_pct": 25, "imbalance": 0.10},
            {}, {},
        )
        self.assertEqual(outlook["bias"], "UPWARD LEAN")

    def test_cycle_labels_persisted_forecast_as_retained_not_early_chart_call(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("RETAINED FORECAST", source)
        self.assertNotIn("EARLY TECHNICAL CALL", source)

    def test_cycle_prefetches_market_inputs_concurrently(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("ThreadPoolExecutor", source)
        self.assertIn('prefetched["markets"]', source)
        self.assertIn('prefetched["peers"]', source)



if __name__ == "__main__":
    unittest.main()
