const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
  const pageErrors = [];
  const consoleErrors = [];
  let parlayApiCalls = 0;
  let ownerGrantPayload = null;
  let snapshotApiCalls = 0;
  let membershipStatusCalls = 0;
  page.setDefaultTimeout(8000);
  page.on('pageerror', error => pageErrors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') consoleErrors.push(message.text()); });

  await page.addInitScript(() => {
    class MockWebSocket {
      static CONNECTING = 0;
      static OPEN = 1;
      static CLOSING = 2;
      static CLOSED = 3;
      constructor(url) {
        this.url = url;
        this.readyState = MockWebSocket.OPEN;
        this.listeners = {};
        setTimeout(() => {
          if (typeof this.onopen === 'function') this.onopen({ type: 'open', target: this });
          (this.listeners.open || []).forEach(fn => fn({ type: 'open', target: this }));
        }, 0);
      }
      addEventListener(type, fn) {
        (this.listeners[type] ||= []).push(fn);
      }
      removeEventListener(type, fn) {
        this.listeners[type] = (this.listeners[type] || []).filter(item => item !== fn);
      }
      send() {}
      close() {
        this.readyState = MockWebSocket.CLOSED;
        if (typeof this.onclose === 'function') this.onclose({ type: 'close', target: this });
      }
    }
    window.WebSocket = MockWebSocket;
  });

  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/api/v1/snapshot') snapshotApiCalls += 1;
    if (path === '/api/v1/billing/status') membershipStatusCalls += 1;
    let body = { ok: true };
    if (path === '/api/v1/parlays/games') parlayApiCalls += 1;
    if (path === '/api/v1/billing/admin/members') {
      body = { ok: true, members: [{ email: 'member@example.test', account_status: 'active', plan: 'free', source: 'free', billing_status: null, expires_at: null }] };
    } else if (path === '/api/v1/billing/admin/grant' && route.request().method() === 'POST') {
      ownerGrantPayload = route.request().postDataJSON();
      body = { ok: true, email: ownerGrantPayload.email, plan: ownerGrantPayload.plan, duration_days: ownerGrantPayload.duration_days, status: 'granted' };
    } else if (path === '/api/v1/billing/admin/payments') {
      body = { ok: true, invoices: [], has_more: false };
    } else if (path === '/api/v1/billing/admin/stripe-status') {
      body = { ok: true, checkout_ready: false, stripe_mode: 'missing', webhook: {}, plans: {} };
    }
    if (path === '/api/v1/market/research') {
      body = {
        ok: true,
        updated_at: '2026-12-01T22:40:00Z',
        cached: false,
        sources: [{ name: 'Binance 24h ticker' }, { name: 'CoinGecko market data' }, { name: 'Alternative.me Fear & Greed' }, { name: 'Google News RSS' }],
        market: { symbol: 'BTCUSDT', last_price: 95000, change_percent_24h: 1.4, high_24h: 96000, low_24h: 93000, quote_volume_24h: 123456789, trade_count_24h: 12345 },
        market_context: { source: 'CoinGecko', market_cap_usd: 1800000000000, market_cap_rank: 1, total_volume_usd: 42000000000, change_24h_pct: 1.4, change_7d_pct: 4.2, circulating_supply: 19800000 },
        sentiment: { source: 'Alternative.me', value: '62', classification: 'Greed', timestamp: '1796083200' },
        articles: [{ title: 'Bitcoin ETF inflows accelerate in latest market update', published: 'Tue, 01 Dec 2026 22:30:00 GMT', summary: 'Mock headline for browser testing.', url: 'https://example.test/news' }],
        errors: []
      };
    }
    if (path === '/api/v1/billing/status') {
      body = { ok: true, plan: 'insane', status: 'owner', active: true, is_owner: true };
    } else if (path === '/api/v1/auth/me') {
      body = { user: { id: 'browser-smoke-user', email: 'smoke@example.test', is_owner: true } };
    } else if (path === '/api/v1/auth/sessions') {
      body = { sessions: [] };
    } else if (path === '/api/v1/auth/mfa/status') {
      body = { enabled: false };
    } else if (path === '/api/v1/auth/profile') {
      body = { profile: {} };
    } else if (path === '/api/v1/practice/performance') {
      body = { run: null, calls: [], timeframes: {} };
    } else if (path === '/api/v1/snapshot') {
      body = {
        ok: true,
        signals: [{
          type: 'signal_update',
          asset: 'BTC',
          timeframe: 5,
          market_window_start: Math.floor(Date.now() / 300000) * 300,
          side: 'UP',
          initial_side: 'UP',
          initial_call: 'UP',
          initial_standpoint: 'UP',
          initial_votes: 3,
          initial_active_brains: 3,
          initial_lean: false,
          initial_watch: false,
          initial_action: 'DIRECTION CONFIRMED · ENTRY WAITING',
          action: 'WAIT / INITIAL DIRECTION',
          strength: 72,
          signal_confidence: 72,
          initial_confidence_pct: 72,
          flip_risk: 28,
          snipe_up_evidence: 22,
          snipe_down_evidence: 68,
          snipe_selected_side: 'DOWN',
          snipe_selected_status: 'CONFIRMED',
          snipe_selected_entry_price: 0.56,
          snipe_selected_target_price: 0.728,
          snipe_selected_stop_price: 0.6384,
          snipe_selected_target_roi_pct: 30,
          snipe_selected_flip_risk: 28,
          snipe_up: 'RISKY',
          snipe_down: 'CONFIRMED',
          bid: 0.54,
          ask: 0.56,
          spot_price: 95000,
          received_ts: Date.now() / 1000,
          market_window_start: Math.floor(Date.now() / 300000) * 300,
          three_brains: [
            { name: 'FLOW', side: 'UP', confidence: 75, available: true, fresh: true },
            { name: 'CHART', side: 'UP', confidence: 70, available: true, fresh: true },
            { name: 'CONTRACT', side: 'UP', confidence: 72, available: true, fresh: true }
          ]
        }],
        spot: []
      };
    } else if (path === '/api/v1/parlays/games') {
      body = {
        ok: true,
        sport: 'nba',
        date: '2026-12-01',
        games: [],
        odds_events: [],
        qualified_picks: [],
        market_insights: [],
        market_brains: {},
        player_props_connected: true,
        player_props_error: null,
        player_props: [{
          game_id: 'statyx-game-1',
          home_team: 'New York Knicks',
          away_team: 'Boston Celtics',
          player_name: 'Jayson Tatum',
          market: 'player_points',
          line: 26.5,
          over_odds: -110,
          over_book: 'DraftKings',
          under_odds: -110,
          under_book: 'FanDuel',
          books_compared: 2,
          consensus_books: 0,
          over_fair_probability: null,
          under_fair_probability: null,
          over_price_gap_pct: null,
          under_price_gap_pct: null
        }],
        odds_connected: false,
        statyx_connected: true,
        message: 'Browser smoke test: player-prop feed mocked; no model picks.'
      };
    } else if (path === '/api/v1/health') {
      body = { ok: true };
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body)
    });
  });

  try {
    const dashboardUrl = process.env.DASHBOARD_URL || 'http://127.0.0.1:8765/';
    await page.goto(dashboardUrl, { waitUntil: 'domcontentloaded', timeout: 45000 });
    const siteHostForOwner = new URL(dashboardUrl).hostname;
    await page.context().addCookies([{ name: 'obsidian_csrf', value: 'a'.repeat(64), domain: siteHostForOwner, path: '/', secure: true, sameSite: 'Lax' }]);
    await page.waitForFunction(() => document.body.classList.contains('member-authenticated'), null, { timeout: 10000 });
    await page.waitForFunction(() => document.body.dataset.membership === 'owner' && document.body.classList.contains('member-owner') && document.body.classList.contains('member-insane'), null, { timeout: 10000 });
    // The welcome promotion is expected after login; close it before testing dashboard navigation.
    await page.locator('#goatsWelcome.open').waitFor({ state: 'visible', timeout: 3000 }).catch(() => {});
    if (await page.locator('#goatsWelcome.open').count()) await page.locator('#goatsClose').click();
    // Dismiss the first-login GOATS promotion so the navigation smoke test can exercise the dashboard.
    if (await page.locator('#goatsWelcome.open').count()) await page.locator('#goatsClose').click();
    const mobileWidth = await page.evaluate(() => ({ viewport: window.innerWidth, page: document.documentElement.scrollWidth }));
    if (mobileWidth.page > mobileWidth.viewport + 2) throw new Error('Mobile page has horizontal overflow: ' + JSON.stringify(mobileWidth));

    // Initial remains the primary forecast; a contrary specialist Snipe stays in its own column.

    // Seed the separate specialist ledger. Snipe must not replace the Initial forecast.
    await page.evaluate(() => {
      const windowStart = Math.floor((Date.now() + Number(window.jarvisServerClockOffsetMs || 0)) / 300000) * 300;
      const market = liveMarkets['BTC:5'];
      if (market) market.market_window_start = windowStart;
      liveStrategies['BTC:5'] = {
        type: 'strategy_update',
        asset: 'BTC',
        timeframe: 5,
        market_window_start: windowStart,
        strategies: [
          { strategy: 'INITIAL', direction: 'UP', action: 'DIRECTION CONFIRMED · ENTRY WAITING', status: 'CONFIRMED', evidence_pct: 72, flip_risk_pct: 28, entry_block_reason: 'Initial direction confirmed; entry waiting' },
          { strategy: 'SCALP', direction: 'WAIT', action: 'WAITING FOR QUALIFIED ENTRY', status: 'WATCHING', evidence_pct: 22 },
          { strategy: 'SNIPE', direction: 'DOWN', action: 'SELL / SHORT', status: 'CONFIRMED', evidence_pct: 68, flip_risk_pct: 28, entry_price: 0.56, target_price: 0.728, stop_price: 0.6384, quick_exit: { entry_price: 0.56, target_price: 0.728, stop_price: 0.6384 } },
          { strategy: 'FLIP', direction: 'WAIT', action: 'WAITING FOR QUALIFIED REVERSAL', status: 'WATCHING', evidence_pct: 18 }
        ]
      };
      renderMarkets();
    });

    try {
      await page.waitForFunction(() => {
        const card = document.querySelector('#markets5 .asset');
        const mainDirection = card?.querySelector('.asset-top .direction')?.textContent || '';
        const snipe = Array.from(card?.querySelectorAll('.independent-strategies .strategy-mini') || []).find(node => node.textContent.includes('SNIPE'));
        return mainDirection.includes('UP INITIAL') && snipe?.textContent.includes('DOWN');
      }, null, { timeout: 8000 });
    } catch (error) {
      const debug = await page.evaluate(() => { let renderHtml = ''; let renderError = ''; try { renderHtml = renderMarket(liveMarkets['BTC:5']).slice(0, 500); } catch (e) { renderError = String(e?.stack || e); } let manualText = ''; try { renderMarkets(); manualText = document.querySelector('#markets5 .asset')?.textContent?.slice(0, 300) || ''; } catch (e) { manualText = 'RENDER ERROR: ' + String(e?.stack || e); } return { classes: document.body.className, membership: document.body.dataset.membership, marketText: document.querySelector('#markets5 .asset')?.textContent?.slice(0, 500), liveKeys: Object.keys(liveMarkets || {}), btcFive: liveMarkets?.['BTC:5'] || null, renderHtml, renderError, manualText }; });
      throw new Error('Market snapshot did not render: ' + JSON.stringify({ snapshotApiCalls, membershipStatusCalls, debug, cause: error.message }));
    }
    const marketCard = page.locator('#markets5 .asset').first();
    const marketText = await marketCard.textContent();
    for (const label of ['UP INITIAL', 'QUICK READ', 'MARKET DIRECTION', 'ENTRY STATUS', 'EVIDENCE SUPPORT', 'NOT A WIN PROBABILITY', 'CHANCE OF A SIGNAL CHANGE', 'ACTIVE SNIPE', 'DOWN', 'SNIPE', 'SELL / SHORT', 'COVER / TAKE PROFIT', 'PROTECTIVE STOP', 'INITIAL CONFIDENCE']) {
      if (!marketText.includes(label)) throw new Error('Market display is missing required wording: ' + label);
    }
    if (/undefined|NaN/.test(marketText)) throw new Error('Market display contains an invalid placeholder.');
    const mainDirection = await marketCard.locator('.asset-top .direction').first().textContent();
    if (!mainDirection.includes('UP INITIAL') || mainDirection.includes('SNIPE')) throw new Error('The main market card must preserve the Initial forecast and never be overwritten by Snipe.');
    const snipeColumn = marketCard.locator('.independent-strategies .strategy-mini').filter({ hasText: 'SNIPE' }).first();
    if (!(await snipeColumn.textContent()).includes('DOWN')) throw new Error('The DOWN Snipe must remain visible in its own specialist column.');
    if (await marketCard.locator('.snipe-chip').count()) throw new Error('Duplicate snipe chip should not replace the single active snipe display.');
    if (!marketText.includes('68%')) throw new Error('Active DOWN snipe confidence was not displayed.');
    if (!marketText.includes('0.56') || !marketText.includes('0.728')) throw new Error('The DOWN Snipe entry and +30% take-profit prices were not displayed in its own column.');
    // Confirm tier-specific market content: Free gets no scalp/snipe; whale intelligence is Premium-only.
    const tierMarketAccess = await page.evaluate(() => {
      const body = document.body, original = body.className;
      const market = { asset: 'BTC', timeframe: 5, side: 'UP', action: 'BUY', strength: 70, signal_confidence: 70, flip_risk: 20 };
      const renderTier = tier => {
        body.className = tier;
        const node = document.createElement('div');
        node.innerHTML = renderMarket(market);
        const text = node.textContent || '';
        return { intel: !!node.querySelector('.premium-intel'), snipe: text.includes('SNIPE EVIDENCE'), scalp: text.includes('SCALP ') };
      };
      const result = {
        free: renderTier('member-free'),
        standard: renderTier('member-standard'),
        premium: renderTier('member-premium'),
        insane: renderTier('member-insane'),
        owner: renderTier('member-insane member-owner')
      };
      body.className = original;
      return result;
    });
    if (tierMarketAccess.free.intel || tierMarketAccess.free.snipe || tierMarketAccess.free.scalp) throw new Error('Free market card exposed a paid scalp, snipe, or premium intelligence panel.');
    if (tierMarketAccess.standard.intel) throw new Error('Premium-only whale intelligence leaked into Standard.');
    if (!tierMarketAccess.premium.intel || !tierMarketAccess.insane.intel || !tierMarketAccess.owner.intel) throw new Error('Premium, Insane, or owner market intelligence panel is missing.');

    const missingMarket = await page.evaluate(() => {
      const holder = document.createElement('div');
      holder.innerHTML = renderMarket({
        asset: 'ETH', timeframe: 5, side: 'WAIT', action: 'NO MARKET',
        strength: 10, signal_confidence: 10, flip_risk: 100,
        market_status: 'NO MARKET', reason: 'No fresh verified market data · minimum display only'
      });
      return { text: holder.textContent || '', score: holder.querySelector('.radar-core b')?.textContent || '' };
    });
    if (!missingMarket.text.includes('NO MARKET') || !missingMarket.text.includes('WAIT') || missingMarket.score.trim() !== '10%') {
      throw new Error('Missing market must remain visible as WAIT at 10%. Card text: ' + missingMarket.text.slice(0, 900) + ' | score=' + missingMarket.score);
    }

    // Priority shortcuts stay visible; the three-line drawer holds the rest of the workspaces.
    if (!(await page.locator('#menuToggle').isVisible())) throw new Error('Three-line navigation button is missing.');
    if (!(await page.locator('.quick-nav').isVisible())) throw new Error('Priority quick navigation is not visible.');
    await page.locator('#menuToggle').click();
    await page.waitForFunction(() => document.body.classList.contains('menu-open'));
    if (!(await page.locator('#drawer .nav-item[data-view="parlays"]').isVisible())) throw new Error('Parlay workspace is missing from the navigation drawer.');
    await page.locator('#drawer .nav-item[data-view="parlays"]').click();
    await page.waitForFunction(() => document.querySelector('#view-parlays')?.classList.contains('active'));

    // The parlay workspace must load and keep manual entry usable without a live slate.
    const callsBeforeRefresh = parlayApiCalls;
    await page.locator('#refreshSports').click();
    await page.waitForTimeout(500);
    if (parlayApiCalls <= callsBeforeRefresh) throw new Error('Refresh button did not call the parlay API.');
    await page.waitForFunction(() => !!document.querySelector('#manualEntryGameName'), null, { timeout: 8000 }).catch(async () => {
      const debug = await page.evaluate(() => ({ bodyClass: document.body.className, viewClass: document.querySelector('#view-parlays')?.className, feedTitle: document.querySelector('#sportsFeedTitle')?.textContent, feedDetail: document.querySelector('#sportsFeedDetail')?.textContent, availableHtml: document.querySelector('#availableLegs')?.innerHTML?.slice(0, 1800), loadSportsType: typeof window.loadSports }));
      throw new Error('Manual entry form did not render. API calls=' + parlayApiCalls + ', before=' + callsBeforeRefresh + ', debug=' + JSON.stringify(debug) + ', pageErrors=' + pageErrors.join(' | ') + ', consoleErrors=' + consoleErrors.join(' | '));
    });

    // Live player-prop rows from Statyx must appear and be selectable.
    await page.waitForFunction(() => document.querySelector('#availableLegs')?.textContent.includes('Jayson Tatum'));
    if (!(await page.locator('#sportsFeedTitle').textContent()).includes('STATYX PLAYER PROPS CONNECTED')) throw new Error('Live player-prop connection status was not shown.');
    await page.locator('#availableLegs article.available-leg').first().locator('button[data-add-slip-leg]').click();
    await page.locator('#manualSlipSelected button[data-remove-slip-leg]').first().click();

    // A no-data state must explain that the engine is sitting out, not silently fail.
    await page.locator('#safeSpin').click();
    const safeNote = await page.locator('#safeNote').textContent();
    if (!/SIT OUT/i.test(safeNote || '')) throw new Error('Safe parlay button did not produce its no-data explanation.');
    await page.locator('#riskySpin').click();
    const riskyNote = await page.locator('#riskyNote').textContent();
    if (!/SIT OUT/i.test(riskyNote || '')) throw new Error('Risky parlay button did not produce its no-data explanation.');
    const handoffUrls = await page.evaluate(() => {
      const holder = document.createElement('div');
      holder.innerHTML = sportsbookHandoffLinks();
      return Array.from(holder.querySelectorAll('a')).map(link => link.href);
    });
    if (!handoffUrls.some(url => url.includes('sportsbook.fanatics.com')) || !handoffUrls.some(url => url.includes('polymarket.us'))) {
      throw new Error('Sportsbook handoff links are missing or malformed.');
    }

    // Verify that four manually entered player-prop legs can be added and saved.
    const legs = [
      ['Boston Celtics vs New York Knicks', 'Jayson Tatum'],
      ['Chicago Bulls vs Miami Heat', 'Tyler Herro'],
      ['Dallas Mavericks vs Phoenix Suns', 'Devin Booker'],
      ['Denver Nuggets vs Los Angeles Lakers', 'Nikola Jokic']
    ];
    for (const [game, player] of legs) {
      await page.locator('#manualEntryGameName').fill(game);
      await page.locator('#manualEntryMarket').selectOption({ label: 'Player Prop' });
      await page.locator('#manualEntryPlayerName').fill(player);
      await page.locator('#manualEntryStat').selectOption({ label: 'Points' });
      await page.locator('#manualEntrySelection').fill('Over');
      await page.locator('#manualEntryPoint').fill('20.5');
      await page.locator('#manualEntryOdds').fill('-110');
      await page.locator('#addManualEntryLeg').click();
    }
    await page.locator('#buildManualSlip').click();
    await page.waitForFunction(() => /4-LEG PRACTICE SLIP SAVED/i.test(document.querySelector('#manualSlipPreview')?.textContent || ''));
    await page.waitForFunction(() => {
      const saved = JSON.parse(localStorage.getItem('obsidian_sports_practice_v1_browser-smoke-user') || '[]');
      return saved.length && saved[0].legs?.length === 4;
    });
    const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('obsidian_sports_practice_v1_browser-smoke-user') || '[]'));
    if (!saved.length || saved[0].legs?.length !== 4) throw new Error('Four-leg player-prop practice slip was not saved.');

    // Every primary navigation button must open its corresponding view.
    const navViews = await page.locator('.quick-nav-btn[data-view]:visible').evaluateAll(nodes =>
      [...new Set(nodes.map(node => node.dataset.view))].filter(view => document.getElementById('view-' + view))
    );
    for (const view of navViews) {
      await page.locator('.quick-nav-btn[data-view="' + view + '"]:visible').first().tap();
      await page.waitForFunction(viewName => document.querySelector('.quick-nav-btn[data-view="' + viewName + '"]')?.classList.contains('active'), view);
      if (view === 'intelligence') {
        await page.locator('#marketResearchRun').click();
        await page.waitForFunction(() => document.querySelector('#marketResearchResults')?.textContent.includes('Bitcoin ETF inflows accelerate'));
        const researchText = await page.locator('#marketResearchResults').textContent();
        if (!researchText.includes('COINGECKO') || !researchText.includes('ALTERNATIVE.ME') || !researchText.includes('62/100')) {
          throw new Error('Independent market metrics and attributed sentiment were not rendered.');
        }
      }
      if (view === 'admin') {
        await page.locator('#adminMemberSearch').fill('member@example.test');
        await page.locator('#adminSearchButton').click();
        await page.waitForFunction(() => document.querySelector('#adminMemberResults')?.textContent.includes('member@example.test'));
        await page.locator('#adminGrantDuration').selectOption('custom');
        await page.locator('#adminGrantCustomDays').fill('45');
        page.once('dialog', dialog => dialog.accept());
        await page.locator('#adminMemberResults [data-admin-action="grant-premium"]').click();
        await page.waitForFunction(() => !!document.querySelector('#adminMemberStatus')?.textContent.includes('45 days'));
        if (ownerGrantPayload?.email !== 'member@example.test' || ownerGrantPayload?.plan !== 'premium' || ownerGrantPayload?.duration_days !== 45) {
          throw new Error('Owner grant did not submit the selected member, tier, and 45-day duration.');
        }
      }
    }

    if (!(await page.locator('#quickAdminNav').isVisible())) throw new Error('Owner quick navigation did not appear after owner sign-in.');
    await page.locator('#quickAdminNav').tap();
    await page.waitForFunction(() => document.querySelector('#view-admin')?.classList.contains('active'));

    // The top-bar combo shortcut and its safe/risky/scalp controls must remain usable.
    await page.locator('#comboQuickOpen').tap();
    await page.waitForFunction(() => document.querySelector('#view-crypto-combo')?.classList.contains('active'));
    await page.locator('[data-combo-mode="risky"]').tap();
    await page.waitForFunction(() => /RISKY/i.test(document.querySelector('#cryptoComboModeLabel')?.textContent || ''));
    await page.locator('#cryptoComboRefresh').tap();
    if (!(await page.locator('#cryptoComboStatus').textContent()).trim()) throw new Error('Combo builder returned a blank status.');

    // Email/password sign-in must unlock the dashboard from the account gate.
    const authPage = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
    const authErrors = [];
    let signedIn = false;
    let loginRequests = 0;
    authPage.on('pageerror', error => authErrors.push(error.message));
    await authPage.addInitScript(() => {
      class MockWebSocket {
        static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 1; this.listeners = {}; setTimeout(() => this.onopen?.({ type: 'open' }), 0); }
        addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
        removeEventListener() {}
        send() {}
        close() { this.readyState = 3; this.onclose?.({ type: 'close' }); }
      }
      window.WebSocket = MockWebSocket;
    });
    await authPage.route('**/api/v1/**', async route => {
      const path = new URL(route.request().url()).pathname;
      let status = 200;
      let body = { ok: true };
      if (path === '/api/v1/auth/me') {
        if (signedIn) body = { user: { id: 'login-smoke-user', email: 'login@example.test', is_owner: false } };
        else { status = 401; body = { detail: 'Authentication required' }; }
      } else if (path === '/api/v1/auth/login' && route.request().method() === 'POST') {
        signedIn = true; loginRequests += 1; body = { ok: true, mfa_required: false };
      } else if (path === '/api/v1/auth/mfa/status') {
        body = { enabled: false };
      } else if (path === '/api/v1/auth/sessions') {
        body = { sessions: [] };
      } else if (path === '/api/v1/auth/profile') {
        body = { profile: {} };
      } else if (path === '/api/v1/snapshot') {
        body = { ok: true, signals: [], spot: [] };
      } else if (path === '/api/v1/practice/performance') {
        body = { run: null, calls: [], timeframes: {} };
      }
      await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    });
    await authPage.goto(dashboardUrl, { waitUntil: 'domcontentloaded', timeout: 45000 });
    await authPage.locator('#accountLogin input[name="email"]').fill('login@example.test');
    await authPage.locator('#accountLogin input[name="password"]').fill('NotARealPassword123!');
    const signInButton = authPage.locator('#accountLogin button[type="submit"]');
    await signInButton.scrollIntoViewIfNeeded();
    const receivesTap = await signInButton.evaluate(node => {
      const rect = node.getBoundingClientRect();
      const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      return !!hit && (hit === node || node.contains(hit));
    });
    if (!receivesTap) throw new Error('Mobile sign-in button is covered by another account element.');
    await signInButton.tap({ timeout: 15000 });
    await authPage.waitForFunction(() => document.body.classList.contains('member-authenticated'), null, { timeout: 10000 });
    if (loginRequests !== 1) throw new Error('Email sign-in button did not submit exactly one login request.');
    if (await authPage.locator('#accountModal').evaluate(node => node.classList.contains('open'))) throw new Error('Account modal remained open after successful sign-in.');
    if (authErrors.length) throw new Error('Sign-in browser JavaScript errors: ' + authErrors.join(' | '));
    await authPage.close();

    // Checkout buttons must request the selected plan and hand off to Stripe on mobile.
    const siteHost = new URL(dashboardUrl).hostname;
    await page.context().addCookies([{ name: 'obsidian_csrf', value: 'a'.repeat(64), domain: siteHost, path: '/', secure: true, sameSite: 'Lax' }]);
    let checkoutPlan = '';
    await page.route('**/api/v1/billing/checkout', async route => {
      checkoutPlan = route.request().postDataJSON()?.plan || '';
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, url: 'https://checkout.stripe.com/c/pay/cs_test_mobile_smoke' }) });
    });
    await page.route('https://checkout.stripe.com/**', route => route.fulfill({ status: 200, contentType: 'text/html', body: '<title>Stripe Checkout Mock</title>' }));
    await page.locator('#menuToggle').tap();
    await page.waitForFunction(() => document.body.classList.contains('menu-open'));
    await page.locator('#drawer .nav-item[data-view="billing"]').tap();
    await page.waitForFunction(() => document.querySelector('#view-billing')?.classList.contains('active'));
    await page.locator('#view-billing [data-billing-plan="standard"]').click();
    await page.waitForURL('https://checkout.stripe.com/**', { timeout: 8000 });
    if (checkoutPlan !== 'standard') throw new Error('Standard checkout button did not submit the Standard plan.');
    if (pageErrors.length) throw new Error('Browser JavaScript errors: ' + pageErrors.join(' | '));
    process.stdout.write('PASS: mobile layout, navigation, parlay refresh, practice slip, and Standard Stripe checkout handoff.\n');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exit(1);
});
