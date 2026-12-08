from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / 'web' / 'index.html'

class DashboardHtmlTests(unittest.TestCase):

    def test_market_columns_show_compact_whale_pressure_and_live_polymarket_odds(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('function renderWhalePressureHTML(m)', source)
        self.assertIn("Number(t.notional||0)>=100000", source)
        self.assertIn("slice(0,5)", source)
        self.assertIn("RESTING BID WALL", source)
        self.assertIn("RESTING ASK WALL", source)
        self.assertIn("Executed $100K+ prints are trade flow", source)
        self.assertIn("renderWhalePressureHTML(m)", source)
        self.assertIn("isPremium?marketProbabilityHTML(m)", source)
        self.assertIn("POLYMARKET · LIVE MARKET ODDS", source)
        self.assertIn("separate from bot confidence", source)
        self.assertIn("book.bids.slice(0,5)", source)
        self.assertIn("TOP-5 DEPTH", source)

    def test_members_are_prompted_to_refresh_when_a_new_release_is_live(self):
        source = HTML.read_text(encoding='utf-8')
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        self.assertIn('id="jarvisReleaseNotice"', source)
        self.assertIn('Refresh your page to load the latest Jarvis updates and calls.', source)
        self.assertIn("window.location.reload()", source)
        self.assertIn("setInterval(checkRelease,45000)", source)
        self.assertIn('@app.get("/api/v1/version")', app)
        self.assertIn('or path == "/api/v1/version"', app)
    def test_jarvis_assistant_board_is_loaded_above_the_discord_link(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        assistant = (ROOT / 'web' / 'assets' / 'jarvis-assistant.js').read_text(encoding='utf-8')
        self.assertIn('/assets/jarvis-assistant.js?v={build_id}', app)
        self.assertIn('id = "jarvisAssistantLauncher"', assistant)
        self.assertIn('id = "jarvisAssistantPanel"', assistant)
        self.assertIn('position:fixed', assistant)
        self.assertIn('bottom:calc(70px + env(safe-area-inset-bottom))', assistant)
        self.assertIn('@media(max-width:650px)', assistant)
        self.assertIn('body.menu-open #jarvisAssistantLauncher', assistant)
        self.assertIn('body.menu-open .obsidian-discord-link', assistant)
        self.assertIn('/api/v1/jarvis/chat', assistant)
        self.assertIn('obsidian-discord-link', HTML.read_text(encoding='utf-8'))

    def test_jarvis_chat_is_member_authenticated_csrf_protected_and_grounded(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        self.assertIn('@app.post("/api/v1/jarvis/chat")', app)
        self.assertIn('_member_access, raw_session', app)
        self.assertIn('_require_csrf(request, request.headers.get("x-csrf-token"))', app)
        self.assertIn('"tools": [{"type": "google_search"}]', app)
        self.assertIn('"store": False', app)
        self.assertIn('live_initial_and_strategy_columns', app)
        self.assertIn('shared_jarvis_learning_events_last_30d', app)
        self.assertIn('GEMINI_API_KEY', app)

    def test_background_jarvis_alerts_use_service_worker_notifications(self):
        source = HTML.read_text(encoding='utf-8')
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        worker = (ROOT / 'web' / 'sw.js').read_text(encoding='utf-8')
        self.assertIn("navigator.serviceWorker.register('/sw.js'", source)
        self.assertIn("JARVIS_SHOW_NOTIFICATION", source)
        self.assertIn("notificationNote", source)
        self.assertIn('@app.get("/sw.js")', app)
        self.assertIn('self.registration.showNotification', worker)
        self.assertIn('notificationclick', worker)
        self.assertIn('EXPECTED GAIN', worker)
        self.assertIn('SELL / EXIT', worker)
        self.assertIn('HOLD:', worker)

    def test_owner_controls_support_free_email_grants_and_24_48_hour_access(self):
        source = HTML.read_text(encoding='utf-8')
        billing = (ROOT / 'web' / 'billing.py').read_text(encoding='utf-8')
        self.assertIn('id="adminMemberSearch"', source)
        self.assertIn('data-admin-action="grant-standard"', source)
        self.assertIn('Grant FREE Standard', source)
        self.assertIn('Grant FREE Premium', source)
        self.assertIn('Grant FREE Insane', source)
        self.assertIn('will not charge Stripe', source)
        self.assertIn('No Stripe charge will be made', source)
        self.assertIn('data-admin-action="grant-premium"', source)
        self.assertIn('grant-premium-window-24', source)
        self.assertIn('grant-premium-window-48', source)
        self.assertNotIn('grant-premium-window-6"', source)
        self.assertNotIn('grant-premium-window-12"', source)
        self.assertIn('<option value="48">48 hours</option>', source)
        self.assertIn('@router.post("/admin/grant")', billing)
        self.assertIn('if body.hours not in (24, 48):', billing)
        self.assertIn('_require_owner(owner)', billing)

    def test_hold_guidance_is_inside_each_strategy_column_not_a_separate_strategy(self):
        source = HTML.read_text(encoding='utf-8')
        engine = (ROOT / 'web' / 'strategy_engine.py').read_text(encoding='utf-8')
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        self.assertIn("const names=['INITIAL','SCALP','SNIPE','FLIP']", source)
        self.assertIn('SAFE HOLD · PROFIT PROTECTION', source)
        self.assertIn('CALL CONFIDENCE · EVIDENCE', source)
        self.assertIn('HOLD CONFIDENCE · EVIDENCE', source)
        self.assertIn('safe_exit_price', engine)
        self.assertIn('safe_exit_action', engine)
        self.assertIn('safe_exit_price', app)
        self.assertNotIn('"HOLD": {"horizon"', engine)
        self.assertIn('quick_exit', app)
        self.assertIn('risk_hold', app)
        self.assertIn('obsidianAtmosphere', source)
        self.assertIn('prefers-reduced-motion:reduce', source)

    def test_live_market_events_feed_both_strategy_horizons(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        self.assertIn('for strategy_timeframe in (5, 15):', app)
        self.assertIn('await _process_strategy_event(event, strategy_timeframe)', app)
        self.assertIn('"QUICK": IndependentStrategyEngine(timeframe, "QUICK")', app)
        self.assertIn('"RISK_HOLD": IndependentStrategyEngine(timeframe, "RISK_HOLD")', app)

    def test_html_ids_and_named_script_modules_are_unique(self):
        source = HTML.read_text(encoding='utf-8')
        class IdCollector(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []
            def handle_starttag(self, tag, attrs):
                value = dict(attrs).get('id')
                if value:
                    self.ids.append(value)
        collector = IdCollector()
        collector.feed(source)
        duplicates = sorted({value for value in collector.ids if collector.ids.count(value) > 1})
        self.assertEqual(duplicates, [], 'Duplicate HTML IDs can send taps and updates to the wrong section.')

    def test_single_complete_document(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertEqual(len(re.findall(r'</body\s*>', source, re.I)), 1)
        self.assertEqual(len(re.findall(r'</html\s*>', source, re.I)), 1)
        self.assertEqual(len(re.findall(r'<html\b', source, re.I)), 1)
        self.assertTrue(source.rstrip().endswith('</html>'))

    def test_risky_snipe_status_uses_consistent_wording(self):
        source = (ROOT / 'three_brain_intelligence.py').read_text(encoding='utf-8')
        self.assertIn('label = f"SNIPE RISKY — {side}"', source)

    def test_signin_is_presented_before_membership_prompts(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertLess(source.index('id="accountLogin"'), source.index('class="account-plan-prompt"'))

    def test_mobile_signin_button_has_a_real_touch_target(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('.account-modal .account-form button[type="submit"]', source)
        self.assertIn('pointer-events:auto!important;touch-action:manipulation', source)

    def test_every_inline_script_parses_and_controls_exist(self):
        source = HTML.read_text(encoding='utf-8')
        scripts = re.findall(r'<script\b[^>]*>([\s\S]*?)</script\s*>', source, re.I)
        self.assertGreaterEqual(len(scripts), 3, 'Dashboard must retain its core scripts while allowing feature modules')
        ids = set(re.findall(r"\bid=[\"']([^\"']+)[\"']", source, re.I))
        bound = re.findall(r"el\([\"']([^\"']+)[\"']\)\.addEventListener", scripts[0])
        self.assertEqual(sorted(set(bound) - ids), [])
        self.assertIn('Player Prop</option>', source)
        self.assertIn("'player_props'", scripts[0])
        for index, script in enumerate(scripts, start=1):
            with tempfile.NamedTemporaryFile('w', suffix=f'-{index}.js', encoding='utf-8') as handle:
                handle.write(script)
                handle.flush()
                result = subprocess.run(['node', '--check', handle.name], text=True, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, f'Inline script {index} failed syntax check: {result.stderr}')

    def test_owner_practice_performance_uses_bound_exception_class(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        start = app.index('def practice_performance(')
        end = app.index('@app.get("/api/v1/health")', start)
        endpoint = app[start:end]
        self.assertIn('from fastapi import HTTPException as FastAPIHTTPException', endpoint)
        self.assertIn('raise FastAPIHTTPException(status_code=403', endpoint)
        self.assertNotIn('raise HTTPException(', endpoint)

    def test_owner_payments_restrictions_and_insane_grants_are_present(self):
        billing = (ROOT / 'web' / 'billing.py').read_text(encoding='utf-8')
        migration = (ROOT / 'migrations' / '016_insane_owner_membership_grants.sql').read_text(encoding='utf-8')
        self.assertIn('@router.get("/admin/payments")', billing)
        self.assertIn('@router.post("/admin/restrict")', billing)
        self.assertIn('@router.post("/admin/restore")', billing)
        self.assertIn('"insane"', billing)
        self.assertIn("'insane'", migration)
        self.assertIn('ownerPaymentsList', HTML.read_text(encoding='utf-8'))

    def test_owner_can_set_expiring_or_permanent_membership_grants(self):
        billing = (ROOT / 'web' / 'billing.py').read_text(encoding='utf-8')
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('duration_days: int | None = Field(default=30, ge=1, le=3650)', billing)
        self.assertIn('ge=1, le=3650', billing)
        self.assertIn('make_interval(days => %s)', billing)
        self.assertIn('expires_at=EXCLUDED.expires_at', billing)
        self.assertIn('id="adminGrantDuration"', source)
        self.assertIn('id="adminGrantCustomDays"', source)
        self.assertIn('duration_days:durationDays', source)

    def test_qualified_polymarket_combo_legs_link_out_safely(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('function polymarketLink(m)', source)
        self.assertIn('m.market_url||m.event_url||m.url', source)
        self.assertIn('OPEN POLYMARKET', source)
        self.assertIn('target="_blank" rel="noopener noreferrer"', source)

    def test_market_research_uses_multiple_independent_web_sources(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('api.coingecko.com/api/v3/coins/markets', app)
        self.assertIn('api.alternative.me/fng/', app)
        self.assertIn('Google News search', app)
        self.assertIn('COINGECKO', source)
        self.assertIn('ALTERNATIVE.ME', source)
        self.assertIn('daily market-wide sentiment, not a directional prediction', source)

    def test_members_see_owner_grant_expiration(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('This grant expires ', source)
        self.assertIn('This grant remains active until the owner revokes it.', source)

    def test_owner_quick_access_avoids_hamburger_navigation(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('id="quickAdminNav"', source)
        self.assertIn('class="quick-nav"', source)
        self.assertIn("document.getElementById('quickAdminNav').hidden=!j.user.is_owner", source)
        for destination in ('admin', 'billing', 'parlays', 'crypto-combo', 'book'):
            self.assertIn('data-view="' + destination + '"', source)

    def test_live_polymarket_signal_publishes_verified_event_slug(self):
        bot = (ROOT / 'poly_multi_asset_bot.py').read_text(encoding='utf-8')
        self.assertIn('"event_slug":str(m.get("_verified_event_slug") or m.get("slug") or "")', bot)
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('m.event_slug||m.market_slug||m.slug', source)

    def test_every_drawer_destination_has_a_rendered_workspace(self):
        source = HTML.read_text(encoding='utf-8')
        destinations = set(re.findall(r'data-view=["\']([^"\']+)["\']', source))
        for destination in destinations:
            self.assertIn('id="view-' + destination + '"', source, f'Missing workspace for {destination}')

    def test_password_signup_can_work_without_email_verification(self):
        auth = (ROOT / 'web' / 'auth.py').read_text(encoding='utf-8')
        self.assertIn('AUTH_REGISTRATION_ENABLED", "true"', auth)
        self.assertIn('verification_required = False', auth)
        self.assertNotIn('id="accountVerify"', HTML.read_text(encoding='utf-8'))
        self.assertNotIn('data-account-tab="verify"', HTML.read_text(encoding='utf-8'))
        self.assertIn('Would you like to add optional two-factor authentication', HTML.read_text(encoding='utf-8'))

    def test_insane_subscription_is_35_dollars_per_two_months_in_ui_and_checkout(self):
        billing = (ROOT / 'web' / 'billing.py').read_text(encoding='utf-8')
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('"insane": {"amount": 3500, "name": "Obsidian Insane", "trial_days": 1}', billing)
        self.assertIn('$35 <small>/ 2 months</small>', source)
        self.assertIn('Start Insane · 24-hour trial, then $35/2 months', source)
        self.assertNotIn('$50', source)

    def test_insane_paper_profile_runs_independent_snipe_scalp_and_hold(self):
        paper = (ROOT / 'web' / 'member_paper.py').read_text(encoding='utf-8')
        worker = (ROOT / 'obsidian_practice_worker.py').read_text(encoding='utf-8')
        self.assertIn('if plan == "insane":', paper)
        self.assertIn('"strategies": ["scalp", "snipe", "hold"]', paper)
        self.assertIn('"timeframes": [5, 15, 60]', paper)
        self.assertIn('"auto_trade": True', paper)
        self.assertIn('billing[0] in ("standard", "premium", "insane")', paper)
        self.assertIn('return "insane"', paper)
        self.assertIn('WHERE user_id=%s AND asset=%s AND strategy=%s AND status=\'OPEN\'', worker)
        self.assertIn('reward_multiple = {"snipe": 1.8, "scalp": 1.25, "hold": 2.0}', worker)
        self.assertIn('max_open = 18', worker)
        self.assertIn('strategy_cap=3', worker)
        self.assertIn('strategies = list(JARVIS_STRATEGIES)', worker)

    def test_separate_15_minute_commodity_markets_are_explicit(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('@app.get("/api/v1/commodities/15m")', app)
        for asset in ('GOLD', 'SILVER', 'COPPER', 'NATURAL_GAS'):
            self.assertIn(asset, app)
        self.assertIn('id="commodities15mGrid"', source)
        self.assertIn('no executable order book connected', source)

    def test_member_paper_engine_records_independent_entries_and_sell_exits(self):
        worker = (ROOT / 'obsidian_practice_worker.py').read_text(encoding='utf-8')
        paper = (ROOT / 'web' / 'member_paper.py').read_text(encoding='utf-8')
        self.assertIn('for requested_strategy in list(dict.fromkeys(["initial"] + list(strategies or [])))', worker)
        self.assertIn('WHERE user_id=%s AND asset=%s AND strategy=%s AND status=\'OPEN\'', worker)
        self.assertIn('CONFIRMED_REVERSAL_EXIT', worker)
        self.assertIn('TAKE_PROFIT', worker)
        self.assertIn('STOP_LOSS', worker)
        self.assertIn('TIME_HORIZON', worker)
        self.assertIn('"strategy_stats": strategy_stats', paper)
        self.assertIn('"best_win_streak": best_run', paper)

    def test_member_paper_positions_show_evidence_gated_jarvis_guidance(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('JARVIS POSITION GUIDE', source)
        self.assertIn("state:'STAY IN'", source)
        self.assertIn("state:'CAUTION'", source)
        self.assertIn("state:'EXIT'", source)
        self.assertIn('signalFresh', source)
        self.assertIn('signalConfidence>=65', source)
        self.assertIn('signalRisk<35', source)


    def test_sports_paper_history_is_scoped_to_the_authenticated_account(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn("PRACTICE_KEY_BASE+'_guest'", source)
        self.assertIn("PRACTICE_KEY_BASE+'_'+userId", source)
        self.assertIn("fetch('/api/v1/auth/me'", source)
        self.assertIn("localStorage.getItem(PRACTICE_KEY)||'[]'", source)
        self.assertNotIn("localStorage.getItem(PRACTICE_KEY_BASE)||'[]'", source)


    def test_jarvis_core_alerts_are_mandatory_and_sound_is_unlockable(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn("let jarvisAlertsEnabled=true", source)
        self.assertIn("Jarvis alerts are mandatory; tap to unlock sound", source)
        self.assertIn("Notification.requestPermission()", source)
        self.assertIn("playJarvisAlert(note.sound_profile==='urgent'?'critical'", source)
        self.assertIn("data-notify-pref=" + '"master_enabled"' + " checked disabled", source)
        self.assertNotIn("localStorage.setItem(JARVIS_ALERTS_STORAGE_KEY,jarvisAlertsEnabled?'1':'0')", source)
        self.assertNotIn("body.member-standard #jarvisAlertsToggle", source)

    def test_snapshot_endpoint_matches_free_standard_and_premium_stream_entitlements(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('def _snapshot_payload_for_plan(plan: str, signals, spot, contracts, contract_books)', app)
        self.assertIn('def snapshot(request: FastAPIRequest):', app)
        self.assertIn('"/api/v1/snapshot", "/api/v1/sports/catalog"', app)
        self.assertNotIn('path in ("/api/v1/snapshot", "/api/v1/market/research"', app)
        self.assertIn("window.addEventListener('obsidian-session-ready',()=>{snapshotAccessDenied=false;refreshSnapshot()})", source)
        self.assertIn("window.addEventListener('obsidian-membership-ready',()=>{snapshotAccessDenied=false;refreshSnapshot()})", source)
        self.assertIn("document.body.classList.contains('member-authenticated'))refreshSnapshot()},5000)", source)

    def test_market_card_strength_is_initialized_before_opportunity_tier(self):
        source = HTML.read_text(encoding='utf-8')
        start = source.index('function renderMarket(m){')
        end = source.index('\nfunction renderMarkets(){', start)
        render_market = source[start:end]
        self.assertLess(render_market.index('const strength='), render_market.index('const opportunityTier='))

    def test_market_card_snipe_confirmation_is_initialized_before_opportunity_tier(self):
        source = HTML.read_text(encoding='utf-8')
        start = source.index('function renderMarket(m){')
        end = source.index('\nfunction renderMarkets(){', start)
        render_market = source[start:end]
        self.assertLess(render_market.index('const activeSnipeConfirmed='), render_market.index('const opportunityTier='))


    def test_signal_notification_pipeline_uses_previous_market_state(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        policy = (ROOT / 'web' / 'notification_policy.py').read_text(encoding='utf-8')
        self.assertIn('notification_event = signal_notification_event(event, previous)', app)
        self.assertIn('previous_signal = latest_signals.get(key)', app)
        self.assertIn('await broadcast(event, previous_signal)', app)
        self.assertIn('"SCALP_CANDIDATE"', app)
        self.assertIn('def signal_notification_event(event: Any, previous: Any = None)', policy)


    def test_preliminary_candidate_is_not_misrepresented_as_a_buy_entry(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn("rawAction.includes('CANDIDATE FOR FINAL CHECK')?'WATCH'", source)
        self.assertIn("initialVotes>=2&&initialActiveBrains>=2&&initialVotes>initialActiveBrains/2", source)
        self.assertIn("DIRECTION CONFIRMED · ENTRY WAITING", source)
        self.assertIn("final entry checks have not passed", source)

    def test_unreachable_contract_profit_targets_are_not_shown_as_achievable(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn("maxAvailableRoi=Math.max(0,(0.99/entryAsk-1)*100)", source)
        self.assertIn("reachable=exit<=0.99+1e-9", source)
        self.assertIn("NOT REACHABLE", source)
        self.assertIn("will not present this target as achievable", source)

    def test_independent_strategy_panels_are_separate_for_five_and_fifteen_minute_columns(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn("marketTimeframeMinutes", source)
        self.assertIn("liveStrategies[asset+':'+timeframe]", source)
        self.assertIn("const names=['INITIAL','SCALP','SNIPE','FLIP']", source)
        self.assertIn("CALL CONFIDENCE · EVIDENCE", source)
        self.assertIn("SAFE HOLD / EXIT LEVEL", source)
        self.assertIn("HOLD CONFIDENCE · EVIDENCE", source)
        self.assertIn("EXIT PRESSURE", source)
        self.assertIn("WIN RATE", source)
        self.assertNotIn("premiumIntelHtml+(isPremium?renderIndependentStrategyPanel(m):'')", source)

    def test_strategy_alert_events_are_tier_restricted(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        self.assertIn('kind in {"strategy_update", "strategy_alert"} and plan not in ("premium", "insane")', app)


    def test_settled_win_toast_is_independent_of_overlay_and_uses_premium_design(self):
        experience = (ROOT / 'web' / 'assets' / 'jarvis-experience.js').read_text(encoding='utf-8')
        self.assertIn('function ensureWinToast()', experience)
        self.assertIn('showWinNotification(count);', experience)
        self.assertNotIn('if (!overlay) return Promise.resolve();', experience)
        self.assertNotIn("particle.textContent = ['💰'", experience)

    def test_win_flip_loss_mix_is_visible_and_uses_settled_outcomes(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('id="siteOutcomeMix"', source)
        self.assertIn('put("siteOutcomeMix"', source)
        self.assertIn('outcomeTotal=wins+losses+flips', source)

    def test_ios_home_screen_push_manifest_and_icons_are_served(self):
        app = (ROOT / 'web' / 'app.py').read_text(encoding='utf-8')
        manifest = (ROOT / 'web' / 'manifest.webmanifest').read_text(encoding='utf-8')
        source = HTML.read_text(encoding='utf-8')
        sw = (ROOT / 'web' / 'sw.js').read_text(encoding='utf-8')
        self.assertIn('@app.get("/manifest.webmanifest")', app)
        self.assertIn('JSONResponse', app.split('@app.get("/manifest.webmanifest")')[0])
        self.assertIn('"display": "standalone"', manifest)
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', source)
        self.assertIn('apple-mobile-web-app-capable', source)
        self.assertIn('self.addEventListener(\'push\'', sw)
        self.assertIn('jarvis-app-icon-180.png', sw)
        requirements = (ROOT / 'requirements.txt').read_text(encoding='utf-8')
        self.assertIn('pywebpush>=2.5,<3', requirements)
        web_requirements = (ROOT / 'requirements-web.txt').read_text(encoding='utf-8')
        self.assertIn('cryptography>=47,<48', web_requirements)
        self.assertIn('pywebpush>=2.5,<3', web_requirements)
        self.assertIn('id="jarvisJackpot"', source)
        self.assertIn('jarvis-boom-jackpot.svg', source)
        self.assertIn('siteOutcomeMix{display:block!important;', source)

    def test_five_and_fifteen_minute_timers_are_separate_and_live(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn('data-timeframe="5"', source)
        self.assertIn('data-timeframe="15"', source)
        self.assertIn('setInterval(updateMarketWindowClocks,1000)', source)



    def test_initial_forecast_cannot_be_overwritten_by_snipe_or_flip(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertIn("const chosenType='INITIAL';", source)
        self.assertIn("const chosenSide=hasInitialConsensus?initialSide:'WAIT';", source)
        self.assertIn("const callTypeLabel='INITIAL';", source)
        self.assertIn("JARVIS · INITIAL MARKET CALL", source)

    def test_five_and_fifteen_minute_clocks_are_single_and_separate(self):
        source = HTML.read_text(encoding='utf-8')
        self.assertEqual(source.count('data-timeframe="5"'), 1)
        self.assertEqual(source.count('data-timeframe="15"'), 1)
        self.assertIn('function updateMarketWindowClocks()', source)
        self.assertIn('setInterval(updateMarketWindowClocks,1000)', source)
        self.assertIn("return ''; // Shared timeframe timers are rendered once", source)

    def test_jarvis_companion_scripts_pass_javascript_syntax_check(self):
        for relative in (
            "web/assets/jarvis-experience.js",
            "web/assets/jarvis-assistant.js",
            "web/sw.js",
        ):
            path = ROOT / relative
            result = subprocess.run(
                ["node", "--check", str(path)],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 0, f"{relative} failed syntax check: {result.stderr}")

    def test_mobile_hamburger_drawer_is_not_disabled_by_quick_nav_styles(self):
        source = HTML.read_text(encoding='utf-8')
        start = source.index('<style id="obsidian-direct-navigation-only">')
        end = source.index('</style>', start)
        nav_css = source[start:end]
        self.assertIn('@media(max-width:900px)', nav_css)
        self.assertIn('#menuToggle.menu-trigger{display:grid!important', nav_css)
        self.assertIn('#drawer.drawer{display:flex!important', nav_css)
        self.assertIn('body.menu-open #drawerShade.drawer-shade', nav_css)


if __name__ == '__main__':
    unittest.main()
