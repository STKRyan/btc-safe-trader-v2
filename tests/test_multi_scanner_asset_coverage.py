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



    def test_recent_rest_book_snapshot_is_reused_but_live_stream_wins(self):
        from unittest.mock import patch
        with scanner._BOOK_STATS_CACHE_LOCK:
            scanner._BOOK_STATS_CACHE.clear()
        book = {
            "bids": [{"price": "0.40", "size": "100"}],
            "asks": [{"price": "0.42", "size": "100"}],
        }
        try:
            with patch.object(scanner, "streamed_book_stats", return_value=None), \
                 patch.object(scanner, "get", return_value=book) as get_book:
                first = scanner.book_stats("cache-test-token")
                second = scanner.book_stats("cache-test-token")
                self.assertEqual(get_book.call_count, 1)
                self.assertEqual(first["bid"], 0.40)
                self.assertGreaterEqual(second["snapshot_age_seconds"], 0)
            live = {"bid": 0.41, "ask": 0.42, "source": "websocket"}
            with patch.object(scanner, "streamed_book_stats", return_value=live), \
                 patch.object(scanner, "get") as get_book:
                self.assertEqual(scanner.book_stats("cache-test-token"), live)
                get_book.assert_not_called()
        finally:
            with scanner._BOOK_STATS_CACHE_LOCK:
                scanner._BOOK_STATS_CACHE.clear()

    def test_book_prefetch_deduplicates_tokens(self):
        from unittest.mock import patch
        with patch.object(scanner, "book_stats", side_effect=lambda token: {"token": token}) as book:
            scanner.prefetch_book_stats(["up-token", "down-token", "up-token"], max_workers=2)
        self.assertEqual(book.call_count, 2)
        self.assertEqual({call.args[0] for call in book.call_args_list}, {"up-token", "down-token"})

    def test_cycle_prefetches_outcome_books_before_market_evaluation(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("prefetch_book_stats(all_book_tokens,max_workers=14)", source)
        self.assertIn("register_live_tokens(all_book_tokens)", source)



    def test_membership_refresh_does_not_repeat_restricted_api_polls_without_a_change(self):
        from pathlib import Path
        html = Path("web/index.html").read_text(encoding="utf-8")
        self.assertIn("lastObsidianEntitlementSignature", html)
        self.assertIn("if(membershipChanged)window.dispatchEvent(new CustomEvent('obsidian-membership-ready'", html)
        self.assertIn("forceObsidianAccessRefresh=true;refreshObsidianMembership()", html)



    def test_cycle_reuses_prefetched_peer_context_in_open_and_entry_checks(self):
        import inspect
        cycle_source = inspect.getsource(scanner.cycle)
        brain_source = inspect.getsource(scanner.second_brain)
        self.assertIn("peer_context=peer_by_timeframe[tf]", cycle_source)
        self.assertIn("peer_context=candidate.get(\"peer_context\")", cycle_source)
        self.assertIn("if peer_context is None: peer_context=jarvis_peer_context(asset,tf)", brain_source)



    def test_rest_book_freshness_gate_never_treats_old_snapshot_as_entry_grade(self):
        self.assertTrue(scanner.book_stats_fresh({"source": "REST snapshot", "snapshot_age_seconds": 4.9}))
        self.assertFalse(scanner.book_stats_fresh({"source": "REST snapshot", "snapshot_age_seconds": 5.1}))
        self.assertTrue(scanner.book_stats_fresh({"source": "Polymarket WebSocket L2", "snapshot_age_seconds": 30}))
        self.assertFalse(scanner.book_stats_fresh(None))

    def test_maybe_enter_refuses_stale_order_book_before_any_trade_checks(self):
        from unittest.mock import patch
        market = {"id": "freshness-test", "slug": "btc-updown-5m-1"}
        with patch.object(scanner, "tokens", return_value={"UP": "up-token", "DOWN": "down-token"}), \
             patch.object(scanner, "register_live_tokens"), \
             patch.object(scanner, "book_stats", return_value={"bid": 0.4, "ask": 0.42}), \
             patch.object(scanner, "book_stats_fresh", return_value=False):
            result = scanner.maybe_enter(None, "BTC", 5, market, {"side": "UP"})
        self.assertIn("snapshot stale", result.lower())

    def test_settlement_market_fetch_deduplicates_and_runs_batch_helper(self):
        from unittest.mock import patch
        with patch.object(scanner, "get", side_effect=lambda url: {"id": url.rsplit("/", 1)[-1]}) as get_market:
            result = scanner.fetch_gamma_markets(["market-a", "market-b", "market-a"], max_workers=2)
        self.assertEqual(get_market.call_count, 2)
        self.assertEqual(set(result), {"market-a", "market-b"})

    def test_open_call_resolution_uses_concurrent_market_fetch_helper(self):
        import inspect
        source = inspect.getsource(scanner.resolve_calls)
        self.assertIn("fetch_gamma_markets", source)
        self.assertIn("max_workers=20", source)

    def test_scanner_startup_banner_lists_dynamic_assets_and_timeframes(self):
        import inspect
        source = inspect.getsource(scanner.main)
        self.assertIn("join(TOP_ASSETS)", source)
        self.assertIn("TIMEFRAMES.values()", source)
        self.assertIn("str(tf)+'m'", source)



    def test_forecast_resolution_uses_concurrent_market_fetch(self):
        import inspect
        source = inspect.getsource(scanner.resolve_forecasts)
        self.assertIn("fetch_gamma_markets", source)
        self.assertIn("max_workers=20", source)
        self.assertNotIn('data=get(f"{GAMMA}/markets/', source)

    def test_snipe_and_open_call_settlement_share_one_market_batch(self):
        import inspect
        source = inspect.getsource(scanner.resolve_calls)
        self.assertIn("due_snipe_rows", source)
        self.assertIn("market_ids=[row[\"market_id\"] for row in due_snipe_rows]", source)
        self.assertIn("market_data=fetch_gamma_markets(market_ids,max_workers=20)", source)
        self.assertIn("for r in open_rows:", source)

    def test_cycle_records_slow_settlement_and_book_prefetch_phases(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("SETTLEMENT CHECKS", source)
        self.assertIn("ORDER BOOK PREFETCH", source)



    def test_preliminary_candidate_ranks_only_fresh_directional_book_setups(self):
        from unittest.mock import patch
        tech = {"side": "UP", "score": 4}
        market = {"id": "prelim-test"}
        stats = {"ask": 0.45, "spread": 0.01, "depth": 5000, "imbalance": 0.1}
        with patch.object(scanner, "tokens", return_value={"UP": "up-token"}), \
             patch.object(scanner, "book_stats", return_value=stats), \
             patch.object(scanner, "book_stats_fresh", return_value=True), \
             patch.object(scanner, "flip_risk", return_value=30):
            candidate, label = scanner.preliminary_candidate(
                "BTC", 5, market, tech, {"up": {"status": "CONFIRMED"}},
            )
        self.assertEqual(candidate["rank"], 90.0)
        self.assertIn("full safety review pending", label)

    def test_preliminary_candidate_rejects_stale_order_book(self):
        from unittest.mock import patch
        with patch.object(scanner, "tokens", return_value={"UP": "up-token"}), \
             patch.object(scanner, "book_stats", return_value={"ask": 0.45, "spread": 0.01, "depth": 5000}), \
             patch.object(scanner, "book_stats_fresh", return_value=False):
            candidate, label = scanner.preliminary_candidate(
                "BTC", 5, {"id": "stale-test"}, {"side": "UP", "score": 5}, {},
            )
        self.assertIsNone(candidate)
        self.assertIn("stale", label.lower())

    def test_cycle_uses_lightweight_ranking_and_limits_full_checks(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("preliminary_candidate", source)
        self.assertNotIn("defer_entry=True", source)
        self.assertIn("ranked_candidates[:3]", source)
        self.assertIn("ASSET ANALYSIS", source)
        self.assertIn("DASHBOARD PUBLISH", source)



    def test_brain_vote_resolution_uses_single_join_not_n_plus_one_queries(self):
        import inspect
        source = inspect.getsource(scanner.resolve_calls)
        self.assertIn("JOIN forecast_journal", source)
        self.assertIn("WHERE b.status='OPEN' AND f.status='RESOLVED'", source)
        self.assertNotIn("SELECT DISTINCT market_id,asset,timeframe", source)
        self.assertIn("jarvis_publish_batch", source)

    def test_jarvis_publish_batch_dispatches_all_events_concurrently(self):
        from unittest.mock import patch
        events = [{"asset": "BTC", "timeframe": 5, "event_type": "settled_outcome", "n": i} for i in range(6)]
        with patch.object(scanner, "JARVIS_KNOWLEDGE_URL", "https://knowledge.invalid"), \
             patch.object(scanner, "JARVIS_KNOWLEDGE_TOKEN", "test-token"), \
             patch.object(scanner, "jarvis_publish") as publish:
            scanner.jarvis_publish_batch(events, max_workers=3)
        self.assertEqual(publish.call_count, len(events))

    def test_brain_vote_settlement_indexes_are_created(self):
        import inspect
        source = inspect.getsource(scanner.db)
        self.assertIn("idx_brain_vote_status_market", source)
        self.assertIn("idx_forecast_status_market", source)



    def test_paper_trade_stats_filters_asset_and_mode_without_changing_results(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE calls(asset TEXT,pnl REAL,features TEXT,resolved_at TEXT,id INTEGER,status TEXT)")
        conn.executemany(
            "INSERT INTO calls VALUES(?,?,?,?,?,?)",
            [
                ("BTC", 2.0, '{"trade_mode":"SCALP"}', "2026-01-01T00:00:00Z", 1, "RESOLVED"),
                ("BTC", -1.0, '{"trade_mode":"HOLD"}', "2026-01-02T00:00:00Z", 2, "RESOLVED"),
                ("ETH", -3.0, '{"trade_mode":"SCALP"}', "2026-01-03T00:00:00Z", 3, "RESOLVED"),
                ("BTC", 1.0, '{}', "2026-01-04T00:00:00Z", 4, "RESOLVED"),
            ],
        )
        scalp = scanner.paper_trade_stats(conn, asset="BTC", mode="SCALP")
        hold = scanner.paper_trade_stats(conn, asset="BTC", mode="HOLD")
        self.assertEqual((scalp["wins"], scalp["losses"]), (1, 0))
        self.assertEqual((hold["wins"], hold["losses"]), (1, 1))
        conn.close()

    def test_dashboard_indexes_and_phase_diagnostics_are_present(self):
        import inspect
        db_source = inspect.getsource(scanner.db)
        dashboard_source = inspect.getsource(scanner.dashboard)
        self.assertIn("idx_calls_status_asset_resolved", db_source)
        self.assertIn("idx_forecast_status_asset_tf_resolved", db_source)
        self.assertIn("idx_brain_vote_status_result_brain", db_source)
        self.assertIn("DASHBOARD SITE DATA", dashboard_source)
        self.assertIn("DASHBOARD POSITION CARDS", dashboard_source)
        self.assertIn("DASHBOARD DISCORD UPDATE", dashboard_source)

    def test_dashboard_refreshes_open_position_books_before_position_cards(self):
        import inspect
        source = inspect.getsource(scanner.dashboard)
        self.assertIn("position_rows=c.execute", source)
        self.assertIn("prefetch_book_stats([row[\"token_id\"] for row in position_rows]", source)
        self.assertIn("positions=position_embeds(c)", source)



    def test_jarvis_publish_queues_http_off_the_scan_thread(self):
        from unittest.mock import patch
        class FakePool:
            def __init__(self):
                self.jobs = []
            def submit(self, fn, *args):
                self.jobs.append((fn, args))
        original_pool = scanner._JARVIS_PUBLISH_POOL
        fake_pool = FakePool()
        try:
            scanner._JARVIS_PUBLISH_POOL = fake_pool
            scanner._JARVIS_LAST_PUBLISH.clear()
            with patch.object(scanner, "JARVIS_KNOWLEDGE_URL", "https://knowledge.invalid"), \
                 patch.object(scanner, "JARVIS_KNOWLEDGE_TOKEN", "test-token"), \
                 patch.object(scanner.requests, "post") as post:
                scanner.jarvis_publish({"asset": "BTC", "timeframe": 5, "event_type": "market_snapshot"}, force=True)
                post.assert_not_called()
            self.assertEqual(len(fake_pool.jobs), 1)
        finally:
            scanner._JARVIS_PUBLISH_POOL = original_pool
            scanner._JARVIS_LAST_PUBLISH.clear()

    def test_cycle_logs_per_market_analysis_time(self):
        import inspect
        source = inspect.getsource(scanner.cycle)
        self.assertIn("market_analysis_started=time.monotonic()", source)
        self.assertIn("MARKET ANALYSIS {asset} {tf}m", source)


if __name__ == "__main__":
    unittest.main()
