#!/usr/bin/env python3
"""Standalone Kalshi BTC/ETH/Gold paper bot. No real order API is implemented."""
from __future__ import annotations

import hashlib
import json
import os
import time
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

import requests
from kalshi_unified import core

API = os.getenv("KALSHI_API_BASE", "https://external-api.kalshi.com/trade-api/v2").rstrip("/")
DB_PATH = os.getenv("KALSHI_UNIFIED_DB", "kalshi_unified.sqlite3")
WEBHOOK = os.getenv("KALSHI_UNIFIED_DISCORD_WEBHOOK_URL", "").strip()
OBSIDIAN_GOLD_FEED_URL = os.getenv("OBSIDIAN_GOLD_FEED_URL", "").strip()
OBSIDIAN_GOLD_FEED_TOKEN = os.getenv("OBSIDIAN_GOLD_FEED_TOKEN", "").strip()
SCAN_SECONDS = max(3, float(os.getenv("KALSHI_SCAN_SECONDS", "5")))
CARD_SECONDS = max(15, int(os.getenv("KALSHI_CARD_UPDATE_SECONDS", "15")))
MAX_CARDS = max(1, min(8, int(os.getenv("KALSHI_MAX_CARDS", "4"))))
UNIVERSE_REFRESH_SECONDS = max(60, int(os.getenv("KALSHI_UNIVERSE_REFRESH_SECONDS", "120")))
MAX_TRACKED_MARKETS = max(10, min(100, int(os.getenv("KALSHI_MAX_TRACKED_MARKETS", "80"))))
MARKET_CACHE = []
MARKET_CACHE_AT = 0.0
HTTP = requests.Session()

HTTP.headers.update({"User-Agent": "STK-Kalshi-Paper/1.0", "Accept": "application/json"})

SPOT_CACHE = {}


def asset_spot_snapshot(asset):
    """Live underlying reference price; never used to authorize a Kalshi entry."""
    now = time.time()
    cached = SPOT_CACHE.get(asset)
    if cached and now-cached["at"] < 15:
        return cached["data"]
    result = {"price": None, "status": "SPOT FEED UNAVAILABLE", "change": None}
    try:
        if asset in ("BTC", "ETH"):
            response = HTTP.get(
                f"https://api.coinbase.com/v2/prices/{asset}-USD/spot", timeout=4
            )
            response.raise_for_status()
            price = float(response.json()["data"]["amount"])
            result = {"price": price, "status": "LIVE SPOT · COINBASE", "change": None}
        elif asset == "GOLD":
            response = HTTP.get(
                "https://xaus.com/api/v1/intraday",
                params={"symbol": "xau", "hours": 24}, timeout=5,
            )
            response.raise_for_status()
            payload = response.json()
            points = payload.get("points") or []
            state = payload.get("data_state") or {}
            price = payload.get("spot_usd_oz") or (payload.get("xau") or {}).get("price")
            if not price and points:
                price = points[-1].get("p")
            if price:
                age = state.get("age_seconds")
                fresh = state.get("status") == "fresh" and (age is None or float(age) <= 300)
                result = {"price": float(price),
                          "status": "LIVE SPOT · XAU/USD" if fresh else "SPOT PRICE · CHECK FRESHNESS",
                          "change": None}
    except Exception as exc:
        print(f"{asset} spot feed unavailable: {type(exc).__name__}: {exc}", flush=True)
    SPOT_CACHE[asset] = {"at": now, "data": result}
    return result


def utc_iso(ts=None):
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat()


def get_json(path, params=None):
    """Public market-data request with bounded backoff for exchange rate limits."""
    last_error = None
    for attempt in range(3):
        try:
            response = HTTP.get(API + path, params=params, timeout=6)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                try:
                    pause = float(retry_after) if retry_after else min(4.0, 1.0 + attempt)
                except (TypeError, ValueError):
                    pause = min(4.0, 1.0 + attempt)
                if attempt < 2:
                    time.sleep(max(0.5, min(4.0, pause)))
                    continue
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(min(3.0, 1.0 + attempt))
    if last_error:
        raise last_error
    raise RuntimeError("Kalshi market-data request failed after bounded retries")


# Narrow discovery to known BTC, ETH, and Gold series instead of paging through
# thousands of unrelated markets. These are market-data series, not order APIs.
DISCOVERY_SERIES = ("KXBTC", "KXBTCD", "KXETH", "KXETHD",
                    "KXGOLDD", "KXGOLDW", "KXGOLDMON")
DISCOVERY_PAGE_SIZE = 200
DISCOVERY_PAGES_PER_SERIES = 2


def discover_markets():
    """Discover only the requested BTC/ETH/Gold series; reject ambiguous settlement contracts."""
    candidates, seen = [], set()
    for series in DISCOVERY_SERIES:
        cursor = None
        raw_count, rejected = 0, {}
        sample = None
        for _ in range(DISCOVERY_PAGES_PER_SERIES):
            params = {"status": "open", "series_ticker": series, "limit": DISCOVERY_PAGE_SIZE,
                      "min_close_ts": int(time.time())}
            if cursor:
                params["cursor"] = cursor
            try:
                data = get_json("/markets", params)
            except Exception as exc:
                print(f"Series discovery {series} failed: {type(exc).__name__}: {exc}")
                break
            for m in data.get("markets", []):
                raw_count += 1
                if sample is None:
                    sample = {key: m.get(key) for key in ("ticker", "title", "subtitle", "yes_sub_title", "status", "close_time", "expected_expiration_time", "rules_primary")}
                ticker = str(m.get("ticker") or "")
                if not ticker or ticker in seen:
                    continue
                eligible, reason = core.contract_is_eligible(m)
                if not eligible:
                    rejected[reason] = rejected.get(reason, 0) + 1
                    continue
                asset = core.classify_asset(m)
                if asset not in ("BTC", "ETH", "GOLD"):
                    continue
                m["_asset"] = asset
                m["_display"] = " ".join(str(m.get(k) or "") for k in
                    ("title", "subtitle", "yes_sub_title", "no_sub_title")).strip()[:240]
                m["_eligibility_reason"] = reason
                candidates.append(m)
                seen.add(ticker)
            cursor = data.get("cursor")
            if not cursor:
                break
        print(f"Series {series}: {raw_count} raw · {len(rejected)} rejected by {rejected} · sample {sample}")
    print(f"Market discovery · {len(candidates)} verified BTC/ETH/Gold contracts from {len(DISCOVERY_SERIES)} targeted series")
    return candidates


def refresh_market_quotes():
    """Refresh live quotes in one bounded request; cache even an empty discovery result."""
    global MARKET_CACHE, MARKET_CACHE_AT
    now = time.time()
    if MARKET_CACHE_AT == 0.0 or now - MARKET_CACHE_AT >= UNIVERSE_REFRESH_SECONDS:
        MARKET_CACHE = discover_markets()
        # Reserve scan capacity for each requested asset so Gold cannot be crowded
        # out by the much larger BTC/ETH series.
        activity = lambda m: float(core.decimal(m.get("volume_fp"), Decimal(0)) or 0) + float(core.decimal(m.get("open_interest_fp"), Decimal(0)) or 0)
        ranked = sorted(MARKET_CACHE, key=activity, reverse=True)
        per_asset_quota = max(3, MAX_TRACKED_MARKETS // 6)
        balanced, selected_tickers = [], set()
        for asset in ("BTC", "ETH", "GOLD"):
            for market in [m for m in ranked if m.get("_asset") == asset][:per_asset_quota]:
                if market["ticker"] not in selected_tickers:
                    balanced.append(market)
                    selected_tickers.add(market["ticker"])
        for market in ranked:
            if len(balanced) >= MAX_TRACKED_MARKETS:
                break
            if market["ticker"] not in selected_tickers:
                balanced.append(market)
                selected_tickers.add(market["ticker"])
        MARKET_CACHE = balanced[:MAX_TRACKED_MARKETS]
        MARKET_CACHE_AT = now
    if not MARKET_CACHE:
        return []
    tickers = ",".join(m["ticker"] for m in MARKET_CACHE)
    print(f"Refreshing live Kalshi quotes for {len(MARKET_CACHE)} BTC/ETH/Gold contracts", flush=True)
    try:
        data = get_json("/markets", {"tickers": tickers, "limit": MAX_TRACKED_MARKETS})
    except Exception as exc:
        print(f"Live quote refresh failed: {type(exc).__name__}: {exc}", flush=True)
        return []
    latest = {m.get("ticker"): m for m in data.get("markets", [])}
    print(f"Live quote refresh returned {len(latest)} contracts", flush=True)
    refreshed = []
    for old in MARKET_CACHE:
        current = latest.get(old["ticker"])
        if not current:
            continue
        eligible, _ = core.contract_is_eligible(current)
        if not eligible:
            continue
        current["_asset"] = old["_asset"]
        current["_display"] = old["_display"]
        current["_eligibility_reason"] = old["_eligibility_reason"]
        refreshed.append(current)
    return refreshed


def evaluate(m):
    q = core.make_quote(m)
    if q is None:
        return {"action": "WAIT", "reason": "quote fields incomplete or invalid", "quote": q}
    momentum, age = core.record_sample(DB_PATH, m["ticker"], q["yes_mid"])
    performance = core.stats(DB_PATH)
    asset_stats = performance.get("by_asset", {}).get(m["_asset"], {})
    min_momentum, max_spread = 0.45, Decimal("0.04")
    # Protect an active winning run; tighten further after a weak settled run.
    if performance.get("current_initial_streak", 0) > 0 or asset_stats.get("current_initial_streak", 0) > 0:
        min_momentum, max_spread = 0.55, Decimal("0.03")
    # A 79% target is a measured performance objective, not a promised result.
    # Once there are at least 10 resolved outcomes, tighten entry quality if
    # either the overall managed record or this asset is below target.
    global_n = performance.get("managed_wins", 0) + performance.get("managed_losses", 0)
    asset_n = asset_stats.get("managed_wins", 0) + asset_stats.get("managed_losses", 0)
    global_rate = performance.get("managed_win_rate_pct")
    asset_rate = asset_stats.get("managed_win_rate_pct")
    below_target = ((global_n >= 10 and global_rate is not None and global_rate < 79) or
                    (asset_n >= 10 and asset_rate is not None and asset_rate < 79))
    if below_target:
        min_momentum, max_spread = max(min_momentum, 0.65), min(max_spread, Decimal("0.025"))
    if performance.get("current_initial_streak", 0) <= -2 or asset_stats.get("current_initial_streak", 0) <= -2:
        min_momentum, max_spread = max(min_momentum, 0.75), min(max_spread, Decimal("0.02"))
    signal = core.signal_gate(quote=q, momentum_pct=momentum, sample_age=age,
                              minimum_momentum=min_momentum, max_spread=max_spread)
    if signal.get("flip_risk") is None:
        spread_proxy = min(q["yes_spread"], q["no_spread"])
        estimated_risk = (52.0 - abs(momentum)*9.0 + float(spread_proxy)*500.0) if momentum is not None else 75.0
        signal["flip_risk"] = round(min(95.0, max(5.0, estimated_risk)), 1)
        signal["hold_strength"] = round(100.0-signal["flip_risk"], 1)
    signal["quote"] = q
    signal["asset"] = m["_asset"]
    signal["ticker"] = m["ticker"]
    # Secondary Snipe is tracked independently; it never changes the primary gate.
    signal["snipe"] = core.snipe_read(
        DB_PATH, m["ticker"], m["_asset"], q, signal.get("side")
    )
    return signal


def webhook_message_url(message_id=None):
    if not WEBHOOK.startswith("https://discord.com/api/webhooks/"):
        return None
    parts = urlsplit(WEBHOOK)
    path = parts.path.rstrip("/")
    if message_id:
        path += "/messages/" + str(message_id)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


DISCORD_MIN_INTERVAL = max(1.0, float(os.getenv("KALSHI_DISCORD_MIN_INTERVAL", "1.25")))
LAST_DISCORD_REQUEST = 0.0
DISCORD_BLOCKED_UNTIL = 0.0


def discord_request(method, url, **kwargs):
    """Serialize webhook traffic and honor Discord 429 retry windows."""
    global LAST_DISCORD_REQUEST, DISCORD_BLOCKED_UNTIL
    now = time.monotonic()
    if now < DISCORD_BLOCKED_UNTIL:
        return None
    wait = LAST_DISCORD_REQUEST + DISCORD_MIN_INTERVAL - now
    if wait > 0:
        time.sleep(wait)
    response = getattr(HTTP, method.lower())(url, **kwargs)
    LAST_DISCORD_REQUEST = time.monotonic()
    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After") or response.headers.get("X-RateLimit-Reset-After")
        try:
            seconds = float(retry_after)
        except (TypeError, ValueError):
            try:
                seconds = float(response.json().get("retry_after", 3))
            except Exception:
                seconds = 3.0
        pause = max(2.0, min(60.0, seconds + 0.5))
        DISCORD_BLOCKED_UNTIL = time.monotonic() + pause
        print(f"Discord rate limit · pausing webhook traffic for {pause:.1f}s")
    return response


def send_startup_notice():
    """Send one low-volume webhook check so the operator can confirm Discord delivery."""
    if not WEBHOOK:
        print("Discord webhook is not configured; set KALSHI_UNIFIED_DISCORD_WEBHOOK_URL.")
        return
    payload = {
        "embeds": [{
            "title": "KALSHI UNIFIED · WORKER ONLINE",
            "description": "Paper-only worker started. Checking BTC, ETH, and Gold contracts; no real orders are sent.",
            "color": 0x64748B,
            "footer": {"text": "Startup check · market scan results follow"},
            "timestamp": utc_iso(),
        }],
        "allowed_mentions": {"parse": []},
    }
    try:
        response = discord_request("POST", webhook_message_url(), params={"wait": "true"}, json=payload, timeout=10)
        if response is None:
            return
        response.raise_for_status()
        print("Discord startup notice delivered.")
    except Exception as exc:
        print(f"Discord startup notice failed: {type(exc).__name__}: {exc}")


def manage_position(m, signal):
    """Paper exit management uses executable bid, records outcomes append-only."""
    ticker = m["ticker"]
    q = signal.get("quote")
    if not q:
        return
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute("SELECT side,entry,opened_at,status,target_pct,stop_pct,max_hold_seconds FROM paper_positions WHERE ticker=? AND status='OPEN' ORDER BY opened_at DESC LIMIT 1",
                         (ticker,)).fetchone()
    if not row or row[3] != "OPEN":
        return
    side, entry_text, opened = row[:3]
    entry = core.decimal(entry_text)
    bid = q["yes_bid"] if side == "YES" else q["no_bid"]
    if entry is None or entry <= 0:
        return
    pnl_pct = float((bid-entry)/entry*100)
    age = time.time()-opened
    target = float(row[4] or 3.0)
    stop = -float(row[5] or 2.5)
    max_hold = int(row[6] or 90)
    opposite = signal.get("side") and signal.get("side") != side
    reason = None
    if pnl_pct >= target:
        reason = "paper target reached"
    elif pnl_pct <= stop:
        reason = "paper stop reached"
    elif opposite:
        reason = "qualified signal flipped; close and reassess"
    elif age >= max_hold:
        reason = "maximum paper hold time reached"
    if reason:
        if opposite:
            core.record_flip(DB_PATH, ticker, m["_asset"], side, signal["side"],
                             signal.get("entry", bid), reason)
        core.close_paper_trade(DB_PATH, ticker, bid, reason)
        if signal.get("side") and signal.get("side") != side:
            core.open_paper_trade(DB_PATH, ticker, m["_asset"], signal)


def render_card(m, s, stats):
    q = s.get("quote") or {}
    side = s.get("side")
    asset = m["_asset"]
    with sqlite3.connect(DB_PATH) as db:
        pos = db.execute(
            "SELECT side,entry,opened_at,status,target_pct,stop_pct FROM paper_positions "
            "WHERE asset=? AND status='OPEN' ORDER BY opened_at DESC LIMIT 1",
            (asset,),
        ).fetchone()
        closed = db.execute(
            "SELECT side,entry,exit_price,closed_at,pnl_pct,exit_reason FROM paper_positions "
            "WHERE asset=? AND status='CLOSED' ORDER BY closed_at DESC LIMIT 1",
            (asset,),
        ).fetchone()
    position_text = "NO OPEN PAPER POSITION"
    exit_meter = "No active position · watching live bid/ask"
    decision = f"BUY {side}" if side else "WAIT"
    if not pos and closed and time.time()-float(closed[3] or 0) <= 60:
        decision = f"SELL {closed[0]} · CLOSED"
        exit_meter = f"SELL EXECUTED · {closed[5] or 'position closed'} · {float(closed[4] or 0):+.2f}% paper P&L"
        position_text = f"{closed[0]} · entry {closed[1]} · exit {closed[2]}"
    if pos and pos[3] == "OPEN":
        held_side, entry_text, opened = pos[:3]
        entry_value = core.decimal(entry_text, Decimal("0"))
        current_bid = q.get("yes_bid") if held_side == "YES" else q.get("no_bid")
        target_value = float(pos[4] or 3.0)
        stop_value = float(pos[5] or 2.5)
        pnl_now = float((current_bid-entry_value)/entry_value*100) if entry_value and entry_value > 0 and current_bid is not None else None
        opposite = bool(side and side != held_side)
        position_text = f"{held_side} · entry ${float(entry_value):.2f} · {int(time.time()-opened)}s held"
        if pnl_now is not None:
            exit_meter = f"{pnl_now:+.2f}% P&L · target +{target_value:.1f}% · stop -{stop_value:.1f}% · sell at live bid"
            if pnl_now >= target_value or pnl_now <= -stop_value or opposite:
                decision = f"SELL {held_side}"
                trigger = "target reached" if pnl_now >= target_value else ("stop reached" if pnl_now <= -stop_value else "primary signal flipped")
                exit_meter = f"SELL REVIEW · {trigger} · {pnl_now:+.2f}% · executable bid ${float(current_bid):.2f}"
            else:
                decision = f"HOLD {held_side}"
        else:
            decision = f"HOLD {held_side} · BID UNAVAILABLE"
    spot = asset_spot_snapshot(asset)
    spot_text = (f"${spot['price']:,.2f} USD · {spot['status']}"
                 if spot.get("price") is not None else spot["status"])
    snipe = s.get("snipe") or {"side":"WAIT","strength":0,"momentum_pct":None,"status":"NO READ"}
    momentum_text = (f"{snipe['momentum_pct']:+.3f}%" if snipe.get("momentum_pct") is not None else "building")
    asset_record = stats["by_asset"][asset]
    if asset == "GOLD":
        meter_value = max(0, min(100, int(round(float(snipe.get("strength", 0) or 0)))))
        filled = max(0, min(10, int(round(meter_value / 10))))
        meter_bar = "🟩" * filled + "⬜" * (10-filled)
        snipe_side = snipe.get("side", "WAIT")
        direction = "UP" if snipe_side == "YES" else ("DOWN" if snipe_side == "NO" else None)
        if meter_value >= 80 and snipe.get("entry_eligible"):
            snipe_action = f"🔥 NASTY SNIPE · {direction}"
        elif meter_value >= 60 and direction:
            snipe_action = (f"🎯 SNIPE {direction}" if snipe.get("entry_eligible")
                            else f"👀 WATCH {direction} · confirmation needed")
        else:
            snipe_action = "⏸ NOT THERE YET · WAIT"
        horizons = snipe.get("horizons") or {}
        def movement(label):
            value = horizons.get(label)
            return f"{value:+.3f}%" if value is not None else "building"
        snipe_count = int(asset_record.get("snipe_wins", 0)) + int(asset_record.get("snipe_losses", 0))
        snipe_rate = asset_record.get("snipe_win_rate_pct")
        snipe_record = (f"{asset_record.get('snipe_wins',0)}W / {asset_record.get('snipe_losses',0)}L · "
                        f"{snipe_rate:.1f}% actual · {snipe_count} scored" if snipe_rate is not None
                        else f"Building sample · {snipe_count} scored")
        yes_bid, yes_ask = q.get("yes_bid"), q.get("yes_ask")
        no_bid, no_ask = q.get("no_bid"), q.get("no_ask")
        selected_side = snipe_side if snipe_side in ("YES", "NO") else None
        entry = q.get("yes_ask" if selected_side == "YES" else "no_ask") if selected_side else None
        spread = q.get("yes_spread" if selected_side == "YES" else "no_spread") if selected_side else None
        spot = asset_spot_snapshot("GOLD")
        spot_line = (f"**Gold spot reference:** ${spot['price']:,.2f}/oz · {spot['status']}"
                     if spot.get("price") is not None else f"**Gold spot reference:** {spot['status']}")
        gold_fields = [
            {"name": "🧭 GOLD SNIPE CALL", "value": f"**{snipe_action}**\n**{meter_value}%** setup strength\n{meter_bar}\n{snipe.get('status','Waiting for confirmation')}", "inline": False},
            {"name": "KALSHI YES · BID / ASK", "value": f"{float(yes_bid):.2f} / {float(yes_ask):.2f}" if yes_bid is not None and yes_ask is not None else "— / —", "inline": True},
            {"name": "KALSHI NO · BID / ASK", "value": f"{float(no_bid):.2f} / {float(no_ask):.2f}" if no_bid is not None and no_ask is not None else "— / —", "inline": True},
            {"name": "SNIPE ENTRY / SPREAD", "value": f"{selected_side or '—'} · ask ${float(entry):.2f} · spread ${float(spread):.2f}" if entry is not None and spread is not None else "No qualified entry quote", "inline": True},
            {"name": "⚡ MOMENTUM · 5s / 15s / 30s", "value": f"{movement('5s')}  /  {movement('15s')}  /  {movement('30s')}\nTimeframe confirmation: {snipe.get('votes',0)}/3", "inline": False},
            {"name": "📊 SNIPE RECORD", "value": f"{snipe_record}\nStreak {asset_record.get('snipe_current_streak',0)} current · {asset_record.get('snipe_best_win_streak',0)} best · target 79%", "inline": True},
            {"name": "📍 PRIMARY / PAPER POSITION", "value": f"{decision}\n{position_text}", "inline": True},
            {"name": "EXIT MONITOR", "value": exit_meter, "inline": False},
            {"name": "SETTLED GOLD RECORD", "value": f"{asset_record['wins']}W / {asset_record['losses']}L · {asset_record['win_rate_pct'] if asset_record['win_rate_pct'] is not None else '—'}% actual", "inline": True},
        ]
        rules = str(m.get("rules_primary") or "Settlement rules unavailable")[:250]
        gold_embed = {
            "title": f"🟡 KALSHI GOLD · {snipe_action}",
            "description": f"**{m['_display']}**\n`{m.get('ticker')}` · live Kalshi contract\n{spot_line}\n\n**Settlement:** {rules}",
            "color": 0xEAB308 if meter_value < 60 else (0xF97316 if meter_value < 80 else 0x22C55E),
            "fields": gold_fields,
            "footer": {"text": "ONE LIVE-UPDATING CARD · PAPER ONLY · 60%+ = VISIBLE SETUP · NOT A WIN PROBABILITY"},
            "timestamp": utc_iso(int(time.time()/CARD_SECONDS)*CARD_SECONDS),
        }
        close = m.get("close_time") or m.get("expected_expiration_time")
        if close:
            gold_embed["fields"].append({"name": "CONTRACT CLOSE", "value": str(close), "inline": True})
        return {"embeds": [gold_embed], "allowed_mentions": {"parse": []}}
    fields = [
        {"name": "UNDERLYING SPOT", "value": spot_text, "inline": False},
        {"name": "YES bid / ask", "value": f"${float(q['yes_bid']):.2f} / ${float(q['yes_ask']):.2f}" if q.get("yes_bid") is not None and q.get("yes_ask") is not None else "— / —", "inline": True},
        {"name": "NO bid / ask", "value": f"${float(q['no_bid']):.2f} / ${float(q['no_ask']):.2f}" if q.get("no_bid") is not None and q.get("no_ask") is not None else "— / —", "inline": True},
        {"name": "PRIMARY DECISION", "value": decision, "inline": True},
        {"name": "Entry / Flip risk (heuristic)", "value": f"${float(s['entry']):.2f} / {s.get('flip_risk','—')}%" if s.get("entry") is not None else f"WAIT / {s.get('flip_risk','—')}%", "inline": True},
        {"name": "Signal / Hold strength", "value": f"{s.get('signal_strength','—')} / {s.get('hold_strength','—')}% · not win probability", "inline": True},
        {"name": "POSITION", "value": position_text, "inline": False},
        {"name": "SELL / EXIT MONITOR", "value": exit_meter, "inline": False},
        {"name": "SNIPE · SECONDARY ONLY", "value": f"{snipe.get('side','WAIT')} · {snipe.get('strength',0):.1f} strength · {momentum_text} · {snipe.get('status','')}", "inline": False},
        {"name": "SNIPE YES / NO / FLIPS", "value": f"{asset_record.get('snipe_yes_reads',0)} / {asset_record.get('snipe_no_reads',0)} / {asset_record.get('snipe_flips',0)} · directional reads / flips", "inline": True},
        {"name": "SNIPE W/L · STREAK", "value": f"{asset_record.get('snipe_wins',0)}W / {asset_record.get('snipe_losses',0)}L · {asset_record.get('snipe_win_rate_pct') if asset_record.get('snipe_win_rate_pct') is not None else '—'}% · {asset_record.get('snipe_current_streak',0)} current / {asset_record.get('snipe_best_win_streak',0)} best", "inline": True},
        {"name": f"{asset} INITIAL CALL RECORD", "value": f"{asset_record['wins']}W / {asset_record['losses']}L · {asset_record['win_rate_pct'] if asset_record['win_rate_pct'] is not None else '—'}% · streak {asset_record['current_initial_streak']} · best {asset_record['best_initial_win_streak']}", "inline": True},
        {"name": "MANAGED PAPER W/L · STREAK", "value": f"{asset_record['managed_wins']}W / {asset_record['managed_losses']}L · {asset_record['managed_win_rate_pct'] if asset_record['managed_win_rate_pct'] is not None else '—'}% · {asset_record['managed_current_streak']} current / {asset_record['managed_best_win_streak']} best · avg {asset_record['managed_avg_pnl_pct'] if asset_record['managed_avg_pnl_pct'] is not None else '—'}%", "inline": True},
        {"name": "ALL-ASSET SCORECARD", "value": f"Initial {stats['wins']}W/{stats['losses']}L · {stats['win_rate_pct'] if stats['win_rate_pct'] is not None else '—'}% (goal 79%) · streak {stats['current_initial_streak']} / best {stats['best_initial_win_streak']}\nManaged {stats['managed_wins']}W/{stats['managed_losses']}L · {stats['managed_win_rate_pct'] if stats['managed_win_rate_pct'] is not None else '—'}% · streak {stats['current_managed_streak']} / best {stats['best_managed_win_streak']}\nSnipe {stats['snipe_wins']}W/{stats['snipe_losses']}L · {stats['snipe_win_rate_pct'] if stats['snipe_win_rate_pct'] is not None else '—'}% · streak {stats['current_snipe_streak']} / best {stats['best_snipe_win_streak']}", "inline": False},
    ]
    rules = str(m.get("rules_primary") or "Settlement rules unavailable")[:500]
    embed = {
        "title": f"{asset} · LIVE MARKET CARD · {decision}",
        "description": f"**{m['_display']}**\nTicker: {m.get('ticker')}\n\n{s.get('reason','')}\n\n**Settlement rules (excerpt):** {rules}",
        "color": 0x22C55E if side == "YES" else (0xEF4444 if side == "NO" else 0x64748B),
        "fields": fields,
        "footer": {"text": "LIVE MARKET DATA · PAPER EXECUTION ONLY · SNIPE IS SECONDARY · strength ≠ win probability"},
        "timestamp": utc_iso(int(time.time()/CARD_SECONDS)*CARD_SECONDS),
    }
    close = m.get("close_time") or m.get("expected_expiration_time")
    if close:
        embed["fields"].append({"name": "Contract close", "value": str(close), "inline": True})
    return {"embeds": [embed], "allowed_mentions": {"parse": []}}


def send_or_edit(m, s, stats):
    """Maintain exactly one editable Discord record card per asset."""
    payload = render_card(m, s, stats)
    packed = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(packed.encode()).hexdigest()
    asset = m["_asset"]
    card_key = f"ASSET:{asset}"
    action = payload["embeds"][0]["title"].split(" · LIVE MARKET CARD · ",1)[-1]
    prefixes = {"BTC": "KXBTC%", "ETH": "KXETH%", "GOLD": "KXGOLD%"}
    stale_ids = []
    with sqlite3.connect(DB_PATH) as db:
        row = db.execute(
            "SELECT message_id,payload_hash,updated_at,last_action FROM card_state WHERE ticker=?",
            (card_key,),
        ).fetchone()
        stale_ids = []
        if not row:
            old_rows = db.execute(
                "SELECT ticker,message_id,updated_at FROM card_state WHERE ticker LIKE ? AND message_id IS NOT NULL ORDER BY updated_at DESC",
                (prefixes[asset],),
            ).fetchall()
            message_id = old_rows[0][1] if old_rows else None
            stale_ids = [r[1] for r in old_rows[1:] if r[1] and r[1] != message_id]
            db.execute("DELETE FROM card_state WHERE ticker LIKE ?", (prefixes[asset],))
            db.execute(
                "INSERT INTO card_state(ticker,message_id,payload_hash,updated_at,last_action) VALUES(?,?,?,?,?)",
                (card_key, message_id, None, 0.0, ""),
            )
            db.commit()
            row = (message_id, None, 0.0, "")
    if row and row[1] == digest:
        return
    now = time.time()
    if row and now-row[2] < CARD_SECONDS and row[3] == action:
        return
    message_id = row[0] if row else None
    if not WEBHOOK:
        print(json.dumps({"asset": asset, "market": m["ticker"], "signal": s}, default=str))
        return
    try:
        if message_id:
            response = discord_request("PATCH", webhook_message_url(message_id), json=payload, timeout=10)
            if response is None:
                return
            if response.status_code == 404:
                message_id = None
            else:
                response.raise_for_status()
        if not message_id:
            response = discord_request("POST", webhook_message_url(), params={"wait": "true"}, json=payload, timeout=10)
            if response is None:
                return
            response.raise_for_status()
            message_id = str(response.json()["id"])
        with sqlite3.connect(DB_PATH) as db:
            db.execute(
                "INSERT INTO card_state(ticker,message_id,payload_hash,updated_at,last_action) VALUES(?,?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET message_id=excluded.message_id,payload_hash=excluded.payload_hash,updated_at=excluded.updated_at,last_action=excluded.last_action",
                (card_key, message_id, digest, now, action),
            )
            db.commit()
    except Exception as exc:
        print(f"Discord {asset} card error: {type(exc).__name__}: {exc}", flush=True)


def publish_gold_signal(m, signal, stats):
    """Publish Gold's live Kalshi contract read and audited paper record to Obsidian."""
    if not OBSIDIAN_GOLD_FEED_URL or not OBSIDIAN_GOLD_FEED_TOKEN:
        return
    quote = signal.get("quote") or {}
    if not quote:
        # Keep the dashboard honest when a Kalshi contract has a partial book:
        # display the raw available quotes, but do not manufacture an entry.
        quote = {
            "yes_bid": core.decimal(m.get("yes_bid_dollars")),
            "yes_ask": core.decimal(m.get("yes_ask_dollars")),
            "no_bid": core.decimal(m.get("no_bid_dollars")),
            "no_ask": core.decimal(m.get("no_ask_dollars")),
        }
    snipe = signal.get("snipe") or {}
    primary_side = signal.get("side")
    direction = "UP" if primary_side == "YES" else ("DOWN" if primary_side == "NO" else "WAIT")
    display_side = primary_side if primary_side in ("YES", "NO") else "YES"
    entry_bid = quote.get("yes_bid" if display_side == "YES" else "no_bid")
    entry_ask = quote.get("yes_ask" if display_side == "YES" else "no_ask")
    snipe_side = snipe.get("side")
    snipe_strength = max(0.0, min(100.0, float(snipe.get("strength", 0) or 0)))
    snipe_label = str(snipe.get("status") or "NO SNIPE")
    snipe_up = snipe_label if snipe_side == "YES" else "NO SNIPE"
    snipe_down = snipe_label if snipe_side == "NO" else "NO SNIPE"
    record = (stats.get("by_asset") or {}).get("GOLD", {})
    snipe_wins = int(record.get("snipe_wins", 0) or 0)
    snipe_losses = int(record.get("snipe_losses", 0) or 0)
    spot = asset_spot_snapshot("GOLD")
    action = "BUY " + str(primary_side) if primary_side in ("YES", "NO") else "WAIT"
    target = None
    stop = None
    if entry_ask is not None:
        target = float(entry_ask) * (1.0 + float(signal.get("target_pct", 0) or 0))
        stop = float(entry_ask) * (1.0 - float(signal.get("stop_pct", 0) or 0))
    payload = {
        "type": "signal_update",
        "asset": "GOLD",
        "timeframe": 15,
        "side": direction,
        "action": action,
        "reason": str(signal.get("reason") or "Waiting for a qualified Gold signal"),
        "venue": "KALSHI",
        "market_status": "LIVE" if quote else "WAITING",
        "received_ts": time.time(),
        "strength": float(signal.get("signal_strength", 0) or 0),
        "signal_confidence": float(signal.get("signal_strength", 0) or 0),
        "flip_risk": float(signal.get("flip_risk", 100) or 100),
        "bid": float(entry_bid) if entry_bid is not None else None,
        "ask": float(entry_ask) if entry_ask is not None else None,
        "take_profit_price": target,
        "stop_loss_price": stop,
        "contract_id": str(m.get("ticker") or ""),
        "contract_title": str(m.get("_display") or "Kalshi Gold contract"),
        "contract_close": str(m.get("close_time") or m.get("expected_expiration_time") or ""),
        "market_source": "KALSHI",
        "spot_price": float(spot["price"]) if spot.get("price") is not None else None,
        "yes_bid": float(quote["yes_bid"]) if quote.get("yes_bid") is not None else None,
        "yes_ask": float(quote["yes_ask"]) if quote.get("yes_ask") is not None else None,
        "no_bid": float(quote["no_bid"]) if quote.get("no_bid") is not None else None,
        "no_ask": float(quote["no_ask"]) if quote.get("no_ask") is not None else None,
        "snipe_up_confidence": snipe_strength if snipe_side == "YES" else 0,
        "snipe_down_confidence": snipe_strength if snipe_side == "NO" else 0,
        "snipe_up": snipe_up,
        "snipe_down": snipe_down,
        "snipe_status": snipe_label,
        "snipe_entry_eligible": bool(snipe.get("entry_eligible")),
        "gold_momentum": snipe.get("horizons") or {},
        "snipe_votes": int(snipe.get("votes", 0) or 0),
        "forecast_record": {
            "wins": int(record.get("wins", 0) or 0),
            "losses": int(record.get("losses", 0) or 0),
            "flips": 0,
            "sample": int(record.get("settled_calls", 0) or 0),
            "win_rate": record.get("win_rate_pct"),
            "current_streak": int(record.get("current_initial_streak", 0) or 0),
            "best_streak": int(record.get("best_initial_win_streak", 0) or 0),
        },
        "snipe_record": {
            "wins": snipe_wins,
            "losses": snipe_losses,
            "sample": snipe_wins + snipe_losses,
            "win_rate": record.get("snipe_win_rate_pct"),
            "current_streak": int(record.get("snipe_current_streak", 0) or 0),
            "best_streak": int(record.get("snipe_best_win_streak", 0) or 0),
        },
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "paper_only": True,
        "strength_is_probability": False,
    }
    try:
        response = HTTP.post(
            OBSIDIAN_GOLD_FEED_URL,
            headers={"X-Obsidian-Gold-Token": OBSIDIAN_GOLD_FEED_TOKEN},
            json=payload,
            timeout=4,
        )
        response.raise_for_status()
        print(f"OBSIDIAN_GOLD_PUBLISH_OK ticker={m.get('ticker')} status={response.status_code}", flush=True)
    except Exception as exc:
        print("Obsidian Gold feed publish failed: " + type(exc).__name__, flush=True)


LAST_SETTLEMENT_CHECK = 0.0
SETTLEMENT_CHECK_SECONDS = max(30, int(os.getenv("KALSHI_SETTLEMENT_CHECK_SECONDS", "60")))


def settle_pending_calls():
    """Batch-reconcile initial calls against official Kalshi settlement results."""
    global LAST_SETTLEMENT_CHECK
    now = time.time()
    if now - LAST_SETTLEMENT_CHECK < SETTLEMENT_CHECK_SECONDS:
        return
    LAST_SETTLEMENT_CHECK = now
    with sqlite3.connect(DB_PATH) as db:
        rows = db.execute("SELECT ticker FROM initial_calls WHERE settlement_result IS NULL ORDER BY created_at LIMIT 100").fetchall()
    tickers = [row[0] for row in rows]
    if not tickers:
        return
    try:
        data = get_json("/markets", {"tickers": ",".join(tickers), "limit": len(tickers)})
        for market in data.get("markets", []):
            ticker = market.get("ticker")
            result = str(market.get("result") or "").upper()
            if str(market.get("status") or "").lower() != "settled" or result not in ("YES", "NO", "VOID"):
                continue
            core.record_settlement(DB_PATH, ticker, result)
            with sqlite3.connect(DB_PATH) as db:
                pos = db.execute("SELECT side,entry,status FROM paper_positions WHERE ticker=? AND status='OPEN' ORDER BY opened_at DESC LIMIT 1",
                                 (ticker,)).fetchone()
            if pos:
                payout = core.decimal(pos[1], Decimal("0")) if result == "VOID" else (Decimal("1") if pos[0] == result else Decimal("0"))
                core.close_paper_trade(DB_PATH, ticker, payout, "official settlement")
    except Exception as exc:
        print(f"Settlement batch failed: {type(exc).__name__}: {exc}")



def main():
    core.init_ledger(DB_PATH)
    print("Kalshi legacy market radar is in read-only mode. Automatic paper entries and position management are disabled.", flush=True)
    print(f"OBSIDIAN_GOLD_PUBLISHER_CONFIGURED url={bool(OBSIDIAN_GOLD_FEED_URL)} token={bool(OBSIDIAN_GOLD_FEED_TOKEN)}", flush=True)
    # Keep the legacy contract monitor read-only; it must never open or manage trades.
    while True:
        started = time.time()
        try:
            settle_pending_calls()
            markets = refresh_market_quotes()
            all_signals = []
            for market in markets:
                signal = evaluate(market)
                all_signals.append((market, signal))
            chosen = {}
            for asset in ("BTC", "ETH", "GOLD"):
                asset_rows = [(m, sig) for m, sig in all_signals
                              if m["_asset"] == asset and (sig.get("quote") or asset == "GOLD")]
                if asset_rows:
                    chosen[asset] = max(asset_rows, key=lambda pair: (
                        1 if pair[1].get("side") else 0,
                        pair[1].get("hold_strength", 0),
                        pair[1].get("signal_strength", 0),
                        -pair[1].get("flip_risk", 100)))
            overall = core.stats(DB_PATH, include_snipe=True)
            for asset in ("BTC", "ETH", "GOLD"):
                if asset in chosen:
                    selected_market, selected_signal = chosen[asset]
                    send_or_edit(selected_market, selected_signal, overall)
                    if asset == "GOLD":
                        print(f"OBSIDIAN_GOLD_CANDIDATE ticker={selected_market.get('ticker')} quote_ready={bool(selected_signal.get('quote'))} side={selected_signal.get('side') or 'WAIT'}", flush=True)
                        publish_gold_signal(selected_market, selected_signal, overall)
            print(f"READ-ONLY monitor · no positions opened/managed · markets={len(markets)}", flush=True)
        except Exception as exc:
            print(f"Read-only scan failure: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(max(0.25, SCAN_SECONDS-(time.time()-started)))


if __name__ == "__main__":
    main()
