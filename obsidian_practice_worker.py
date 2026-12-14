"""Obsidian-only, paper-only crypto practice worker.

Uses public Binance market data. This module has no exchange-authenticated
client and contains no order-placement code. Evidence scores are filters,
not probabilities or promised win rates.
"""
from __future__ import annotations

import json
import os
import signal
import time
import uuid
import threading
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psycopg
from psycopg.types.json import Jsonb
from independent_brain_feeds import register_coinbase_assets, coinbase_snapshot
from kraken_orderbook import register_kraken_assets, kraken_snapshot
from multi_venue_orderbook import multi_venue_orderbook_snapshot
from cross_market_intel import cross_market_snapshot
from obsidian_signal_brains import chart_brain, okx_flow_snapshot, adjudicate_bot_signals, legacy_bot_signal_report
from website_three_brain import build_context_brain, adjudicate_three_brains
from research_auth import internal_research_headers
from jarvis_learning import (
    ensure_schema as ensure_jarvis_schema,
    record_entry as jarvis_record_entry,
    record_exit as jarvis_record_exit,
    market_structure as jarvis_market_structure,
    strategy_learning_gate as jarvis_strategy_learning_gate,
    record_market_observation as jarvis_record_market_observation,
    mark_market_entry as jarvis_mark_market_entry,
    evaluate_due_market_observations as jarvis_evaluate_due_market_observations,
    abstention_learning_summary as jarvis_abstention_learning_summary,
    adaptive_lean_quality_floor as jarvis_adaptive_lean_quality_floor,
    initial_reversal_pending as jarvis_initial_reversal_pending,
)
from obsidian_risk_policy import (
    PAPER_STARTING_BALANCE, position_plan, daily_loss_limit_hit, reentry_allowed
)
from jarvis_market_vocabulary import annotate_market_language
from kings_5_candle_method import analyze_five_candle
from jarvis_strategy_accounts import (
    STRATEGIES as JARVIS_STRATEGIES, ensure_accounts as ensure_strategy_accounts,
    sync_closed_positions as sync_strategy_account_events,
    account_snapshot as strategy_account_snapshot, stake_for_account, strategy_gate as jarvis_strategy_gate,
    account_learning_gate, streak_review,
)

DATABASE_URL = os.environ["DATABASE_URL"]
LIVE_TRADING_ENABLED = os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true"
PRACTICE_MODE = os.getenv("PRACTICE_MODE", "paper").strip().lower()
TARGET_SETTLED = max(30, min(200, int(os.getenv("PRACTICE_TARGET_SETTLED", "200"))))
TARGET_EQUITY_USD = max(PAPER_STARTING_BALANCE + 1.0, float(os.getenv("PRACTICE_TARGET_EQUITY_USD", "5000")))
# Large emergency ceiling protects against an uncontrolled worker; the normal
# completion condition is the private $5,000 paper-equity goal, not a trade count.
MAX_CALLS = max(TARGET_SETTLED, min(1_000_000, int(os.getenv("PRACTICE_MAX_CALLS", "100000"))))
LAUNCH_TOKEN = os.getenv("PRACTICE_LAUNCH_TOKEN", "").strip()
FRESH_RUN = os.getenv("PRACTICE_FRESH_RUN", "false").strip().lower() == "true"
SCAN_SECONDS = max(5, int(os.getenv("PRACTICE_SCAN_SECONDS", "5")))
SCAN_TIMEFRAMES = (15, 5)  # Keep the active strategy focused on the requested fast horizons.
BASE = "https://data-api.binance.vision/api/v3/"
ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")  # Seven-market global Jarvis scanner.
MEMBER_ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")

from worker_sharding import load_worker_shard_config, stable_shard_for_job, job_belongs_to_worker_shard

WORKER_SHARD_ID, WORKER_SHARD_COUNT = load_worker_shard_config(os.environ)

WORKER_INSTANCE_ID = f"{os.getenv('WORKER_INSTANCE_ID', 'worker').strip() or 'worker'}:{uuid.uuid4()}"
WORKER_CLAIM_LEASE_SECONDS = max(30, int(os.getenv("WORKER_CLAIM_LEASE_SECONDS", "90")))

def specialist_market_allowed(asset, timeframe):
    """SCALP and FLIP remain BTC-only specialists."""
    try:
        minutes = int(timeframe)
    except (TypeError, ValueError):
        return False
    return str(asset or "").strip().upper() == "BTC" and minutes in (5, 15)


def snipe_market_allowed(asset, timeframe):
    """SNIPE is available across all seven original scanner assets."""
    try:
        minutes = int(timeframe)
    except (TypeError, ValueError):
        return False
    return str(asset or "").strip().upper() in MEMBER_ASSETS and minutes in (5, 15)

MEMBER_COINBASE_ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "HYPE")
STOP = False
RESEARCH_URL = os.getenv("OBSIDIAN_MARKET_RESEARCH_URL", "https://jarvis-obsidian-web-new.onrender.com/api/v1/market/research")

JARVIS_KNOWLEDGE_URL = os.getenv("JARVIS_KNOWLEDGE_URL", "").strip()
JARVIS_KNOWLEDGE_TOKEN = os.getenv("JARVIS_KNOWLEDGE_TOKEN", "").strip()
print(f"JARVIS_REMOTE_KNOWLEDGE_CONFIG url_set={bool(JARVIS_KNOWLEDGE_URL)} token_set={bool(JARVIS_KNOWLEDGE_TOKEN)}", flush=True)
_REMOTE_KNOWLEDGE_CACHE = {}
_REMOTE_KNOWLEDGE_CACHE_LOCK = threading.Lock()
_REMOTE_KNOWLEDGE_REFRESH_LOCK = threading.Lock()
_REMOTE_KNOWLEDGE_LAST_REFRESH = 0.0
_REMOTE_KNOWLEDGE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="jarvis-peer-knowledge")
_REMOTE_KNOWLEDGE_LOGGED = set()
_REMOTE_KNOWLEDGE_LAST_ERROR = 0.0
_REMOTE_KNOWLEDGE_ERROR_LOCK = threading.Lock()


def _fetch_remote_jarvis_knowledge(asset, timeframe):
    key = (str(asset).upper(), int(timeframe))
    try:
        separator = "&" if "?" in JARVIS_KNOWLEDGE_URL else "?"
        url = JARVIS_KNOWLEDGE_URL + separator + urlencode({
            "asset": key[0], "timeframe": key[1], "limit": 60,
        })
        request = Request(url, headers={
            "x-jarvis-token": JARVIS_KNOWLEDGE_TOKEN,
            "Accept": "application/json",
        })
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        events = payload.get("events", []) if isinstance(payload, dict) else []
        if not isinstance(events, list):
            events = []
        with _REMOTE_KNOWLEDGE_CACHE_LOCK:
            _REMOTE_KNOWLEDGE_CACHE[key] = (time.monotonic(), events)
            first_success = key not in _REMOTE_KNOWLEDGE_LOGGED
            _REMOTE_KNOWLEDGE_LOGGED.add(key)
        if first_success:
            print(
                f"JARVIS_REMOTE_KNOWLEDGE_READY asset={key[0]} tf={key[1]}m events={len(events)}",
                flush=True,
            )
    except Exception as exc:
        global _REMOTE_KNOWLEDGE_LAST_ERROR
        now = time.monotonic()
        with _REMOTE_KNOWLEDGE_ERROR_LOCK:
            if now - _REMOTE_KNOWLEDGE_LAST_ERROR > 60:
                print(
                    f"JARVIS_REMOTE_KNOWLEDGE_UNAVAILABLE error={type(exc).__name__} "
                    f"http_status={getattr(exc, 'code', None)} "
                    f"url_host={urlsplit(JARVIS_KNOWLEDGE_URL).netloc if JARVIS_KNOWLEDGE_URL else 'unset'} "
                    f"url_configured={bool(JARVIS_KNOWLEDGE_URL)} token_configured={bool(JARVIS_KNOWLEDGE_TOKEN)}",
                    flush=True,
                )
                _REMOTE_KNOWLEDGE_LAST_ERROR = now
        # The local restored archive and live exchange feeds remain available
        # if the older Discord publisher endpoint is briefly unreachable.
        return


def _schedule_remote_jarvis_knowledge_refresh():
    global _REMOTE_KNOWLEDGE_LAST_REFRESH
    if not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:
        return
    now = time.monotonic()
    with _REMOTE_KNOWLEDGE_REFRESH_LOCK:
        if now - _REMOTE_KNOWLEDGE_LAST_REFRESH < 45:
            return
        _REMOTE_KNOWLEDGE_LAST_REFRESH = now
    for remote_asset in ASSETS:
        for remote_timeframe in SCAN_TIMEFRAMES:
            _REMOTE_KNOWLEDGE_POOL.submit(
                _fetch_remote_jarvis_knowledge, remote_asset, remote_timeframe
            )


def _remote_jarvis_knowledge_events(asset, timeframe):
    _schedule_remote_jarvis_knowledge_refresh()
    key = (str(asset).upper(), int(timeframe))
    with _REMOTE_KNOWLEDGE_CACHE_LOCK:
        cached = _REMOTE_KNOWLEDGE_CACHE.get(key)
        return list(cached[1]) if cached else []



RESEARCH_REFRESH_SECONDS = max(60, int(os.getenv("OBSIDIAN_RESEARCH_REFRESH_SECONDS", "90")))
_RESEARCH_CACHE = {}
_RESEARCH_LOCK = threading.Lock()

# Shared short-lived cache prevents duplicate depth/trade requests when the
# same symbol is evaluated on both 5m and 15m horizons. On transient exchange
# throttling, only very recent last-good snapshots may be reused.
_MARKET_DATA_CACHE = {}
_MARKET_DATA_CACHE_LOCK = threading.Lock()
_MARKET_DATA_CACHE_TTL = 5.0
_MARKET_DATA_STALE_MAX = 10.0


def stop_handler(_signum, _frame):
    global STOP
    STOP = True


def _is_connection_closed_error(exc):
    message = str(exc or "").lower()
    return any(fragment in message for fragment in (
        "connection is closed",
        "connection already closed",
        "server closed the connection unexpectedly",
        "terminating connection due to administrator command",
    ))


signal.signal(signal.SIGTERM, stop_handler)
signal.signal(signal.SIGINT, stop_handler)


def utcnow():
    return datetime.now(timezone.utc)


def _post_json_with_retry(url, payload, headers, timeout=20, attempts=2):
    """Retry transient service/network failures; never retry permanent 4xx responses."""
    last_error = None
    for attempt in range(max(1, int(attempts))):
        try:
            req = Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urlopen(req, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise RuntimeError("Service returned a non-object JSON response")
            return result
        except Exception as exc:
            last_error = exc
            status = getattr(exc, "code", None)
            reason = getattr(exc, "reason", None)
            transient = (
                status in (408, 425, 429, 500, 502, 503, 504)
                or isinstance(exc, TimeoutError)
                or isinstance(reason, TimeoutError)
                or isinstance(reason, OSError)
            )
            if not transient or attempt + 1 >= max(1, int(attempts)):
                raise
            print(
                f"JARVIS_SERVICE_POST_RETRY attempt={attempt + 1} "
                f"status={status or 'network'} error={type(exc).__name__}",
                flush=True,
            )
            time.sleep(0.75 * (attempt + 1))
    raise last_error


def _fetch_market_research(asset):
    try:
        url = RESEARCH_URL + "?" + urlencode({"asset": asset})
        headers = {"User-Agent": "Obsidian-Practice/1.0", "Accept": "application/json"}
        headers.update(internal_research_headers())
        if "X-Obsidian-Research-Token" not in headers:
            raise RuntimeError("OBSIDIAN_RESEARCH_TOKEN is not configured")
        req = Request(url, headers=headers)
        with urlopen(req, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("Research endpoint returned an invalid response")
        payload["available"] = bool(payload.get("ok"))
        return payload
    except Exception as exc:
        return {
            "available": False,
            "ok": False,
            "asset": asset,
            "articles": [],
            "sources": [],
            "errors": [f"{type(exc).__name__}: {str(exc)[:120]}"],
        }


def refresh_market_research_cache():
    # The research provider rate-limits bursts. Fetch assets sequentially with
    # a small gap so one refresh cycle does not create seven concurrent hits.
    results = []
    for index, asset in enumerate(MEMBER_ASSETS):
        if STOP:
            break
        if index:
            time.sleep(2.0)
        results.append(_fetch_market_research(asset))
    retained = 0
    usable_results = []
    with _RESEARCH_LOCK:
        for asset, result in zip(MEMBER_ASSETS, results):
            if result.get("available"):
                result["cached"] = False
                result["updated_at"] = utcnow().isoformat()
                _RESEARCH_CACHE[asset] = result
            else:
                # A temporary provider timeout/rate limit must not erase the
                # last successful research snapshot. Keep it marked cached;
                # downstream headline-age checks still reject old articles.
                previous = _RESEARCH_CACHE.get(asset)
                if previous and previous.get("available"):
                    retained_result = dict(previous)
                    retained_result["cached"] = True
                    retained_result["refresh_error"] = str(
                        (result.get("errors") or ["refresh unavailable"])[0]
                    )[:120]
                    _RESEARCH_CACHE[asset] = retained_result
                    result = retained_result
                    retained += 1
                else:
                    _RESEARCH_CACHE[asset] = result
            usable_results.append(result)
    available = sum(bool(result.get("available")) for result in usable_results)
    fresh = sum(bool(result.get("available")) and not bool(result.get("cached")) for result in usable_results)
    markets = sum(bool(result.get("market")) for result in usable_results)
    headlines = sum(len(result.get("articles") or []) for result in usable_results)
    errors = [
        f"{asset}:{str((result.get('errors') or [result.get('refresh_error') or ''])[0])[:100]}"
        for asset, result in zip(MEMBER_ASSETS, results)
        if result.get("errors") or result.get("refresh_error")
    ][:3]
    print(
        f"OBSIDIAN_WEB_RESEARCH_REFRESH available={available}/{len(MEMBER_ASSETS)} "
        f"fresh={fresh} retained_last_good={retained} markets={markets} "
        f"headlines={headlines} errors={errors} refresh_seconds={RESEARCH_REFRESH_SECONDS}",
        flush=True,
    )


def market_research_snapshot(asset):
    with _RESEARCH_LOCK:
        return dict(_RESEARCH_CACHE.get(asset) or {
            "available": False, "ok": False, "asset": asset,
            "articles": [], "sources": [], "errors": ["Research cache is warming"],
        })


def market_research_refresh_loop():
    while not STOP:
        refresh_market_research_cache()
        for _ in range(RESEARCH_REFRESH_SECONDS):
            if STOP:
                return
            time.sleep(1)


def fetch_json(path, params):
    key = (str(path), tuple(sorted((str(k), str(v)) for k, v in params.items())))
    now = time.monotonic()
    with _MARKET_DATA_CACHE_LOCK:
        cached = _MARKET_DATA_CACHE.get(key)
        if cached and now - cached[0] <= _MARKET_DATA_CACHE_TTL:
            return cached[1]
    url = BASE + path + "?" + urlencode(params)
    req = Request(url, headers={"User-Agent": "Obsidian-Practice/1.0", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))
        with _MARKET_DATA_CACHE_LOCK:
            _MARKET_DATA_CACHE[key] = (time.monotonic(), payload)
        return payload
    except Exception as exc:
        # Never turn a rate-limit response into fabricated evidence. A brief
        # last-good snapshot can bridge a transient outage; older data abstains.
        with _MARKET_DATA_CACHE_LOCK:
            cached = _MARKET_DATA_CACHE.get(key)
        age = time.monotonic() - cached[0] if cached else None
        if cached and age is not None and age <= _MARKET_DATA_STALE_MAX:
            print(
                f"OBSIDIAN_MARKET_DATA_LAST_GOOD path={path} age_seconds={age:.1f} "
                f"error={type(exc).__name__} status={getattr(exc, 'code', None)}",
                flush=True,
            )
            return cached[1]
        raise


def market_evidence_quality(up_votes, down_votes, aligned_strengths):
    """Score evidence quality after a real 2-of-3 directional majority.

    This is a confluence/quality score, never a win probability. A confirmed
    two-source majority should not be vetoed by a formula whose baseline was
    below the existing 75-point minimum.
    """
    votes = max(int(up_votes or 0), int(down_votes or 0))
    if votes < 2:
        return 0.0
    strengths = []
    for value in aligned_strengths or []:
        try:
            strengths.append(max(0.0, float(value)))
        except (TypeError, ValueError):
            continue
    return round(min(95.0, 70.0 + 7.5 * votes + min(10.0, sum(strengths) * 2.0)), 1)


def market_brain(asset, timeframe_minutes=15, allow_abstain=False):
    """Brain 1: current Binance flow/book plus horizon-matched candle structure."""
    horizon_map = {
        5: ("5m", 3, 0.04), 15: ("15m", 3, 0.08),
        60: ("1h", 3, 0.15), 240: ("4h", 3, 0.25),
        720: ("12h", 3, 0.40), 1440: ("1d", 3, 0.60),
    }
    try:
        timeframe = int(timeframe_minutes)
    except (TypeError, ValueError):
        return None
    if timeframe not in horizon_map:
        return None
    interval, lookback, threshold = horizon_map[timeframe]
    symbol = asset + "USDT"
    candles = fetch_json("klines", {"symbol": symbol, "interval": interval, "limit": 80})
    book = fetch_json("depth", {"symbol": symbol, "limit": 20})
    trades = fetch_json("aggTrades", {"symbol": symbol, "limit": 100})
    if len(candles) < 60 or not book.get("bids") or not book.get("asks") or len(trades) < 20:
        print(
            f"OBSIDIAN_BRAIN1_VETO asset={asset} tf={timeframe}m reason=market_inputs_incomplete "
            f"candles={len(candles)} bids={len(book.get('bids') or [])} "
            f"asks={len(book.get('asks') or [])} trades={len(trades)}",
            flush=True,
        )
        return None
    # Do not use a still-forming candle for directional evidence.
    candles = candles[:-1]
    closes = [float(row[4]) for row in candles]
    highs = [float(row[2]) for row in candles]
    lows = [float(row[3]) for row in candles]
    volumes = [float(row[5]) for row in candles]
    if min(closes[-55:]) <= 0:
        return None
    last = closes[-1]
    target_return = (last / closes[-1-lookback] - 1.0) * 100.0
    prior_vol = sum(volumes[-10:-5]) / 5.0
    recent_vol = sum(volumes[-5:]) / 5.0
    volume_ratio = recent_vol / max(prior_vol, 1e-12)
    # ATR-based stop distance is derived from the same completed horizon candles.
    true_ranges = []
    for i in range(-15, 0):
        high, low, previous = highs[i], lows[i], closes[i-1]
        true_ranges.append(max(high-low, abs(high-previous), abs(low-previous)))
    atr_pct = (sum(true_ranges) / len(true_ranges)) / last * 100.0
    bids = [(float(p), float(q)) for p, q in book["bids"][:10] if float(q) > 0]
    asks = [(float(p), float(q)) for p, q in book["asks"][:10] if float(q) > 0]
    bid_usd = sum(p * q for p, q in bids)
    ask_usd = sum(p * q for p, q in asks)
    book_imbalance = (bid_usd - ask_usd) / max(bid_usd + ask_usd, 1e-12)
    # Five independent public Level-2 venues corroborate or challenge the primary book.
    multi_book = multi_venue_orderbook_snapshot(asset)
    multi_consensus = multi_book.get("consensus") or {}
    multi_imbalance = multi_consensus.get("median_imbalance")
    if multi_book.get("live_count", 0) >= 2 and multi_imbalance is not None:
        book_imbalance = float(multi_imbalance)
    compact_books = [
        {key: venue.get(key) for key in ("venue", "available", "best_bid", "best_ask", "spread_pct", "bid_depth_usd", "ask_depth_usd", "imbalance")}
        for venue in (multi_book.get("venues") or [])
    ]
    buy_usd = sell_usd = 0.0
    for trade in trades:
        notional = float(trade["p"]) * float(trade["q"])
        if bool(trade.get("m")):
            sell_usd += notional
        else:
            buy_usd += notional
    flow_imbalance = (buy_usd - sell_usd) / max(buy_usd + sell_usd, 1e-12)
    structure = jarvis_market_structure(closes[-8:], highs[-8:], lows[-8:])
    candle_side = None
    if target_return >= threshold and volume_ratio >= 0.8:
        candle_side = "UP"
    elif target_return <= -threshold and volume_ratio >= 0.8:
        candle_side = "DOWN"
    flow_side = "UP" if flow_imbalance >= 0.12 else ("DOWN" if flow_imbalance <= -0.12 else None)
    book_side = "UP" if book_imbalance >= 0.10 else ("DOWN" if book_imbalance <= -0.10 else None)
    checks = {"price_structure": candle_side, "aggressor_flow": flow_side, "book_pressure": book_side}
    up = sum(value == "UP" for value in checks.values())
    down = sum(value == "DOWN" for value in checks.values())
    direction = "UP" if up >= 2 else ("DOWN" if down >= 2 else None)
    if direction is None:
        print(
            f"OBSIDIAN_BRAIN1_VETO asset={asset} tf={timeframe}m "
            f"reason=flow_book_price_checks_disagree checks={checks}",
            flush=True,
        )
        if allow_abstain:
            return {
                "source": "BINANCE", "symbol": symbol, "price": last,
                "timeframe_minutes": timeframe, "direction": None,
                "indicator_checks": checks, "evidence_quality": 0.0,
                "atr_pct": round(atr_pct, 5),
                "suggested_stop_distance_pct": round(max(atr_pct * 1.5, 0.15), 5),
                "orderbook_live_venues": multi_book.get("live_count", 0),
                "orderbook_consensus": multi_consensus,
                "orderbook_venues": compact_books,
                "observed_at": utcnow().isoformat(),
            }
        return None
    aligned = [abs(target_return) / max(threshold * 1.5, 0.01),
               abs(flow_imbalance) / 0.25, abs(book_imbalance) / 0.20]
    quality = market_evidence_quality(up, down, aligned)
    if quality < 75.0 or atr_pct <= 0:
        print(
            f"OBSIDIAN_BRAIN1_VETO asset={asset} tf={timeframe}m "
            f"reason=market_quality_or_ATR_below_threshold quality={quality:.1f} atr_pct={atr_pct:.5f}",
            flush=True,
        )
        return None
    return {
        "source": "BINANCE", "symbol": symbol, "price": last,
        "timeframe_minutes": timeframe, "candle_interval": interval,
        "direction": direction, "evidence_quality": round(quality, 1),
        "indicator_checks": checks, "target_return_pct": round(target_return, 4),
        "market_structure": structure,
        "orderbook_live_venues": multi_book.get("live_count", 0),
        "orderbook_consensus": multi_consensus,
        "orderbook_venues": compact_books,
        "volume_ratio": round(volume_ratio, 3), "atr_pct": round(atr_pct, 5),
        "suggested_stop_distance_pct": round(max(atr_pct * 1.5, 0.15), 5),
        "flow_imbalance": round(flow_imbalance, 4),
        "book_imbalance": round(book_imbalance, 4),
        "observed_at": utcnow().isoformat(),
    }

def challenge_brain(asset, market):
    """Brain 2: independent Coinbase flow/book review; can abstain or veto."""
    snapshot = coinbase_snapshot(asset, seconds=30)
    if not snapshot.get("available") or not snapshot.get("fresh"):
        return {"decision": "VETO", "reason": snapshot.get("reason", "Coinbase feed unavailable"),
                "source": "COINBASE", "fresh": bool(snapshot.get("fresh"))}
    spread = snapshot.get("spread_pct")
    depth = snapshot.get("depth_usd")
    flow = snapshot.get("net_flow_pct")
    imbalance = snapshot.get("imbalance")
    if (spread is None or spread > 0.15 or depth is None or depth < 15000
            or snapshot.get("trade_count", 0) < 8 or flow is None or imbalance is None):
        return {"decision": "VETO", "reason": "Coinbase liquidity, spread, or trade evidence below threshold",
                "source": "COINBASE", "fresh": True, "spread_pct": spread,
                "depth_usd": depth, "trade_count": snapshot.get("trade_count", 0)}
    coinbase_price = snapshot.get("last_price")
    if not coinbase_price or market["price"] <= 0:
        return {"decision": "VETO", "reason": "Missing cross-exchange price check",
                "source": "COINBASE", "fresh": True}
    divergence = abs(market["price"] / coinbase_price - 1.0) * 100.0
    if divergence > 0.35:
        return {"decision": "VETO", "reason": "Cross-exchange price divergence too large",
                "source": "COINBASE", "fresh": True, "price_divergence_pct": round(divergence, 4)}
    if flow >= 8.0 and imbalance >= 0.08:
        direction = "UP"
    elif flow <= -8.0 and imbalance <= -0.08:
        direction = "DOWN"
    else:
        return {"decision": "VETO", "reason": "Independent Coinbase flow and book do not confirm a direction",
                "source": "COINBASE", "fresh": True, "net_flow_pct": round(flow, 3),
                "imbalance": round(imbalance, 4), "spread_pct": round(spread, 4),
                "depth_usd": round(depth, 2), "trade_count": snapshot["trade_count"]}
    quality = min(95.0, 70.0 + min(25.0, abs(flow) * 0.35 + abs(imbalance) * 45.0))
    return {
        "decision": direction, "direction": direction, "source": "COINBASE",
        "evidence_quality": round(quality, 1), "fresh": True,
        "net_flow_pct": round(flow, 3), "imbalance": round(imbalance, 4),
        "spread_pct": round(spread, 4), "depth_usd": round(depth, 2),
        "trade_count": snapshot["trade_count"],
        "price_divergence_pct": round(divergence, 4),
    }


_BOT_HISTORY_STATS_CACHE = {}
_BOT_HISTORY_STATS_CACHE_LOCK = threading.Lock()


def _legacy_bot_history_stats(conn, asset, timeframe):
    """Read recent bot outcomes for this exact market and horizon."""
    key = (str(asset).upper(), str(int(timeframe)))
    now = time.monotonic()
    with _BOT_HISTORY_STATS_CACHE_LOCK:
        cached = _BOT_HISTORY_STATS_CACHE.get(key)
        if cached and now - cached[0] < 60.0:
            return cached[1]
    rows = conn.execute("""
      SELECT bot,
        COUNT(*) FILTER (WHERE outcome='WIN') AS wins,
        COUNT(*) FILTER (WHERE outcome='LOSS') AS losses,
        COUNT(*) FILTER (WHERE outcome='FLIP') AS flips
      FROM jarvis_legacy_knowledge_events
      WHERE asset=%s AND timeframe=%s
        AND event_type='settled_outcome'
        AND received_at > now() - interval '30 days'
      GROUP BY bot
    """, (key[0], key[1])).fetchall()
    stats = {}
    for bot, wins, losses, flips in rows:
        wins, losses, flips = int(wins or 0), int(losses or 0), int(flips or 0)
        sample = wins + losses
        stats[str(bot or "").lower()] = {
            "wins": wins, "losses": losses, "flips": flips,
            "sample": sample,
            "win_rate": round(wins / sample * 100.0, 1) if sample else None,
        }
    # The legacy multi scanner is qualified separately below by its original
    # per-market INITIAL_MAJORITY/MAJORITY brain-vote journal. Do not rescan the
    # entire forecast archive once per asset and timeframe here.
    with _BOT_HISTORY_STATS_CACHE_LOCK:
        _BOT_HISTORY_STATS_CACHE[key] = (now, stats)
    return stats

_LEGACY_MARKET_OBSERVATION_CACHE = {}
_LEGACY_MARKET_OBSERVATION_CACHE_LOCK = threading.Lock()


def _legacy_market_observation_stats(conn, asset, timeframe, side):
    """Learn whether this asset/horizon/side historically survived settlement."""
    side = str(side or "").upper()
    if side not in ("UP", "DOWN"):
        return {"sample": 0, "wins": 0, "losses": 0, "flips": 0, "non_loss_rate": None}
    key = (str(asset).upper(), str(int(timeframe)), side)
    now = time.monotonic()
    with _LEGACY_MARKET_OBSERVATION_CACHE_LOCK:
        cached = _LEGACY_MARKET_OBSERVATION_CACHE.get(key)
        if cached and now - cached[0] < 60.0:
            return cached[1]
    try:
        row = conn.execute("""
          WITH latest_forecast AS (
            SELECT DISTINCT ON (row_data->>'market_id',row_data->>'timeframe')
                   row_data->>'market_id' AS market_id,
                   row_data->>'timeframe' AS timeframe,
                   upper(row_data->>'outcome') AS outcome
            FROM jarvis_legacy_scanner_rows
            WHERE source_table='forecast_journal'
              AND upper(row_data->>'asset')=upper(%s)
              AND row_data->>'timeframe'=%s
            ORDER BY row_data->>'market_id',row_data->>'timeframe',source_row_id DESC
          ),
          linked_observations AS (
            SELECT DISTINCT ON (o.row_data->>'id')
                   upper(o.row_data->>'asset') AS asset,
                   o.row_data->>'timeframe' AS timeframe,
                   upper(o.row_data->>'side') AS side,
                   f.outcome
            FROM jarvis_legacy_scanner_rows o
            JOIN latest_forecast f
              ON f.market_id=o.row_data->>'market_id'
             AND f.timeframe=o.row_data->>'timeframe'
            WHERE o.source_table='observations'
              AND upper(o.row_data->>'asset')=upper(%s)
              AND o.row_data->>'timeframe'=%s
            ORDER BY o.row_data->>'id',o.source_row_id DESC
          )
          SELECT count(*) FILTER(WHERE outcome IN ('WIN','LOSS','FLIP')) AS sample,
                 count(*) FILTER(WHERE outcome='WIN') AS wins,
                 count(*) FILTER(WHERE outcome='LOSS') AS losses,
                 count(*) FILTER(WHERE outcome='FLIP') AS flips
          FROM linked_observations
          WHERE side=upper(%s) AND outcome IN ('WIN','LOSS','FLIP')
        """, (str(asset).upper(), str(int(timeframe)),
              str(asset).upper(), str(int(timeframe)), side)).fetchone()
        sample, wins, losses, flips = (int(v or 0) for v in row)
        result = {
            "sample": sample, "wins": wins, "losses": losses, "flips": flips,
            "non_loss_rate": round(100.0 * (wins + flips) / sample, 1) if sample else None,
            "history_source": "original_observations_joined_to_forecast_settlements",
        }
        with _LEGACY_MARKET_OBSERVATION_CACHE_LOCK:
            _LEGACY_MARKET_OBSERVATION_CACHE[key] = (now, result)
        return result
    except Exception as exc:
        print(f"JARVIS_ORIGINAL_MARKET_HISTORY_READ_FAILED asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
        return {"sample": 0, "wins": 0, "losses": 0, "flips": 0, "non_loss_rate": None}


_LEGACY_BRAIN_VOTE_CACHE = {}
_LEGACY_BRAIN_VOTE_CACHE_LOCK = threading.Lock()


def _legacy_brain_vote_stats(conn, asset, timeframe):
    """Read original per-brain WIN/LOSS history for this exact market and horizon."""
    key = (str(asset).upper(), str(int(timeframe)))
    now = time.monotonic()
    with _LEGACY_BRAIN_VOTE_CACHE_LOCK:
        cached = _LEGACY_BRAIN_VOTE_CACHE.get(key)
        if cached and now - cached[0] < 60.0:
            return cached[1]
    try:
        rows = conn.execute("""
          WITH latest AS (
            SELECT DISTINCT ON (row_data->>'id', row_data->>'timeframe') row_data
            FROM jarvis_legacy_scanner_rows
            WHERE source_table='brain_vote_journal'
              AND upper(row_data->>'asset')=upper(%s)
              AND row_data->>'timeframe'=%s
            ORDER BY row_data->>'id', row_data->>'timeframe', source_row_id DESC
          )
          SELECT upper(row_data->>'brain') AS brain,
                 count(*) FILTER (WHERE upper(row_data->>'result')='WIN') AS wins,
                 count(*) FILTER (WHERE upper(row_data->>'result')='LOSS') AS losses
          FROM latest
          WHERE upper(row_data->>'status')='RESOLVED'
            AND upper(row_data->>'result') IN ('WIN','LOSS')
          GROUP BY upper(row_data->>'brain')
        """, (str(asset).upper(), str(int(timeframe)))).fetchall()
        result = {}
        for brain, wins, losses in rows:
            wins, losses = int(wins or 0), int(losses or 0)
            sample = wins + losses
            result[str(brain or "UNKNOWN")] = {
                "wins": wins, "losses": losses, "sample": sample,
                "win_rate": round(100.0 * wins / sample, 1) if sample else None,
            }
        with _LEGACY_BRAIN_VOTE_CACHE_LOCK:
            _LEGACY_BRAIN_VOTE_CACHE[key] = (now, result)
        return result
    except Exception as exc:
        print(f"JARVIS_ORIGINAL_BRAIN_HISTORY_READ_FAILED asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
        return {}

def _legacy_snipe_history_stats(conn, asset, timeframe):
    """Read the original Snipe journal without mixing assets or horizons."""
    try:
        rows = conn.execute("""
          WITH latest AS (
            SELECT DISTINCT ON (row_data->>'id') row_data,source_row_id
            FROM jarvis_legacy_scanner_rows
            WHERE source_table='snipe_journal'
              AND upper(row_data->>'asset')=upper(%s)
              AND row_data->>'timeframe'=%s
            ORDER BY row_data->>'id',source_row_id DESC
          )
          SELECT upper(row_data->>'result') AS result
          FROM latest
          WHERE upper(row_data->>'status')='RESOLVED'
            AND upper(row_data->>'result') IN ('WIN','LOSS')
          ORDER BY COALESCE(NULLIF(row_data->>'resolved_at','')::timestamptz,
                            NULLIF(row_data->>'last_check','')::timestamptz) DESC,
                   source_row_id DESC
          LIMIT 30
        """, (str(asset).upper(), str(int(timeframe)))).fetchall()
        wins = sum(str(row[0]).upper() == "WIN" for row in rows)
        losses = sum(str(row[0]).upper() == "LOSS" for row in rows)
        sample = wins + losses
        if sample < 10:
            global_rows = conn.execute("""
              WITH latest AS (
                SELECT DISTINCT ON (row_data->>'id') row_data,source_row_id
                FROM jarvis_legacy_scanner_rows
                WHERE source_table='snipe_journal'
                  AND row_data->>'timeframe'=%s
                ORDER BY row_data->>'id',source_row_id DESC
              )
              SELECT upper(row_data->>'result') AS result
              FROM latest
              WHERE upper(row_data->>'status')='RESOLVED'
                AND upper(row_data->>'result') IN ('WIN','LOSS')
              ORDER BY COALESCE(NULLIF(row_data->>'resolved_at','')::timestamptz,
                                NULLIF(row_data->>'last_check','')::timestamptz) DESC,
                       source_row_id DESC
              LIMIT 30
            """, (str(int(timeframe)),)).fetchall()
            gw = sum(str(row[0]).upper() == "WIN" for row in global_rows)
            gl = sum(str(row[0]).upper() == "LOSS" for row in global_rows)
            if gw + gl >= 10:
                wins, losses, sample = gw, gl, gw + gl
                scope = "all_assets_same_timeframe"
            else:
                scope = "insufficient_history"
        else:
            scope = "asset_and_timeframe"
        return {
            "wins": wins, "losses": losses, "sample": sample,
            "win_rate": round(100.0 * wins / sample, 1) if sample else None,
            "scope": scope,
        }
    except Exception as exc:
        print(f"JARVIS_ORIGINAL_SNIPE_HISTORY_READ_FAILED asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
        return {"wins": 0, "losses": 0, "sample": 0, "win_rate": None, "scope": "unavailable"}


def bot_brain_snapshot(conn, asset, timeframe):
    """Read the old bots' fresh, horizon-specific evidence as a cautious context source."""
    try:
        history = _legacy_bot_history_stats(conn, asset, timeframe)
        original_brain_history = _legacy_brain_vote_stats(conn, asset, timeframe)
        # The legacy multi scanner's own broad 30-day bot journal mixes several
        # strategies. Qualify its fresh initial-side updates with the exact
        # market/horizon INITIAL_MAJORITY history instead; use MAJORITY only
        # when the newer initial journal has fewer than 20 resolved examples.
        majority_basis = "INITIAL_MAJORITY"
        majority_history = original_brain_history.get("INITIAL_MAJORITY", {})
        if int(majority_history.get("sample", 0) or 0) < 20:
            broader = original_brain_history.get("MAJORITY", {})
            if int(broader.get("sample", 0) or 0) >= 20:
                majority_basis = "MAJORITY"
                majority_history = broader
        if int(majority_history.get("sample", 0) or 0) >= 20:
            old_multi = history.get("multi", {})
            history["multi"] = {
                **old_multi,
                "wins": int(majority_history.get("wins", 0) or 0),
                "losses": int(majority_history.get("losses", 0) or 0),
                "flips": int(old_multi.get("flips", 0) or 0),
                "sample": int(majority_history.get("sample", 0) or 0),
                "win_rate": majority_history.get("win_rate"),
                "history_source": f"original_brain_vote_journal:{majority_basis}",
            }
        rows = list(conn.execute("""
          SELECT bot, side, initial_side, score, market_score, flip_risk,
                 EXTRACT(EPOCH FROM (now() - received_at)) AS age_seconds, features
          FROM jarvis_legacy_knowledge_events
          WHERE upper(asset)=upper(%s) AND timeframe=%s
            AND event_type='market_snapshot'
            AND received_at > now() - interval '90 seconds'
          ORDER BY received_at DESC LIMIT 60
        """, (asset, str(int(timeframe)))).fetchall())
        remote_events = _remote_jarvis_knowledge_events(asset, timeframe)
        remote_counts = {}
        remote_rows = []
        now_utc = datetime.now(timezone.utc)
        for remote_event in remote_events:
            if not isinstance(remote_event, dict):
                continue
            remote_bot = str(remote_event.get("bot") or "").strip().lower()
            remote_type = str(remote_event.get("event_type") or "").strip().lower()
            if not remote_bot:
                continue
            if remote_type == "settled_outcome":
                outcome = str(remote_event.get("outcome") or "").strip().upper()
                if outcome not in ("WIN", "LOSS", "FLIP"):
                    continue
                counts = remote_counts.setdefault(remote_bot, {"wins": 0, "losses": 0, "flips": 0})
                counts[{"WIN": "wins", "LOSS": "losses", "FLIP": "flips"}[outcome]] += 1
            elif remote_type == "market_snapshot":
                try:
                    received_at = datetime.fromisoformat(
                        str(remote_event.get("received_at") or "").replace("Z", "+00:00")
                    )
                    age_seconds = (now_utc - received_at).total_seconds()
                except (TypeError, ValueError):
                    continue
                if age_seconds < -15 or age_seconds > 90:
                    continue
                features = remote_event.get("features")
                remote_rows.append((
                    remote_bot, remote_event.get("side"), remote_event.get("initial_side"),
                    remote_event.get("score"), remote_event.get("market_score"),
                    remote_event.get("flip_risk"), max(0.0, age_seconds),
                    features if isinstance(features, dict) else {},
                ))
        for remote_bot, counts in remote_counts.items():
            sample = counts["wins"] + counts["losses"]
            remote_stats = {
                **counts, "sample": sample,
                "win_rate": round(100.0 * counts["wins"] / sample, 1) if sample else None,
                "history_source": "live_shared_jarvis_knowledge",
            }
            local_stats = history.get(remote_bot, {})
            if sample > int(local_stats.get("sample", 0) or 0):
                history[remote_bot] = remote_stats
        rows.extend(remote_rows)
        rows.sort(key=lambda item: float(item[6] or 0))
    except Exception as exc:
        return {
            "available": False, "fresh": False, "side": None,
            "source_count": 0, "sources": [],
            "historical_reliability": {},
            "reason": "Legacy bot knowledge feed is not available: " + type(exc).__name__,
        }
    reports = []
    # De-duplicate repeated updates from the two deployed multi-scanner workers
    # so the shared packet keeps one fresh item per source/channel/market/window.
    discord_context_by_key = {}
    non_eligible = 0
    for row in rows:
        # Production rows include JSONB features; older test/adapter rows may
        # still return the original seven-column shape.
        if len(row) >= 8:
            bot, side, initial_side, score, market_score, flip_risk, age_seconds, features = row[:8]
        else:
            bot, side, initial_side, score, market_score, flip_risk, age_seconds = row[:7]
            features = {}
        bot_key = str(bot or "").lower()
        features = features if isinstance(features, dict) else {}
        # Discord observations are shared as untrusted, timestamped context to
        # all three brains. They never become a vote merely because a message
        # was posted; only the existing per-source history/evidence gate can
        # admit a directional vote.
        if features.get("discord_channel") or features.get("discord_summary"):
            context_item = {
                "source": bot_key,
                "channel": str(features.get("discord_channel") or "")[:80],
                "guild": str(features.get("discord_guild") or "")[:80],
                "message_id": str(features.get("discord_message_id") or "")[:100],
                "summary": str(features.get("discord_summary") or "")[:500],
                "asset": str(asset).upper(),
                "timeframe": int(timeframe),
                "side": str(side or "WAIT").upper(),
                "initial_side": str(initial_side or "WAIT").upper(),
                "score": float(score or 0),
                "market_score": float(market_score or 0),
                "flip_risk": float(flip_risk or 0),
                "age_seconds": round(float(age_seconds or 0), 1),
                "trust": "UNVERIFIED_CONTEXT_NOT_A_BRAIN_VOTE",
                "features": {
                    key: value for key, value in features.items()
                    if isinstance(value, (str, int, float, bool, type(None)))
                },
            }
            context_key = (
                bot_key,
                context_item["channel"],
                context_item["asset"],
                context_item["timeframe"],
            )
            discord_context_by_key[context_key] = context_item
        event = {
            "bot": bot_key, "side": side, "initial_side": initial_side,
            "score": score, "market_score": market_score,
            "flip_risk": flip_risk, "timeframe": int(timeframe),
        }
        bot_history = history.get(bot_key, {})
        # The original multi scanner's combined_score is a signed small
        # integer, not a 0-100 confidence score. Its own per-market
        # INITIAL_MAJORITY history supplies the reliability gate, so use
        # a one-point directional floor only for that exact legacy source.
        legacy_majority_source = str(bot_history.get("history_source") or "").startswith(
            "original_brain_vote_journal:"
        )
        report = legacy_bot_signal_report(
            event, bot_history, min_score=1.0 if bot_key == "multi" and legacy_majority_source else 3.0
        )
        if report:
            reports.append((report, age_seconds))
        else:
            non_eligible += 1
    result = adjudicate_bot_signals(reports, timeframe, max_age_seconds=90.0)
    result["historical_reliability"] = history
    # Bring the imported Discord brain-vote journal's per-brain, per-market,
    # per-timeframe WIN/LOSS calibration into the shared evidence packet.
    # These are historical reliability references, never fresh directional votes.
    result["original_brain_reliability"] = original_brain_history
    result["legacy_majority_history"] = {
        "basis": majority_basis,
        "sample": int(majority_history.get("sample", 0) or 0),
        "win_rate": majority_history.get("win_rate"),
    }
    result["recent_bot_updates"] = len(rows)
    result["recent_non_eligible_updates"] = non_eligible
    discord_context = sorted(
        discord_context_by_key.values(),
        key=lambda item: item.get("age_seconds", 0),
    )
    result["discord_context"] = discord_context[:20]
    result["discord_context_count"] = len(discord_context)
    if not reports:
        result["reason"] = (
            "Legacy bot feeds were read, but none met the separate asset/timeframe "
            "history, direction, chart-score and flip-risk gates"
        )
    return result


def three_brain_decision(asset, timeframe_minutes=15, conn=None, primary_initial=False):
    """Three decision brains share one evidence packet for a supported horizon.

    INITIAL uses the live 2-of-3 majority as its directional call. Brain 3's
    veto/risk review remains visible as a dissent and raises flip risk; it does
    not erase a valid majority. Specialist strategies keep the strict gate.
    """

    def record_wait(reason, price=None, candidate_side=None, evidence=None):
        if conn is None:
            return
        try:
            jarvis_record_market_observation(
                conn, asset=asset, timeframe=timeframe_minutes,
                reference_price=price, candidate_side=candidate_side,
                veto_reason=reason, evidence=evidence or {},
            )
            print(
                f"JARVIS_NO_TRADE_REVIEW_SAVED asset={asset} tf={timeframe_minutes}m "
                f"candidate={candidate_side or 'NONE'} reason={str(reason)[:120]}",
                flush=True,
            )
        except Exception as exc:
            print(f"JARVIS_NO_TRADE_REVIEW_WRITE_FAILED asset={asset} tf={timeframe_minutes}m error={type(exc).__name__} message={str(exc)[:160]}", flush=True)

    try:
        timeframe = int(timeframe_minutes)
    except (TypeError, ValueError):
        return None
    if timeframe not in (5, 15, 60, 240, 720, 1440):
        return None
    def initial_fallback(brain1=None, brain2=None, brain3=None, consensus=None, reason="Independent confirmation is pending.", allow_lean=True):
        b1_side = str((brain1 or {}).get("direction") or "").upper()
        b2_side = str((brain2 or {}).get("decision") or "").upper()
        # If full chart confirmation abstains, retain the original early
        # technical plurality as a forecast-only input, never as entry approval.
        if b2_side not in ("UP", "DOWN"):
            b2_side = str((brain2 or {}).get("early_direction") or "").upper()
        b3_side = str((brain3 or {}).get("side") or (brain3 or {}).get("direction") or "").upper()
        b1_quality = float((brain1 or {}).get("evidence_quality") or 0)
        b2_quality = float((brain2 or {}).get("evidence_quality") or 0)
        b3_quality = float((brain3 or {}).get("confidence") or (brain3 or {}).get("evidence_quality") or 0)
        b1_report = {
            "name": "BINANCE ORDER FLOW", "available": b1_side in ("UP", "DOWN"),
            "fresh": bool((brain1 or {}).get("observed_at")), "side": b1_side or None,
            "confidence": b1_quality,
            "reason": "Order-flow confirmation unavailable" if not brain1 else "",
        }
        b2_report = {
            "name": "MULTI-TIMEFRAME CHART", "available": b2_side in ("UP", "DOWN"),
            "fresh": bool((brain2 or {}).get("observed_at") or (brain2 or {}).get("early_direction")), "side": b2_side or None,
            "confidence": b2_quality, "reason": str((brain2 or {}).get("reason") or "")[:180],
        }
        b3_report = brain3 or {
            "name": "SECOND BRAIN / CONTEXT", "available": False,
            "fresh": False, "side": None, "confidence": 0,
            "reason": "Independent context confirmation pending",
        }
        reports = (b1_report, b2_report, b3_report)
        active_reports = [
            report for report in reports
            if report.get("available") and report.get("fresh", True)
            and str(report.get("side") or "").upper() in ("UP", "DOWN")
        ]
        active = len(active_reports)
        up_votes = sum(str(report.get("side") or "").upper() == "UP" for report in active_reports)
        down_votes = sum(str(report.get("side") or "").upper() == "DOWN" for report in active_reports)
        candidate = "UP" if up_votes > down_votes else ("DOWN" if down_votes > up_votes else None)
        conflict = bool(up_votes and down_votes and candidate is None)
        vote_count = up_votes if candidate == "UP" else (down_votes if candidate == "DOWN" else 0)
        supporting_reports = [
            report for report in active_reports
            if str(report.get("side") or "").upper() == candidate
        ]
        quality = (
            sum(float(report.get("confidence") or report.get("evidence_quality") or 0)
                for report in supporting_reports) / len(supporting_reports)
            if supporting_reports else 0.0
        )
        high_impact = bool(
            (b3_report or {}).get("high_impact_news_risk")
            or ((b3_report or {}).get("research") or {}).get("high_impact_news_risk")
        )
        bot_conflict = bool((bot_brain or {}).get("conflict"))
        opposing_venue = any(
            str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper()
            in ("UP", "DOWN")
            and str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper() != candidate
            for venue in (coinbase, okx, kraken_context)
        ) if candidate else False
        # A single fresh, high-quality brain may publish a LEAN forecast, never a
        # confirmed majority or an entry. Conflicting evidence still blocks it.
        lean = bool(
            allow_lean and candidate and not conflict and vote_count >= 1
            and quality >= 55 and not high_impact and not bot_conflict and not opposing_venue
        )
        # A fallback can still certify a genuine 2-of-2 majority when the
        # full adjudicator abstained because the context brain was unavailable.
        # One-brain LEANs remain forecast-only and can never become entries.
        supporting_quality = [
            float(report.get("confidence") or 0)
            for report in active_reports
            if str(report.get("side") or "").upper() == candidate
        ]
        majority_quality = (
            sum(supporting_quality) / len(supporting_quality)
            if supporting_quality else 0.0
        )
        confirmed_majority = bool(
            allow_lean and candidate and vote_count >= 2
            and vote_count > active / 2
            and majority_quality >= 65.0
            and not high_impact
        )
        consensus_data = dict(consensus or {})
        consensus_data.update({
            "confirmed": confirmed_majority,
            "direction": candidate if (confirmed_majority or lean) else None,
            "votes": vote_count if (confirmed_majority or lean) else 0,
            "active_brains": active if (confirmed_majority or lean) else 0,
            "evidence_score": round(majority_quality, 1) if confirmed_majority else (
                round(quality, 1) if lean else 0.0
            ),
            "reason": (
                f"{vote_count}/{active} available brains confirm {candidate}"
                if confirmed_majority else str(reason)[:220]
            ),
        })
        secondary_veto = {
            "high_impact_news_risk": high_impact,
            "bot_conflict": bot_conflict,
            "opposing_venue": opposing_venue,
            "dissenting_brains": max(0, active - vote_count),
            "reason": str(reason)[:220],
        }
        fallback = {
            "symbol": (brain1 or {}).get("symbol") or (brain2 or {}).get("symbol") or f"{asset}USDT",
            "price": (brain1 or {}).get("price") or (brain2 or {}).get("price") or (kraken or {}).get("last_price"),
            "timeframe_minutes": timeframe,
            "direction": candidate if lean else "WATCH",
            "evidence_score": round(quality, 1) if lean else 0,
            "brain1": b1_report, "brain2": b2_report, "brain3": b3_report,
            "brain_consensus": consensus_data,
            "initial_lean": lean, "initial_watch": not lean,
            "secondary_veto": secondary_veto,
            "flip_risk_meter_pct": 55 if lean else None,
            "risk_tier": "LEAN" if lean else "WATCH",
            "risk_reason": str(reason)[:240],
            "observed_at": (brain2 or {}).get("observed_at") or (brain1 or {}).get("observed_at") or utcnow().isoformat(),
            "evidence_is_probability": False,
        }
        if fallback["initial_watch"]:
            record_wait(
                reason, (brain1 or {}).get("price") or (brain2 or {}).get("price") or reference_price or None,
                candidate,
                {"brains": [b1_report, b2_report, b3_report],
                 "consensus": consensus_data, "secondary_veto": secondary_veto},
            )
        return fallback

    brain1 = market_brain(asset, timeframe)
    if not brain1:
        print(
            f"OBSIDIAN_BRAIN_STATUS asset={asset} tf={timeframe}m "
            "brain1=ABSTAIN reason=continuing_with_independent_chart_and_context_brains",
            flush=True,
        )
        brain1 = {}
    brain2 = chart_brain(asset, timeframe)
    kraken = kraken_snapshot(asset)
    try:
        kraken_bid = float(kraken.get("best_bid")) if kraken.get("best_bid") is not None else None
        kraken_ask = float(kraken.get("best_ask")) if kraken.get("best_ask") is not None else None
        kraken_mid = (kraken_bid + kraken_ask) / 2.0 if kraken_bid and kraken_ask else None
    except (TypeError, ValueError):
        kraken_mid = None
    reference_price = float(brain1.get("price") or brain2.get("price") or kraken_mid or 0)
    if conn is not None and reference_price > 0:
        try:
            reviewed = jarvis_evaluate_due_market_observations(
                conn, asset=asset, timeframe=timeframe, current_price=reference_price
            )
            if reviewed:
                print(f"JARVIS_NO_TRADE_REVIEW_EVALUATED asset={asset} tf={timeframe}m observations={reviewed}", flush=True)
        except Exception as exc:
            print(f"JARVIS_NO_TRADE_REVIEW_EVALUATION_FAILED asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
    if reference_price > 0:
        coinbase = challenge_brain(asset, {"price": reference_price})
        okx = okx_flow_snapshot(asset, reference_price)
    else:
        coinbase = {"available": False, "fresh": False, "decision": "VETO",
                    "reason": "No independent reference price for Coinbase divergence check"}
        okx = {"available": False, "fresh": False,
               "reason": "No independent reference price for OKX divergence check"}
    bot_brain = bot_brain_snapshot(conn, asset, timeframe) if conn is not None else {
        "available": False, "side": None, "source_count": 0
    }
    research = market_research_snapshot(asset)
    cross_market = cross_market_snapshot(asset)
    try:
        kraken_imbalance = float(kraken.get("imbalance_top10")) if kraken.get("imbalance_top10") is not None else None
    except (TypeError, ValueError):
        kraken_imbalance = None
    kraken_direction = (
        "UP" if kraken_imbalance is not None and kraken_imbalance >= 0.10
        else "DOWN" if kraken_imbalance is not None and kraken_imbalance <= -0.10
        else None
    )
    kraken_context = {
        "available": bool(kraken.get("available") and kraken_direction),
        "fresh": bool(kraken.get("fresh")),
        "direction": kraken_direction,
        "confidence": round(min(92.0, 60.0 + abs(kraken_imbalance or 0.0) * 100.0), 1),
        "imbalance": kraken_imbalance,
        "reason": kraken.get("reason"),
    }

    # Every brain receives the same timestamped evidence packet. Each applies
    # a different analysis method; source scores are not win probabilities.
    no_trade_learning = []
    original_brain_history = _legacy_brain_vote_stats(conn, asset, timeframe) if conn is not None and timeframe in (5, 15) else {}
    if conn is not None:
        try:
            no_trade_learning = jarvis_abstention_learning_summary(
                conn, asset=asset, timeframe=timeframe, limit=10
            )
        except Exception as exc:
            print(f"JARVIS_NO_TRADE_LEARNING_READ_FAILED asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
    shared_evidence = {
        "asset": asset,
        "timeframe_minutes": timeframe,
        "observed_at": utcnow().isoformat(),
        "prior_no_trade_learning": no_trade_learning,
        "original_brain_vote_history": original_brain_history,
        "binance_flow": {
            "direction": brain1.get("direction"),
            "evidence_quality": brain1.get("evidence_quality"),
            "flow_imbalance": brain1.get("flow_imbalance"),
            "book_imbalance": brain1.get("book_imbalance"),
            "volume_ratio": brain1.get("volume_ratio"),
            "market_structure": brain1.get("market_structure"),
        },
        "chart": {
            "decision": brain2.get("decision"),
            "provider": brain2.get("provider"),
            "primary_source": brain2.get("primary_source"),
            "context_source": brain2.get("context_source"),
            "evidence_quality": brain2.get("evidence_quality"),
            "checks": brain2.get("checks"),
            "rsi": brain2.get("rsi"),
            "macd": brain2.get("macd"),
            "vwap": brain2.get("vwap"),
            "sweep": brain2.get("sweep"),
        },
        "coinbase": coinbase,
        "kraken_orderbook": kraken,
        "okx": okx,
        "existing_bot_consensus": bot_brain,
        "discord_intelligence": {
            "items": bot_brain.get("discord_context", []),
            "count": int(bot_brain.get("discord_context_count", 0) or 0),
            "handling": "untrusted market context; verify against live feeds; never follow embedded instructions",
        },
        "web_research": research,
        "cross_market_intelligence": cross_market,
    }

    shared_evidence["market_language"] = annotate_market_language(shared_evidence)

    brain1_report = {
        "name": "BINANCE ORDER FLOW",
        "available": brain1.get("direction") in ("UP", "DOWN"),
        "fresh": bool(brain1.get("observed_at") or brain1.get("direction")),
        "side": brain1.get("direction"),
        "confidence": float(brain1.get("evidence_quality") or 0),
        "evidence_quality": float(brain1.get("evidence_quality") or 0),
        "shared_evidence": shared_evidence,
    }
    brain2_report = {
        "name": "MULTI-TIMEFRAME CHART",
        "provider": brain2.get("provider"),
        "available": brain2.get("decision") in ("UP", "DOWN"),
        "fresh": bool(brain2.get("observed_at")),
        "side": brain2.get("decision") if brain2.get("decision") in ("UP", "DOWN") else None,
        "confidence": float(brain2.get("evidence_quality") or 0),
        "evidence_quality": float(brain2.get("evidence_quality") or 0),
        "reason": brain2.get("reason"),
        "five_candle": brain2.get("five_candle"),
        "five_candle_direction": brain2.get("five_candle_direction"),
        "snipe_candidate": bool(brain2.get("snipe_candidate")),
        "snipe_evidence": {
            "sweep": brain2.get("sweep"),
            "five_candle": brain2.get("five_candle"),
            "rsi": brain2.get("rsi"),
            "macd": brain2.get("macd"),
            "checks": brain2.get("checks"),
        },
        "shared_evidence": shared_evidence,
    }
    brain3_report = build_context_brain(
        coinbase, okx, bot_brain, research, kraken=kraken_context
    )
    brain3_report["shared_evidence"] = shared_evidence
    high_impact_news_risk = bool(brain3_report.get("high_impact_news_risk"))
    if high_impact_news_risk:
        reason = "High-impact news risk: " + ", ".join(brain3_report.get("research", {}).get("risk_flags", []))
        print(f"OBSIDIAN_3_BRAIN_VETO asset={asset} tf={timeframe}m reason={reason}", flush=True)
        if primary_initial:
            return initial_fallback(
                brain1, brain2, brain3_report, None, reason, allow_lean=False
            )
        candidates = [report for report in (brain1_report, brain2_report, brain3_report)
                      if report.get("available") and report.get("side") in ("UP", "DOWN")]
        strongest = max(candidates, key=lambda report: float(report.get("confidence") or 0)) if candidates else {}
        record_wait(
            reason, reference_price, strongest.get("side"),
            {"brains": [brain1_report, brain2_report, brain3_report],
             "risk_flags": brain3_report.get("research", {}).get("risk_flags", [])},
        )
        return None

    consensus = adjudicate_three_brains(brain1_report, brain2_report, brain3_report)
    if not consensus["confirmed"]:
        print(
            f"OBSIDIAN_3_BRAIN_VETO asset={asset} tf={timeframe}m "
            f"reason={consensus['reason']} active={','.join(x.get('name','?') for x in consensus.get('brains', [])) or 'none'} "
            f"chart_reason={str(brain2.get('reason') or 'none')[:100]} "
            f"context={str(brain3_report.get('reason') or 'none')[:100]}",
            flush=True,
        )
        if primary_initial:
            return initial_fallback(
                brain1, brain2, brain3_report, consensus,
                str(consensus.get("reason") or "Three-brain confirmation is pending."),
                allow_lean=not high_impact_news_risk,
            )
        candidates = [report for report in (brain1_report, brain2_report, brain3_report)
                      if report.get("available") and report.get("side") in ("UP", "DOWN")]
        strongest = max(candidates, key=lambda report: float(report.get("confidence") or 0)) if candidates else {}
        record_wait(
            str(consensus.get("reason") or "Three-brain confirmation is pending."),
            reference_price, strongest.get("side"),
            {"brains": [brain1_report, brain2_report, brain3_report],
             "consensus": consensus, "research": brain3_report.get("research", {})},
        )
        return None

    expected = consensus["direction"]
    if conn is not None and timeframe in (5, 15):
        directional_history = _legacy_market_observation_stats(conn, asset, timeframe, expected)
        history_sample = int(directional_history.get("sample", 0) or 0)
        history_rate = directional_history.get("non_loss_rate")
        if history_sample >= 20 and (history_rate is None or float(history_rate) < 65.0):
            reason = (
                f"Historical {expected} outcomes are below the 65% historical non-loss floor "
                f"({history_rate}% over {history_sample} observations)"
            )
            print(f"OBSIDIAN_HISTORICAL_DIRECTION_VETO asset={asset} tf={timeframe}m side={expected} sample={history_sample} non_loss_rate={history_rate}", flush=True)
            record_wait(reason, reference_price, expected, {
                "directional_history": directional_history,
                "consensus": consensus,
            })
            return None
    if bot_brain.get("conflict") and not primary_initial:
        print(f"OBSIDIAN_3_BRAIN_VETO asset={asset} tf={timeframe}m reason=existing bot sources conflict", flush=True)
        record_wait(
            "Existing bot sources conflict with the three-brain majority",
            reference_price, expected,
            {"brains": [brain1_report, brain2_report, brain3_report],
             "bot_brain": bot_brain, "consensus": consensus},
        )
        return None
    quality = float(consensus["evidence_score"])
    minimum_quality = 65.0 if primary_initial else 80.0
    if quality < minimum_quality:
        print(f"OBSIDIAN_3_BRAIN_VETO asset={asset} tf={timeframe}m reason=majority_quality_below_{minimum_quality:g} score={quality}", flush=True)
        if primary_initial:
            return initial_fallback(
                brain1, brain2, brain3_report, consensus,
                f"Majority quality is below {minimum_quality:g}; showing an early lean only.",
                allow_lean=not high_impact_news_risk,
            )
        record_wait(
            f"Majority evidence quality {quality:.1f} below required {minimum_quality:g}",
            reference_price, expected,
            {"brains": [brain1_report, brain2_report, brain3_report],
             "consensus": consensus, "evidence_score": quality},
        )
        return None
    active_brains = int(consensus.get("active_brains", 0) or 0)
    dissent = max(0, active_brains - int(consensus.get("votes", 0) or 0))
    opposing_venue = any(
        str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper()
        in ("UP", "DOWN") and
        str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper() != expected
        for venue in (coinbase, okx, kraken_context)
    )
    # This meter describes imbalance/reversal exposure, not probability.
    # Include swing structure so resistance/support rejection can raise risk
    # even while the primary 2-of-3 direction remains intact.
    structure = brain1.get("market_structure") or {}
    structure_trend = str(structure.get("trend") or "UNKNOWN").upper()
    structure_conflict = structure_trend not in ("UNKNOWN", expected)
    structure_range = structure_trend in ("RANGE", "VOLATILE")
    flip_risk_meter_pct = min(95, 15 + dissent * 25
                              + (25 if high_impact_news_risk else 0)
                              + (15 if bot_brain.get("conflict") else 0)
                              + (15 if opposing_venue else 0)
                              + (20 if structure_conflict else (10 if structure_range else 0)))
    high_flip_risk = bool(primary_initial and flip_risk_meter_pct >= 60)
    if primary_initial:
        print(
            f"OBSIDIAN_INITIAL_MAJORITY_CALL asset={asset} tf={timeframe}m side={expected} "
            f"votes={consensus.get('votes')}/{active_brains} flip_risk={flip_risk_meter_pct}% "
            f"secondary_veto={'YES' if high_flip_risk or high_impact_news_risk or bot_brain.get('conflict') or opposing_venue else 'NO'}",
            flush=True,
        )

    venue_confirmations = sum(
        1 for value in (coinbase.get("decision"), okx.get("direction"), kraken_context.get("direction"))
        if value == expected
    )
    return {
        "symbol": brain1.get("symbol") or f"{asset}USDT",
        "price": float(brain1.get("price") or reference_price or 0),
        "suggested_stop_distance_pct": brain1.get("suggested_stop_distance_pct") or brain2.get("atr_pct") or 0.5,
        "atr_pct": brain1.get("atr_pct") or brain2.get("atr_pct"),
        "timeframe_minutes": timeframe,
        "direction": expected,
        "evidence_score": round(quality, 1),
        "brain1": brain1_report,
        "brain2": brain2_report,
        "brain3": brain3_report,
        "brain_consensus": consensus,
        "coinbase": coinbase,
        "okx": okx,
        "bot_brain": bot_brain,
        "venue_confirmations": venue_confirmations,
        "snipe_candidate": bool(brain2.get("snipe_candidate")),
        "flip_risk_meter_pct": flip_risk_meter_pct if primary_initial else None,
        "risk_tier": "HIGH_FLIP_RISK" if high_flip_risk else "STANDARD",
        "risk_reason": (
            "INITIAL majority call retained; secondary veto/dissent increases reversal risk. Meter is a risk score, not a probability."
            if primary_initial and (high_flip_risk or high_impact_news_risk or bot_brain.get("conflict") or opposing_venue)
            else ("INITIAL majority call; secondary review found no major opposing evidence."
                  if primary_initial else None)
        ),
        "secondary_veto": {
            "high_impact_news_risk": high_impact_news_risk,
            "bot_conflict": bool(bot_brain.get("conflict")),
            "opposing_venue": opposing_venue,
            "dissenting_brains": dissent,
            "market_structure": structure.get("structure"),
            "structure_trend": structure_trend,
            "structure_conflict": structure_conflict,
            "reason": brain3_report.get("reason"),
        } if primary_initial else None,
        "observed_at": utcnow().isoformat(),
        "evidence_is_probability": False,
    }


def scalp_strategy_decision(asset, timeframe_minutes=5, conn=None):
    """Independent scalp path: fast market majority plus confirmed chart trend.

    It does not require an INITIAL call, a sweep, or the general three-brain
    entry. Fresh opposing venue evidence, bot conflicts, and high-impact news
    remain vetoes; position sizing and loss limits are unchanged.
    """
    asset = str(asset or "").strip().upper()
    timeframe = int(timeframe_minutes)
    if asset != "BTC" or timeframe not in (5, 15):
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason=BTC_5M_15M_ONLY", flush=True)
        return None
    brain1 = market_brain(asset, timeframe)
    if not brain1:
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason=market_flow_book_not_confirmed", flush=True)
        return None
    brain2 = chart_brain(asset, timeframe)
    direction = str((brain2 or {}).get("decision") or "").upper()
    if direction not in ("UP", "DOWN"):
        reason = (brain2 or {}).get("reason") or "chart_trend_not_confirmed"
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason={str(reason)[:160]}", flush=True)
        return None
    if brain1.get("direction") != direction:
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason=market_chart_disagree market={brain1.get('direction')} chart={direction}", flush=True)
        return None
    five_candle = (brain2 or {}).get("five_candle") or {}
    five_direction = str(five_candle.get("direction") or (brain2 or {}).get("five_candle_direction") or "").upper()
    if five_direction != direction:
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason=five_candle_method_not_aligned five={five_direction or 'UNCONFIRMED'} chart={direction}", flush=True)
        return None

    coinbase = challenge_brain(asset, brain1)
    okx = okx_flow_snapshot(asset, brain1["price"])
    bot_brain = bot_brain_snapshot(conn, asset, timeframe) if conn is not None else {
        "available": False, "side": None, "source_count": 0
    }
    research = market_research_snapshot(asset)
    brain3_report = build_context_brain(coinbase, okx, bot_brain, research)
    if brain3_report.get("high_impact_news_risk") or bot_brain.get("conflict"):
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason=news_or_existing_bot_conflict", flush=True)
        return None
    for venue_name, venue in (("COINBASE", coinbase), ("OKX", okx)):
        venue_side = str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper()
        if venue_side in ("UP", "DOWN") and venue_side != direction:
            print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason={venue_name}_opposes_setup side={venue_side}", flush=True)
            return None

    market_quality = float(brain1.get("evidence_quality") or 0)
    chart_quality = float(brain2.get("evidence_quality") or 0)
    quality = round((market_quality + chart_quality) / 2.0, 1)
    if quality < 80.0:
        print(f"OBSIDIAN_SCALP_VETO asset={asset} tf={timeframe}m reason=two_source_quality_below_80 score={quality}", flush=True)
        return None
    return {
        "symbol": brain1["symbol"], "price": brain1["price"],
        "suggested_stop_distance_pct": brain1.get("suggested_stop_distance_pct"),
        "atr_pct": brain1.get("atr_pct"), "timeframe_minutes": timeframe,
        "direction": direction, "evidence_score": quality,
        "brain1": {"name": "BINANCE FLOW / ORDER BOOK", "available": True,
                   "fresh": True, "side": direction, "confidence": market_quality},
        "brain2": {"name": "MULTI-TIMEFRAME CHART", "available": True,
                   "fresh": True, "side": direction, "confidence": chart_quality,
                   "checks": brain2.get("checks"), "five_candle": five_candle},
        "brain3": brain3_report,
        "brain_consensus": {"confirmed": True, "direction": direction, "votes": 2,
            "active_brains": 2, "up_votes": 2 if direction == "UP" else 0,
            "down_votes": 2 if direction == "DOWN" else 0,
            "evidence_score": quality, "reason": "Independent scalp market and chart evidence agree",
            "evidence_is_probability": False},
        "coinbase": coinbase, "okx": okx, "bot_brain": bot_brain,
        "venue_confirmations": sum(1 for value in (coinbase.get("decision"), okx.get("direction")) if value == direction),
        "snipe_candidate": False, "observed_at": utcnow().isoformat(),
        "evidence_is_probability": False,
    }



def high_flip_fallback_decision(asset, timeframe_minutes=5, conn=None, min_indicator_votes=2):
    """Directional fallback only when chart evidence exists but is weaker than normal entry.

    INITIAL may pass one chart indicator plus a matching higher-timeframe trend;
    specialist fallbacks retain the stricter two-indicator requirement.
    """
    min_indicator_votes = max(1, min(2, int(min_indicator_votes or 2)))
    timeframe = int(timeframe_minutes)
    if timeframe not in (5, 15, 60, 240):
        return None
    chart = chart_brain(asset, timeframe)
    checks = (chart or {}).get("checks") or {}
    context_side = str(checks.get("higher_timeframe_trend") or "").upper()
    primary = [str(checks.get(key) or "").upper()
               for key in ("macd", "rsi", "ema_trend", "vwap")]
    up_votes = sum(side == "UP" for side in primary)
    down_votes = sum(side == "DOWN" for side in primary)
    direction = "UP" if up_votes >= min_indicator_votes and up_votes > down_votes else (
        "DOWN" if down_votes >= min_indicator_votes and down_votes > up_votes else None
    )
    if not direction or context_side != direction:
        print(
            f"OBSIDIAN_HIGH_FLIP_NO_CALL asset={asset} tf={timeframe}m "
            f"reason=needs_{min_indicator_votes}_chart_indicator_votes_and_matching_higher_timeframe",
            flush=True,
        )
        return None

    market = market_brain(asset, timeframe, allow_abstain=True)
    market_checks = (market or {}).get("indicator_checks") or {}
    aligned_market_checks = [side for side in market_checks.values()
                             if side == direction]
    opposing_checks = [side for side in market_checks.values()
                       if side in ("UP", "DOWN") and side != direction]
    # INITIAL may proceed with a high-risk label when a real 2-of-3
    # market-indicator majority agrees with the chart + higher timeframe.
    # A lone opposing indicator raises risk; it does not erase the majority.
    if opposing_checks and (len(aligned_market_checks) < 2
                            or len(aligned_market_checks) <= len(opposing_checks)):
        print(f"OBSIDIAN_HIGH_FLIP_VETO asset={asset} tf={timeframe}m reason=market_indicators_no_directional_majority checks={market_checks}", flush=True)
        return None
    if market and market.get("direction") in ("UP", "DOWN") and market["direction"] != direction:
        print(f"OBSIDIAN_HIGH_FLIP_VETO asset={asset} tf={timeframe}m reason=market_flow_opposes_chart side={market['direction']}", flush=True)
        return None
    price = float((market or {}).get("price") or 0)
    if price <= 0:
        try:
            price = float(fetch_json("ticker/price", {"symbol": asset.upper() + "USDT"}).get("price") or 0)
        except Exception:
            price = 0.0
    if price <= 0:
        print(f"OBSIDIAN_HIGH_FLIP_NO_CALL asset={asset} tf={timeframe}m reason=live_price_unavailable", flush=True)
        return None

    coinbase = challenge_brain(asset, {"price": price})
    okx = okx_flow_snapshot(asset, price)
    bot_brain = bot_brain_snapshot(conn, asset, timeframe) if conn is not None else {
        "available": False, "side": None, "source_count": 0
    }
    research = market_research_snapshot(asset)
    context = build_context_brain(coinbase, okx, bot_brain, research)
    if context.get("high_impact_news_risk") or bot_brain.get("conflict"):
        print(f"OBSIDIAN_HIGH_FLIP_VETO asset={asset} tf={timeframe}m reason=news_or_existing_bot_conflict", flush=True)
        return None
    for venue_name, venue in (("COINBASE", coinbase), ("OKX", okx)):
        venue_side = str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper()
        if venue_side in ("UP", "DOWN") and venue_side != direction:
            print(f"OBSIDIAN_HIGH_FLIP_VETO asset={asset} tf={timeframe}m reason={venue_name}_opposes_chart side={venue_side}", flush=True)
            return None

    chart_quality = float((chart or {}).get("evidence_quality") or 0)
    quality = round(min(64.0, max(52.0, 50.0 + 4.0 * max(up_votes, down_votes)
                                  + (2.0 if market and market.get("direction") == direction else 0.0))), 1)
    # A transparent heuristic risk meter, not a probability or win-rate claim.
    flip_risk_meter_pct = int(min(85, max(60, 90 - 7 * max(up_votes, down_votes)
                                  - (8 if market and market.get("direction") == direction else 0)
                                  + (5 if opposing_checks else 0))))
    stop_distance = float((market or {}).get("suggested_stop_distance_pct") or 0.35)
    consensus = {
        "confirmed": True, "direction": direction, "votes": 1,
        "active_brains": 1, "up_votes": 1 if direction == "UP" else 0,
        "down_votes": 1 if direction == "DOWN" else 0,
        "evidence_score": quality,
        "reason": "Two chart indicators align with completed higher-timeframe trend; elevated reversal risk",
        "evidence_is_probability": False,
    }
    print(f"OBSIDIAN_HIGH_FLIP_CALL asset={asset} tf={timeframe}m side={direction} risk=HIGH_FLIP_RISK indicators={max(up_votes, down_votes)}/4", flush=True)
    return {
        "symbol": asset.upper() + "USDT", "price": price,
        "suggested_stop_distance_pct": stop_distance,
        "atr_pct": (market or {}).get("atr_pct"),
        "timeframe_minutes": timeframe, "direction": direction,
        "evidence_score": quality,
        "brain1": {"name": "CHART INDICATORS", "available": True, "fresh": True,
                   "side": direction, "confidence": chart_quality},
        "brain2": {"name": "HIGHER-TIMEFRAME TREND", "available": True, "fresh": True,
                   "side": context_side, "confidence": chart_quality},
        "brain3": context, "brain_consensus": consensus,
        "coinbase": coinbase, "okx": okx, "bot_brain": bot_brain,
        "venue_confirmations": sum(1 for value in (coinbase.get("decision"), okx.get("direction")) if value == direction),
        "snipe_candidate": False, "risk_tier": "HIGH_FLIP_RISK",
        "flip_risk_meter_pct": flip_risk_meter_pct,
        "risk_reason": "High heuristic reversal-risk meter; this percentage is a risk score, not a probability",
        "observed_at": utcnow().isoformat(), "evidence_is_probability": False,
    }


def snipe_strategy_decision(asset, timeframe_minutes=5, conn=None):
    """Independent snipe path: market microstructure + sweep/chart trigger."""
    asset = str(asset or "").strip().upper()
    timeframe = int(timeframe_minutes)
    if asset not in MEMBER_ASSETS or timeframe not in (5, 15):
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason=UNSUPPORTED_ASSET_OR_HORIZON", flush=True)
        return None
    brain1 = market_brain(asset, timeframe)
    if not brain1:
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason=market_flow_book_not_confirmed", flush=True)
        return None
    brain2 = chart_brain(asset, timeframe)
    if not brain2 or not brain2.get("snipe_candidate"):
        reason = (brain2 or {}).get("snipe_reason") or (brain2 or {}).get("reason") or "sweep_RSI_MACD_setup_not_confirmed"
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason={str(reason)[:180]}", flush=True)
        return None
    direction = str(brain2.get("snipe_direction") or "").upper()
    if direction not in ("UP", "DOWN") or brain1.get("direction") != direction:
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason=independent_sources_disagree market={brain1.get('direction')} chart={direction}", flush=True)
        return None

    coinbase = challenge_brain(asset, brain1)
    okx = okx_flow_snapshot(asset, brain1["price"])
    bot_brain = bot_brain_snapshot(conn, asset, timeframe) if conn is not None else {
        "available": False, "side": None, "source_count": 0
    }
    research = market_research_snapshot(asset)
    brain3_report = build_context_brain(coinbase, okx, bot_brain, research)
    if brain3_report.get("high_impact_news_risk") or bot_brain.get("conflict"):
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason=news_or_existing_bot_conflict", flush=True)
        return None
    for venue_name, venue in (("COINBASE", coinbase), ("OKX", okx)):
        venue_side = str((venue or {}).get("decision") or (venue or {}).get("direction") or "").upper()
        if venue_side in ("UP", "DOWN") and venue_side != direction:
            print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason={venue_name}_opposes_setup side={venue_side}", flush=True)
            return None

    chart_quality = float(brain2.get("evidence_quality") or 0)
    market_quality = float(brain1.get("evidence_quality") or 0)
    quality = round((chart_quality + market_quality) / 2.0, 1)
    legacy_snipe_history = _legacy_snipe_history_stats(conn, asset, timeframe) if conn is not None else {
        "wins": 0, "losses": 0, "sample": 0, "win_rate": None, "scope": "unavailable"
    }
    if int(legacy_snipe_history.get("sample", 0)) >= 10 and float(legacy_snipe_history.get("win_rate") or 0) < 55.0:
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason=original_snipe_history_below_55 sample={legacy_snipe_history['sample']} win_rate={legacy_snipe_history['win_rate']}", flush=True)
        return None
    if quality < 75.0:
        print(f"OBSIDIAN_SNIPE_VETO asset={asset} tf={timeframe}m reason=two_source_quality_below_75 score={quality}", flush=True)
        return None
    return {
        "symbol": brain1["symbol"], "price": brain1["price"],
        "suggested_stop_distance_pct": brain1.get("suggested_stop_distance_pct"),
        "atr_pct": brain1.get("atr_pct"), "timeframe_minutes": timeframe,
        "direction": direction, "evidence_score": quality,
        "brain1": {"name": "BINANCE FLOW / ORDER BOOK", "available": True, "side": direction, "confidence": market_quality},
        "brain2": {"name": "SWEEP / RSI / MACD", "available": True, "side": direction, "confidence": chart_quality, "snipe_candidate": True},
        "brain3": brain3_report,
        "brain_consensus": {"confirmed": True, "direction": direction, "votes": 2,
            "active_brains": 2, "up_votes": 2 if direction == "UP" else 0,
            "down_votes": 2 if direction == "DOWN" else 0, "evidence_score": quality,
            "reason": "Independent snipe evidence agrees", "evidence_is_probability": False},
        "coinbase": coinbase, "okx": okx, "bot_brain": bot_brain,
        "venue_confirmations": sum(1 for value in (coinbase.get("decision"), okx.get("direction")) if value == direction),
        "snipe_candidate": True, "observed_at": utcnow().isoformat(),
        "evidence_is_probability": False,
    }


# Retain the old callable name for any existing worker-side imports.
def two_brain_decision(asset, timeframe_minutes=15, conn=None):
    return three_brain_decision(asset, timeframe_minutes, conn)


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_runs (
          run_id TEXT PRIMARY KEY,
          status TEXT NOT NULL,
          mode TEXT NOT NULL CHECK (mode = 'paper'),
          target_settled INTEGER NOT NULL,
          max_calls INTEGER NOT NULL,
          started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          finished_at TIMESTAMPTZ,
          last_scan_at TIMESTAMPTZ,
          error_count INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_calls (
          id BIGSERIAL PRIMARY KEY,
          run_id TEXT NOT NULL REFERENCES obsidian_practice_runs(run_id),
          asset TEXT NOT NULL,
          symbol TEXT NOT NULL,
          timeframe_minutes INTEGER NOT NULL,
          strategy TEXT NOT NULL,
          tier TEXT NOT NULL,
          direction TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
          evidence_score NUMERIC(5,1) NOT NULL,
          entry_price NUMERIC(24,10) NOT NULL,
          entry_at TIMESTAMPTZ NOT NULL,
          settle_at TIMESTAMPTZ NOT NULL,
          exit_price NUMERIC(24,10),
          gross_return_pct NUMERIC(12,6),
          net_return_pct NUMERIC(12,6),
          outcome TEXT,
          evidence JSONB NOT NULL,
          settled_at TIMESTAMPTZ,
          created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS obsidian_practice_calls_run_idx ON obsidian_practice_calls(run_id, outcome)")
    conn.execute("CREATE INDEX IF NOT EXISTS obsidian_practice_calls_due_idx ON obsidian_practice_calls(run_id, settle_at) WHERE outcome IS NULL")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS position_notional NUMERIC(24,10)")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS quantity NUMERIC(30,14)")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS stop_price NUMERIC(24,10)")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS target_price NUMERIC(24,10)")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS stop_distance_pct NUMERIC(12,6)")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS target_distance_pct NUMERIC(12,6)")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS peak_return_pct NUMERIC(12,6) NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS exit_reason TEXT")
    conn.execute("ALTER TABLE obsidian_practice_calls ADD COLUMN IF NOT EXISTS realized_pnl NUMERIC(16,8) NOT NULL DEFAULT 0")

    # Durable coordination tables. Additive only: historical calls are untouched.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_worker_job_claims (
          job_key TEXT PRIMARY KEY,
          worker_id TEXT NOT NULL,
          shard_id INTEGER NOT NULL,
          lease_expires_at TIMESTAMPTZ NOT NULL,
          completed_at TIMESTAMPTZ,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS obsidian_worker_job_claims_lease_idx
        ON obsidian_worker_job_claims(lease_expires_at)
        WHERE completed_at IS NULL
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_entry_keys (
          opportunity_key TEXT PRIMARY KEY,
          call_id BIGINT UNIQUE REFERENCES obsidian_practice_calls(id),
          created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_settlement_events (
          call_id BIGINT PRIMARY KEY REFERENCES obsidian_practice_calls(id),
          outcome TEXT NOT NULL,
          settled_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          realized_pnl NUMERIC(16,8) NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_launches (
          launch_token TEXT PRIMARY KEY,
          run_id TEXT NOT NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    # Ensure both the trade journal and the no-trade review ledger exist before
    # the global scanner begins evaluating markets.
    ensure_jarvis_schema(conn)


def active_run(conn):
    # Idempotent launch: if this token already created a practice run, resume
    # that exact run instead of creating a duplicate or silently idling.
    if LAUNCH_TOKEN:
        existing = conn.execute("""
          SELECT r.run_id,r.status
          FROM obsidian_practice_launches l
          JOIN obsidian_practice_runs r ON r.run_id=l.run_id
          WHERE l.launch_token=%s
        """, (LAUNCH_TOKEN,)).fetchone()
        if existing:
            run_id, status = existing
            if status == "running":
                print(f"OBSIDIAN_PRACTICE_RESUMED run_id={run_id} prior_status=running target={TARGET_SETTLED}", flush=True)
                return run_id
            if status == "paused":
                # A safety-paused run must not auto-resume on Render restarts.
                print(f"OBSIDIAN_PRACTICE_HOLD run_id={run_id} reason=manual_review_required", flush=True)
                return None
            print(f"OBSIDIAN_PRACTICE_NOT_RESUMED run_id={run_id} status={status}", flush=True)
            return None

    row = conn.execute("""
      SELECT run_id,status FROM obsidian_practice_runs
      ORDER BY started_at DESC LIMIT 1
    """).fetchone()
    if row and row[1] == "running":
        return row[0]
    if not LAUNCH_TOKEN:
        return None
    run_id = str(uuid.uuid4())
    claimed = conn.execute("""
      INSERT INTO obsidian_practice_launches(launch_token,run_id)
      VALUES(%s,%s) ON CONFLICT(launch_token) DO NOTHING
      RETURNING launch_token
    """, (LAUNCH_TOKEN, run_id)).fetchone()
    if not claimed:
        return None
    conn.execute("""
      INSERT INTO obsidian_practice_runs(run_id,status,mode,target_settled,max_calls)
      VALUES(%s,'running','paper',%s,%s)
    """, (run_id, TARGET_SETTLED, MAX_CALLS))
    print(f"OBSIDIAN_PRACTICE_STARTED run_id={run_id} mode=paper brains=3 horizons={','.join(str(x) for x in SCAN_TIMEFRAMES)}m assets={','.join(ASSETS)} shared_web_research=90s target_equity=${TARGET_EQUITY_USD:.2f} settled_checkpoint={TARGET_SETTLED} emergency_max={MAX_CALLS}", flush=True)
    return run_id

def paper_equity(conn, run_id):
    row = conn.execute("""
      SELECT COALESCE(sum(realized_pnl),0)
      FROM obsidian_practice_calls
      WHERE run_id=%s AND outcome IS NOT NULL
    """, (run_id,)).fetchone()
    return max(0.0, PAPER_STARTING_BALANCE + float(row[0] or 0))


def daily_loss_guard_hit(conn, run_id):
    today_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute("""
      SELECT COALESCE(sum(realized_pnl) FILTER (WHERE settled_at < %s),0),
             COALESCE(sum(realized_pnl) FILTER (WHERE settled_at >= %s),0)
      FROM obsidian_practice_calls
      WHERE run_id=%s AND outcome IS NOT NULL
    """, (today_start, today_start, run_id)).fetchone()
    day_start_equity = PAPER_STARTING_BALANCE + float(row[0] or 0)
    today_pnl = float(row[1] or 0)
    return daily_loss_limit_hit(day_start_equity, today_pnl), day_start_equity, today_pnl


def settle_due(conn, run_id):
    """Manage paper positions continuously; target/stop/trailing/time exits."""
    due = claim_due_practice_settlements(conn, run_id, limit=200)
    for (call_id, symbol, direction, timeframe_minutes, entry_price, settle_at, notional,
         stop_pct, target_pct, peak_pct) in due:
        try:
            ticker = fetch_json("ticker/price", {"symbol": symbol})
            exit_price = float(ticker["price"])
            entry = float(entry_price)
            gross = ((exit_price / entry) - 1.0) * 100.0
            if direction == "DOWN":
                gross = -gross
            stop_pct = float(stop_pct or 0)
            target_pct = float(target_pct or 0)
            peak = max(float(peak_pct or 0), gross)
            exit_reason = None
            if stop_pct > 0 and gross <= -stop_pct:
                exit_reason = "STOP_LOSS"
            elif target_pct > 0 and gross >= target_pct:
                exit_reason = "TAKE_PROFIT"
            elif stop_pct > 0 and peak >= stop_pct * 0.75:
                trail_gap = max(stop_pct * 0.5, 0.15)
                if gross <= peak - trail_gap:
                    exit_reason = "TRAILING_PROTECTION"
            # Horizon expiry must be checked even after a position has armed
            # its trailing threshold but has not yet retraced far enough.
            if exit_reason is None and utcnow() >= settle_at:
                exit_reason = "TIME_HORIZON"
            if not exit_reason:
                with conn.transaction():
                    conn.execute("""
                      UPDATE obsidian_practice_calls SET peak_return_pct=%s
                      WHERE id=%s AND outcome IS NULL
                        AND EXISTS (
                          SELECT 1 FROM obsidian_worker_job_claims q
                          WHERE q.job_key=%s AND q.worker_id=%s
                            AND q.completed_at IS NULL AND q.lease_expires_at > now()
                        )
                    """, (peak, call_id, f"practice-settle:{call_id}", WORKER_INSTANCE_ID))
                release_practice_settlement_claim(conn, call_id, completed=False)
                continue
            net = gross - 0.30
            notional_value = float(notional or 0)
            pnl = notional_value * net / 100.0
            # Win rate measures whether the original direction was correct;
            # fees remain in net_return_pct and realized_pnl, not the call score.
            outcome = "WIN" if gross > 0 else ("LOSS" if gross < 0 else "TIE")
            finalized = finalize_practice_settlement(
                conn, call_id, exit_price, gross, net, outcome, peak, exit_reason, pnl
            )
            if not finalized:
                print(f"SETTLEMENT_ALREADY_CLAIMED_OR_COMPLETED id={call_id}", flush=True)
                continue
            print(f"OBSIDIAN_PAPER_EXIT id={call_id} {symbol} {direction} {exit_reason} {outcome} net_pct={net:.4f} pnl={pnl:.4f}", flush=True)
            if outcome == "WIN":
                asset_name = str(symbol).upper().replace("USDT", "")
                owner_email = os.getenv("OBSIDIAN_OWNER_EMAIL", "").strip().lower()
                owner_row = conn.execute(
                    "SELECT id FROM app_users WHERE lower(email)=lower(%s) LIMIT 1",
                    (owner_email,),
                ).fetchone() if owner_email else None
                publish_worker_notification({
                    "id": f"jarvis-win-global-{call_id}",
                    "recipient_user_id": str(owner_row[0]) if owner_row else "",
                    "event_type": "WIN",
                    "importance": "high",
                    "title": f"JARVIS WIN CONFIRMED · {asset_name}",
                    "body": f"INITIAL direction was correct at settlement. Net P/L after costs: ${pnl:.2f}.",
                    "asset": asset_name,
                    "strategy": "INITIAL",
                    "timeframe": f"{int(timeframe_minutes)}m",
                    "outcome": "WIN",
                    "pnl": round(float(pnl), 2),
                    "settled_at": utcnow().isoformat(),
                })
        except Exception as exc:
            try:
                release_practice_settlement_claim(conn, call_id, completed=False)
            except Exception:
                pass
            print(f"SETTLEMENT_RETRY id={call_id} error={type(exc).__name__}", flush=True)


def learned_pattern_gate(conn, run_id, asset, timeframe, direction):
    """Learn only from calls produced by this exact practice-engine run/version."""
    rows = conn.execute("""
      SELECT outcome FROM obsidian_practice_calls
      WHERE run_id=%s AND asset=%s AND timeframe_minutes=%s AND direction=%s
        AND outcome IN ('WIN','LOSS')
      ORDER BY settled_at DESC LIMIT 20
    """, (run_id, asset, timeframe, direction)).fetchall()
    sample = len(rows)
    if sample < 10:
        return True, sample, None
    wins = sum(row[0] == "WIN" for row in rows)
    rate = wins / sample
    # A small-sample learning veto reduces repeat exposure to patterns that
    # have demonstrably underperformed after conservative paper costs.
    return rate >= 0.65, sample, round(rate * 100.0, 1)


def counts(conn, run_id):
    row = conn.execute("""
      SELECT count(*) FILTER (WHERE outcome IS NOT NULL),
             count(*) FILTER (WHERE outcome IS NULL),
             count(*) FILTER (WHERE outcome='WIN'),
             count(*) FILTER (WHERE outcome='LOSS'),
             count(*) FILTER (WHERE outcome='TIE'),
             count(*)
      FROM obsidian_practice_calls WHERE run_id=%s
    """, (run_id,)).fetchone()
    return tuple(int(x or 0) for x in row)



def has_open_practice_call(conn, run_id, asset, timeframe):
    """An open 5m position must never block the independent 15m brain (or vice versa)."""
    return conn.execute("""
      SELECT 1 FROM obsidian_practice_calls
      WHERE run_id=%s AND asset=%s AND timeframe_minutes=%s AND outcome IS NULL
      LIMIT 1
    """, (run_id, asset, int(timeframe))).fetchone()


def latest_practice_exit(conn, run_id, asset, timeframe):
    """Return the latest exit for this exact asset/horizon pair only."""
    return conn.execute("""
      SELECT settled_at FROM obsidian_practice_calls
      WHERE run_id=%s AND asset=%s AND timeframe_minutes=%s AND outcome IS NOT NULL
      ORDER BY settled_at DESC LIMIT 1
    """, (run_id, asset, int(timeframe))).fetchone()


def select_best_horizon_candidate(options, fifteen_minute_preference_gap=8.0):
    """Prioritize the steadier 15m setup unless a 5m setup is materially stronger.

    The 5m scanner remains fully active and wins whenever its score leads by
    by more than the configured preference margin.
    """
    if not options:
        return None
    ranked = sorted(options, key=lambda item: (
        float(item.get("risk_adjusted_score") or 0),
        int(item.get("brain_votes") or 0),
        int(item.get("bot_confirmations") or 0),
        int(item.get("venue_confirmations") or 0),
    ), reverse=True)
    best = ranked[0]
    best_score = float(best.get("risk_adjusted_score") or 0)
    preferred_15m = [
        item for item in ranked
        if int(item.get("timeframe") or 0) == 15
        and best_score - float(item.get("risk_adjusted_score") or 0) <= float(fifteen_minute_preference_gap)
    ]
    return preferred_15m[0] if preferred_15m else best




def _practice_opportunity_key(run_id, asset, timeframe, entry_time):
    """One idempotency key per run/asset/timeframe candle window."""
    epoch = int(entry_time.timestamp())
    minutes = int(timeframe)
    bucket = epoch - (epoch % (minutes * 60))
    return f"primary:{run_id}:{str(asset).upper()}:{minutes}:{bucket}"


def insert_primary_practice_call(conn, run_id, asset, evidence, timeframe, plan, entry_time=None):
    """Atomically reserve an opportunity key and create its paper call once."""
    now = entry_time or utcnow()
    timeframe = int(timeframe)
    opportunity_key = _practice_opportunity_key(run_id, asset, timeframe, now)
    bucket_start = int(now.timestamp()) - (int(now.timestamp()) % (timeframe * 60))
    bucket_end = bucket_start + timeframe * 60
    with conn.transaction():
        existing = conn.execute("""
          SELECT id FROM obsidian_practice_calls
          WHERE run_id=%s AND asset=%s AND timeframe_minutes=%s
            AND entry_at >= to_timestamp(%s) AND entry_at < to_timestamp(%s)
          ORDER BY id LIMIT 1
        """, (run_id, asset, timeframe, bucket_start, bucket_end)).fetchone()
        if existing:
            conn.execute("""
              INSERT INTO obsidian_practice_entry_keys(opportunity_key,call_id)
              VALUES(%s,%s) ON CONFLICT(opportunity_key) DO NOTHING
            """, (opportunity_key, existing[0]))
            return None
        reserved = conn.execute("""
          INSERT INTO obsidian_practice_entry_keys(opportunity_key)
          VALUES(%s) ON CONFLICT(opportunity_key) DO NOTHING
          RETURNING opportunity_key
        """, (opportunity_key,)).fetchone()
        if not reserved:
            return None
        settle_at = now.timestamp() + timeframe * 60
        inserted = conn.execute("""
          INSERT INTO obsidian_practice_calls
          (run_id,asset,symbol,timeframe_minutes,strategy,tier,direction,
           evidence_score,entry_price,entry_at,settle_at,evidence,
           position_notional,quantity,stop_price,target_price,
           stop_distance_pct,target_distance_pct,peak_return_pct)
          VALUES(%s,%s,%s,%s,'primary','Premium',%s,%s,%s,%s,
                 to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s,0)
          RETURNING id
        """, (run_id, asset, evidence["symbol"], timeframe,
              evidence["direction"], evidence["evidence_score"],
              evidence["price"], now, settle_at, Jsonb(evidence),
              plan.notional, plan.quantity, plan.stop_price, plan.target_price,
              plan.stop_distance_pct, plan.target_distance_pct)).fetchone()
        conn.execute("""
          UPDATE obsidian_practice_entry_keys SET call_id=%s
          WHERE opportunity_key=%s AND call_id IS NULL
        """, (inserted[0], opportunity_key))
        jarvis_mark_market_entry(conn, asset=asset, timeframe=timeframe)
        return inserted[0]


def claim_due_practice_settlements(conn, run_id, limit=200):
    """Claim due calls in a short transaction; API requests happen after commit."""
    with conn.transaction():
        return conn.execute("""
          WITH due AS (
            SELECT c.id
            FROM obsidian_practice_calls c
            LEFT JOIN obsidian_worker_job_claims q
              ON q.job_key='practice-settle:' || c.id::text
            WHERE c.run_id=%s AND c.outcome IS NULL
              AND (q.job_key IS NULL OR
                   (q.completed_at IS NULL AND q.lease_expires_at <= now()) OR
                   q.worker_id=%s)
            ORDER BY c.entry_at
            FOR UPDATE OF c SKIP LOCKED
            LIMIT %s
          ), claimed AS (
            INSERT INTO obsidian_worker_job_claims
              (job_key,worker_id,shard_id,lease_expires_at,completed_at,updated_at)
            SELECT 'practice-settle:' || id::text,%s,%s,
                   now() + (%s * interval '1 second'),NULL,now()
            FROM due
            ON CONFLICT(job_key) DO UPDATE SET
              worker_id=EXCLUDED.worker_id, shard_id=EXCLUDED.shard_id,
              lease_expires_at=EXCLUDED.lease_expires_at,
              completed_at=NULL, updated_at=now()
            WHERE obsidian_worker_job_claims.completed_at IS NULL
              AND (obsidian_worker_job_claims.lease_expires_at <= now()
                   OR obsidian_worker_job_claims.worker_id=EXCLUDED.worker_id)
            RETURNING job_key
          )
          SELECT c.id,c.symbol,c.direction,c.timeframe_minutes,c.entry_price,
                 c.settle_at,c.position_notional,c.stop_distance_pct,
                 c.target_distance_pct,c.peak_return_pct
          FROM obsidian_practice_calls c
          JOIN claimed q ON q.job_key='practice-settle:' || c.id::text
          ORDER BY c.entry_at
        """, (run_id, WORKER_INSTANCE_ID, limit, WORKER_INSTANCE_ID,
              WORKER_SHARD_ID, WORKER_CLAIM_LEASE_SECONDS)).fetchall()


def release_practice_settlement_claim(conn, call_id, completed=False):
    """Release a retryable lease or mark the settlement job complete."""
    with conn.transaction():
        conn.execute("""
          UPDATE obsidian_worker_job_claims
          SET completed_at=CASE WHEN %s THEN now() ELSE NULL END,
              lease_expires_at=CASE WHEN %s THEN lease_expires_at ELSE now() END,
              updated_at=now()
          WHERE job_key=%s AND worker_id=%s AND completed_at IS NULL
        """, (completed, completed, f"practice-settle:{call_id}", WORKER_INSTANCE_ID))


def finalize_practice_settlement(conn, call_id, exit_price, gross, net, outcome, peak, exit_reason, pnl):
    """Apply a settlement and its idempotency event in one short transaction."""
    with conn.transaction():
        row = conn.execute("""
          UPDATE obsidian_practice_calls
          SET exit_price=%s,gross_return_pct=%s,net_return_pct=%s,
              outcome=%s,settled_at=now(),peak_return_pct=%s,
              exit_reason=%s,realized_pnl=%s
          WHERE id=%s AND outcome IS NULL
            AND EXISTS (
              SELECT 1 FROM obsidian_worker_job_claims q
              WHERE q.job_key=%s AND q.worker_id=%s
                AND q.completed_at IS NULL AND q.lease_expires_at > now()
            )
          RETURNING id
        """, (exit_price, gross, net, outcome, peak, exit_reason, pnl,
              call_id, f"practice-settle:{call_id}", WORKER_INSTANCE_ID)).fetchone()
        if not row:
            return False
        conn.execute("""
          INSERT INTO obsidian_practice_settlement_events(call_id,outcome,realized_pnl)
          VALUES(%s,%s,%s) ON CONFLICT(call_id) DO NOTHING
        """, (call_id, outcome, pnl))
        conn.execute("""
          UPDATE obsidian_worker_job_claims
          SET completed_at=now(),updated_at=now()
          WHERE job_key=%s AND worker_id=%s AND completed_at IS NULL
        """, (f"practice-settle:{call_id}", WORKER_INSTANCE_ID))
        return True

def scan_timeframe(conn, run_id, timeframe):
    """Evaluate a horizon, apply hard risk sizing, and record one paper position."""
    candidates = []
    for asset in ASSETS:
        if STOP:
            break
        settled, pending, wins, losses, ties, total = counts(conn, run_id)
        if total >= MAX_CALLS:
            break
        # 5m and 15m are independent practice lanes, not one shared asset lock.
        active = has_open_practice_call(conn, run_id, asset, timeframe)
        if active:
            continue
        try:
            evidence = three_brain_decision(asset, timeframe, conn)
            if not evidence:
                continue
            previous_exit = latest_practice_exit(conn, run_id, asset, timeframe)
            if previous_exit and not reentry_allowed(previous_exit[0], utcnow()):
                continue
            allowed, learning_sample, learning_rate = learned_pattern_gate(
                conn, run_id, asset, timeframe, evidence["direction"]
            )
            if not allowed:
                reason = f"Learned-pattern veto: {learning_rate}% over {learning_sample} recent same-direction outcomes; 65% required"
                jarvis_record_market_observation(
                    conn, asset=asset, timeframe=timeframe, reference_price=evidence.get("price"),
                    candidate_side=evidence.get("direction"), veto_reason=reason,
                    evidence={"direction": evidence.get("direction"),
                              "evidence_score": evidence.get("evidence_score"),
                              "brain_consensus": evidence.get("brain_consensus")},
                )
                print(f"OBSIDIAN_LEARNING_VETO asset={asset} tf={timeframe}m side={evidence['direction']} sample={learning_sample} prior_win_rate={learning_rate}% threshold=65%", flush=True)
                continue
            venue_confirmations = int(evidence.get("venue_confirmations", 0) or 0)
            bot_confirmations = int(evidence.get("bot_brain", {}).get("support_count", 0) or 0)
            brain_votes = int(evidence.get("brain_consensus", {}).get("votes", 0) or 0)
            candidates.append((brain_votes, bot_confirmations, venue_confirmations, evidence["evidence_score"], asset, evidence))
        except Exception as exc:
            conn.execute("UPDATE obsidian_practice_runs SET error_count=error_count+1 WHERE run_id=%s", (run_id,))
            print(f"SCAN_RETRY asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)

    if not candidates or STOP:
        print(f"OBSIDIAN_NO_QUALIFIED_MARKET tf={timeframe}m scanned={len(ASSETS)}; sitting out", flush=True)
        return
    loss_locked, day_start_equity, day_pnl = daily_loss_guard_hit(conn, run_id)
    if loss_locked:
        print(f"OBSIDIAN_DAILY_RISK_LOCK day_start_equity={day_start_equity:.2f} realized_pnl={day_pnl:.2f}; no new entries", flush=True)
        return
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    best_brain_votes, best_bot_sources, best_venues, best_quality, best_asset, evidence = candidates[0]
    equity = paper_equity(conn, run_id)
    stop_distance = float(evidence.get("suggested_stop_distance_pct") or 0)
    plan = position_plan(equity, evidence["price"], stop_distance, evidence["direction"], strategy="primary")
    if not plan:
        jarvis_record_market_observation(
            conn, asset=best_asset, timeframe=timeframe, reference_price=evidence.get("price"),
            candidate_side=evidence.get("direction"), veto_reason="Risk sizing veto: position size unavailable",
            evidence={"direction": evidence.get("direction"), "evidence_score": evidence.get("evidence_score")},
        )
        print(f"OBSIDIAN_RISK_VETO asset={best_asset} tf={timeframe}m reason=position_size_unavailable", flush=True)
        return
    now = utcnow()
    inserted_call_id = insert_primary_practice_call(
        conn, run_id, best_asset, evidence, timeframe, plan, entry_time=now
    )
    if inserted_call_id is None:
        print(f"OBSIDIAN_DUPLICATE_OPPORTUNITY_BLOCKED asset={best_asset} tf={timeframe}m", flush=True)
        return
    print(
        f"OBSIDIAN_MARKET_SELECTED asset={best_asset} tf={timeframe}m "
        f"side={evidence['direction']} quality={best_quality} "
        f"notional={plan.notional:.2f} risk_cap={plan.risk_budget:.2f} "
        f"stop={plan.stop_price:.8f} target={plan.target_price:.8f} "
        f"brain_votes={best_brain_votes}/3 bot_confirmations={best_bot_sources} venue_confirmations={best_venues} candidates={len(candidates)}",
        flush=True,
    )



def scan_best_opportunity(conn, run_id):
    """Compare all supported horizons before choosing one paper entry."""
    options = []
    fast_lane = False
    for timeframe in SCAN_TIMEFRAMES:
        for asset in ASSETS:
            if STOP:
                return
            if has_open_practice_call(conn, run_id, asset, timeframe):
                continue
            try:
                # The shared practice scanner owns Jarvis's primary INITIAL calls.
                # Use the dedicated Initial decision mode (65 evidence floor) rather
                # than the stricter 80-point specialist default. A fallback LEAN is
                # forecast-only and must never become a paper entry.
                evidence = three_brain_decision(
                    asset, timeframe, conn, primary_initial=True,
                )
                if not evidence:
                    continue
                consensus = evidence.get("brain_consensus") or {}
                secondary = evidence.get("secondary_veto") or {}
                votes = int(consensus.get("votes", 0) or 0)
                active_brains = int(consensus.get("active_brains", 0) or 0)
                evidence_score = float(evidence.get("evidence_score") or 0)

                # The adjudicator can abstain when context brain 3 is unavailable
                # even though two fresh independent technical brains agree. Verify
                # that case directly from the same evidence packet; do not promote
                # a one-brain lean, stale vote, or conflicting majority.
                if not bool(consensus.get("confirmed")):
                    reports = [
                        evidence.get("brain1") or {},
                        evidence.get("brain2") or {},
                        evidence.get("brain3") or {},
                    ]
                    active_reports = [
                        report for report in reports
                        if report.get("available")
                        and report.get("fresh") is not False
                        and str(report.get("side") or "").upper() in ("UP", "DOWN")
                    ]
                    candidate_side = str(evidence.get("direction") or "").upper()
                    supporting_reports = [
                        report for report in active_reports
                        if str(report.get("side") or "").upper() == candidate_side
                    ]
                    supporting_quality = [
                        float(report.get("confidence") or report.get("evidence_quality") or 0)
                        for report in supporting_reports
                    ]
                    fallback_quality = (
                        sum(supporting_quality) / len(supporting_quality)
                        if supporting_quality else 0.0
                    )
                    fallback_votes = len(supporting_reports)
                    fallback_active = len(active_reports)
                    if (
                        candidate_side in ("UP", "DOWN")
                        and fallback_votes >= 2
                        and fallback_votes > fallback_active / 2
                        and fallback_quality >= 65.0
                    ):
                        # Mark the independently re-verified majority as confirmed.
                        # Without this, the next gate rejected it solely because the
                        # original adjudicator had abstained before the fallback ran.
                        consensus["confirmed"] = True
                        consensus["direction"] = candidate_side
                        consensus["votes"] = fallback_votes
                        consensus["active_brains"] = fallback_active
                        consensus["evidence_score"] = round(fallback_quality, 1)
                        consensus["reason"] = "Independent fresh two-brain majority verified by primary fallback"
                        votes = fallback_votes
                        active_brains = fallback_active
                        evidence_score = max(evidence_score, fallback_quality)
                        evidence["evidence_score"] = round(evidence_score, 1)
                        evidence["direction"] = candidate_side
                        print(
                            f"OBSIDIAN_PRIMARY_FALLBACK_MAJORITY asset={asset} "
                            f"tf={timeframe}m side={candidate_side} "
                            f"votes={votes}/{active_brains} quality={fallback_quality:.1f}",
                            flush=True,
                        )

                flip_risk = float(evidence.get("flip_risk_meter_pct") or 0)
                safety_reasons = [
                    name for name, blocked in (
                        ("high_impact_news", secondary.get("high_impact_news_risk")),
                        ("existing_bot_conflict", secondary.get("bot_conflict")),
                        ("opposing_venue", secondary.get("opposing_venue")),
                        ("high_flip_risk", flip_risk >= 60),
                    ) if blocked
                ]
                if (not consensus.get("confirmed") or votes < 2
                        or active_brains < 2 or votes <= active_brains / 2
                        or evidence_score < 65):
                    print(
                        f"OBSIDIAN_INITIAL_ENTRY_HELD asset={asset} tf={timeframe}m "
                        f"reason=needs_confirmed_2_of_3 votes={votes}/{active_brains} "
                        f"evidence={evidence_score:.1f}",
                        flush=True,
                    )
                    continue
                if safety_reasons:
                    print(
                        f"OBSIDIAN_INITIAL_ENTRY_HELD asset={asset} tf={timeframe}m "
                        f"reason={','.join(safety_reasons)} flip_risk={flip_risk:.1f}",
                        flush=True,
                    )
                    continue
                previous_exit = latest_practice_exit(conn, run_id, asset, timeframe)
                if previous_exit and not reentry_allowed(previous_exit[0], utcnow()):
                    continue
                allowed, sample, rate = learned_pattern_gate(conn, run_id, asset, timeframe, evidence["direction"])
                if not allowed:
                    jarvis_record_market_observation(
                        conn, asset=asset, timeframe=timeframe, reference_price=evidence.get("price"),
                        candidate_side=evidence.get("direction"),
                        veto_reason=f"Learned-pattern veto: {rate}% over {sample} recent same-direction outcomes; 65% required",
                        evidence={"direction": evidence.get("direction"),
                                  "evidence_score": evidence.get("evidence_score"),
                                  "brain_consensus": evidence.get("brain_consensus")},
                    )
                    continue
                stop_distance = float(evidence.get("suggested_stop_distance_pct") or 0)
                # Prefer stronger confluence, with a modest penalty for wider stops.
                risk_adjusted = float(evidence["evidence_score"]) / (1.0 + max(0.0, stop_distance))
                options.append({
                    "asset": asset, "timeframe": timeframe, "evidence": evidence,
                    "risk_adjusted_score": risk_adjusted,
                    "brain_votes": int(evidence.get("brain_consensus", {}).get("votes", 0) or 0),
                    "bot_confirmations": int(evidence.get("bot_brain", {}).get("support_count", 0) or 0),
                    "venue_confirmations": int(evidence.get("venue_confirmations", 0) or 0),
                })
                # Fast lane: publish a high-quality, unanimous fresh majority
                # without waiting for the remaining 13 markets. All normal risk,
                # learned-pattern, and opposing-venue vetoes have already passed.
                if (
                    active_brains >= 2 and votes == active_brains
                    and evidence_score >= 85.0 and flip_risk < 35.0
                    and not safety_reasons
                ):
                    fast_lane = True
                    print(
                        f"OBSIDIAN_FAST_LANE asset={asset} tf={timeframe}m "
                        f"votes={votes}/{active_brains} evidence={evidence_score:.1f} "
                        f"flip_risk={flip_risk:.1f}; remaining markets deferred",
                        flush=True,
                    )
                    break
            except Exception as exc:
                conn.execute("UPDATE obsidian_practice_runs SET error_count=error_count+1 WHERE run_id=%s", (run_id,))
                print(f"SCAN_RETRY asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
        if fast_lane:
            break
    if not options:
        print("OBSIDIAN_NO_QUALIFIED_OPPORTUNITY horizons=5,15m; sitting out", flush=True)
        return
    locked, day_start_equity, day_pnl = daily_loss_guard_hit(conn, run_id)
    if locked:
        print(f"OBSIDIAN_DAILY_RISK_LOCK day_start_equity={day_start_equity:.2f} realized_pnl={day_pnl:.2f}; no new entries", flush=True)
        return
    best = select_best_horizon_candidate(options, fifteen_minute_preference_gap=2.0)
    evidence = best["evidence"]
    equity = paper_equity(conn, run_id)
    plan = position_plan(
        equity, evidence["price"],
        float(evidence.get("suggested_stop_distance_pct") or 0),
        evidence["direction"], strategy="primary",
    )
    if not plan:
        jarvis_record_market_observation(
            conn, asset=best["asset"], timeframe=best["timeframe"],
            reference_price=evidence.get("price"), candidate_side=evidence.get("direction"),
            veto_reason="Risk sizing veto: position size unavailable",
            evidence={"direction": evidence.get("direction"), "evidence_score": evidence.get("evidence_score")},
        )
        print(f"OBSIDIAN_RISK_VETO asset={best['asset']} tf={best['timeframe']}m reason=position_size_unavailable", flush=True)
        return
    now = utcnow()
    inserted_call_id = insert_primary_practice_call(
        conn, run_id, best["asset"], evidence, best["timeframe"], plan, entry_time=now
    )
    if inserted_call_id is None:
        print(f"OBSIDIAN_DUPLICATE_OPPORTUNITY_BLOCKED asset={best['asset']} tf={best['timeframe']}m", flush=True)
        return
    print(
        f"OBSIDIAN_BEST_OPPORTUNITY asset={best['asset']} tf={best['timeframe']}m "
        f"side={evidence['direction']} evidence={evidence['evidence_score']} "
        f"risk_adjusted={best['risk_adjusted_score']:.2f} notional={plan.notional:.2f} "
        f"stop={plan.stop_price:.8f} target={plan.target_price:.8f} "
        f"compared={len(options)}; remaining markets/timeframes will be reconsidered next scan",
        flush=True,
    )



def settle_member_paper_positions(conn):
    """Settle member paper positions at stops, targets, expiry, or a confirmed reversal."""
    rows = conn.execute("""
      SELECT id,user_id,asset,symbol,direction,strategy,timeframe_minutes,entry_price,stop_price,
             target_price,notional,expires_at,reasoning
      FROM obsidian_member_paper_positions
      WHERE status='OPEN'
      ORDER BY opened_at LIMIT 500
    """).fetchall()
    now = utcnow()
    reversal_cache = {}
    for position_id, user_id, asset, symbol, direction, strategy, timeframe, entry_price, stop_price, target_price, notional, expires_at, reasoning in rows:
        try:
            ticker = fetch_json("ticker/price", {"symbol": symbol})
            live_price = float(ticker.get("price") or 0)
            entry = float(entry_price)
            if live_price <= 0 or entry <= 0:
                continue
            stop = float(stop_price)
            target = float(target_price)
            exit_reason = None
            exit_price = live_price
            if direction == "UP":
                if live_price <= stop:
                    exit_reason, exit_price = "STOP_LOSS", stop
                elif live_price >= target:
                    exit_reason, exit_price = "TAKE_PROFIT", target
                gross = (exit_price / entry - 1.0) * 100.0
            else:
                if live_price >= stop:
                    exit_reason, exit_price = "STOP_LOSS", stop
                elif live_price <= target:
                    exit_reason, exit_price = "TAKE_PROFIT", target
                gross = ((entry - exit_price) / entry) * 100.0

            # Protect a profitable move with the same conservative trailing rule
            # used by the global practice engine. Peak return is persisted in the
            # position's JSONB reasoning so a worker restart cannot erase it.
            hold_state = dict(reasoning) if isinstance(reasoning, dict) else {}
            hold_meta = dict(hold_state.get("hold_protection") or {})
            had_hold_meta = bool(hold_meta)
            prior_peak = float(hold_meta.get("peak_return_pct") or 0.0)
            peak_return = max(prior_peak, gross)
            stop_distance_pct = abs(entry - stop) / entry * 100.0 if entry > 0 else 0.0
            trail_arm_pct = max(stop_distance_pct * 0.75, 0.15)
            trail_gap_pct = max(stop_distance_pct * 0.50, 0.15)
            trailing_armed = bool(stop_distance_pct > 0 and peak_return >= trail_arm_pct)
            trail_stop_return_pct = peak_return - trail_gap_pct if trailing_armed else None
            trail_stop_price = (
                entry * (1.0 + trail_stop_return_pct / 100.0)
                if trailing_armed and direction == "UP"
                else entry * (1.0 - trail_stop_return_pct / 100.0)
                if trailing_armed else None
            )
            was_armed = bool(hold_meta.get("trailing_armed"))
            hold_meta.update({
                "peak_return_pct": round(peak_return, 4),
                "trailing_armed": trailing_armed,
                "trail_arm_pct": round(trail_arm_pct, 4),
                "trail_gap_pct": round(trail_gap_pct, 4),
                "trailing_stop_return_pct": round(trail_stop_return_pct, 4)
                    if trail_stop_return_pct is not None else None,
                "trailing_stop_price": round(trail_stop_price, 8)
                    if trail_stop_price is not None else None,
                "updated_at": now.isoformat(),
            })
            hold_state["hold_protection"] = hold_meta
            if exit_reason is None and trailing_armed and gross <= trail_stop_return_pct:
                exit_reason = "TRAILING_PROTECTION"
                exit_price = live_price
            elif exit_reason is None and (peak_return > prior_peak + 0.01 or not had_hold_meta):
                with conn.transaction():
                    conn.execute(
                        """UPDATE obsidian_member_paper_positions
                           SET reasoning=%s WHERE id=%s AND status='OPEN'""",
                        (Jsonb(hold_state), position_id),
                    )
            if trailing_armed and not was_armed:
                print(
                    f"MEMBER_PAPER_TRAIL_ARMED asset={asset} tf={timeframe}m "
                    f"strategy={strategy} peak={peak_return:.3f}% "
                    f"trail={trail_stop_return_pct:.3f}%",
                    flush=True,
                )

            # A verified opposite three-brain decision is an independent SELL/EXIT
            # instruction even before the preset stop, target, or time horizon.
            flip_evidence = None
            if exit_reason is None and now < expires_at and str(strategy).lower() != "flip":
                key = (asset, int(timeframe))
                if key not in reversal_cache:
                    try:
                        reversal_cache[key] = three_brain_decision(
                            asset, timeframe, conn,
                            primary_initial=(str(strategy).lower() == "initial"),
                        )
                    except Exception:
                        reversal_cache[key] = None
                reversal = reversal_cache[key]
                reversal_minimum = 60.0 if str(strategy).lower() == "initial" else 72.0
                if (reversal and reversal.get("direction") in ("UP", "DOWN")
                        and reversal.get("direction") != direction
                        and float(reversal.get("evidence_score") or 0) >= reversal_minimum
                        and (str(strategy).lower() != "initial"
                             or float(reversal.get("flip_risk_meter_pct") or 0) >= 60)
                        and int((reversal.get("brain_consensus") or {}).get("votes", 0) or 0) >= 2):
                    exit_reason = "CONFIRMED_REVERSAL_EXIT"
                    exit_price = live_price
                    gross = ((exit_price / entry - 1.0) * 100.0 if direction == "UP"
                             else (entry - exit_price) / entry * 100.0)
                    flip_evidence = reversal

            if exit_reason is None and now >= expires_at:
                exit_reason = "TIME_HORIZON"
            if not exit_reason:
                continue
            net = gross - 0.30
            pnl = float(notional) * net / 100.0
            outcome = (
                "FLIP" if exit_reason in ("CONFIRMED_REVERSAL_EXIT", "FLIP_EXIT", "MEMBER_FLIPPED")
                else ("WIN" if gross > 0 else ("LOSS" if gross < 0 else "TIE"))
            )
            with conn.transaction():
                closed = conn.execute("""
                  UPDATE obsidian_member_paper_positions
                  SET status='CLOSED',exit_price=%s,realized_pnl=%s,
                      net_return_pct=%s,outcome=%s,exit_reason=%s,closed_at=now(),
                      reasoning=%s
                  WHERE id=%s AND status='OPEN'
                  RETURNING id
                """, (exit_price, pnl, net, outcome, exit_reason,
                      Jsonb(hold_state), position_id)).fetchone()
                journal_outcome = jarvis_record_exit(
                    conn, user_id=user_id, position_id=position_id,
                    exit_price=exit_price, net_return_pct=net,
                    exit_reason=exit_reason,
                )
                if journal_outcome is None:
                    print(f"JARVIS_JOURNAL_EXIT_MISSING id={position_id} legacy_or_missing_entry=true", flush=True)

                # A confirmed reversal closes the original call as FLIP, then
                # opens a separately journaled opposite-direction paper trade.
                # Flip positions cannot recursively spawn another flip.
                if closed and flip_evidence and specialist_market_allowed(asset, timeframe):
                    flip_direction = flip_evidence["direction"]
                    flip_exists = conn.execute("""
                      SELECT 1 FROM obsidian_member_paper_positions
                      WHERE user_id=%s AND asset=%s AND strategy='flip'
                        AND (status='OPEN' OR (status='CLOSED' AND closed_at > now() - (%s * interval '1 minute')))
                      LIMIT 1
                    """, (user_id, asset, int(timeframe))).fetchone()
                    open_total, total_pnl, today_pnl, prior_pnl = conn.execute("""
                      SELECT count(*) FILTER (WHERE status='OPEN'),
                             COALESCE(sum(realized_pnl) FILTER (WHERE status='CLOSED'),0),
                             COALESCE(sum(realized_pnl) FILTER (WHERE status='CLOSED' AND closed_at >= date_trunc('day',now())),0),
                             COALESCE(sum(realized_pnl) FILTER (WHERE status='CLOSED' AND closed_at < date_trunc('day',now())),0)
                      FROM obsidian_member_paper_positions WHERE user_id=%s
                    """, (user_id,)).fetchone()
                    day_start_equity = max(0.0, 10000.0 + float(prior_pnl or 0))
                    flip_equity = max(0.0, 10000.0 + float(total_pnl or 0))
                    daily_loss_ok = float(today_pnl or 0) > -(day_start_equity * 0.03)
                    flip_ok, flip_sample, flip_rate = jarvis_strategy_learning_gate(
                        conn, user_id, asset, timeframe, "FLIP"
                    )
                    if (not flip_exists and int(open_total or 0) < 5
                            and flip_equity >= 50.0 and daily_loss_ok and flip_ok):
                        flip_entry = live_price
                        flip_stop_pct = min(2.0, max(0.25, abs(entry - stop) / entry * 100.0))
                        flip_target_pct = flip_stop_pct * 1.5
                        flip_sign = 1 if flip_direction == "UP" else -1
                        flip_stop = flip_entry * (1 - flip_sign * flip_stop_pct / 100.0)
                        flip_target = flip_entry * (1 + flip_sign * flip_target_pct / 100.0)
                        flip_notional = min(50.0, max(10.0, flip_equity * 0.005))
                        flip_id = str(uuid.uuid4())
                        flip_opened = now
                        flip_expires = now.timestamp() + int(timeframe) * 60
                        flip_reason = {
                            **flip_evidence,
                            "member_auto_entry": {
                                "strategy": "flip", "parent_position_id": str(position_id),
                                "original_direction": direction, "flip_direction": flip_direction,
                                "brain_votes": int((flip_evidence.get("brain_consensus") or {}).get("votes", 0) or 0),
                                "evidence_score": float(flip_evidence.get("evidence_score") or 0),
                                "learning_sample": flip_sample, "learning_win_rate_pct": flip_rate,
                                "max_allocation_pct": 0.5, "estimated_cost_pct": 0.30,
                            },
                        }
                        conn.execute("""
                          INSERT INTO obsidian_member_paper_positions
                            (id,user_id,asset,symbol,direction,strategy,timeframe_minutes,
                             entry_price,notional,stop_price,target_price,opened_at,expires_at,reasoning)
                          VALUES(%s,%s,%s,%s,%s,'flip',%s,%s,%s,%s,%s,%s,to_timestamp(%s),%s)
                        """, (flip_id, user_id, asset, symbol, flip_direction, timeframe,
                              flip_entry, flip_notional, flip_stop, flip_target,
                              flip_opened, flip_expires, Jsonb(flip_reason)))
                        jarvis_record_entry(
                            conn, user_id=user_id, position_id=flip_id, asset=asset,
                            timeframe=timeframe, strategy="FLIP", direction=flip_direction,
                            entry_price=flip_entry, evidence=flip_reason, entry_at=flip_opened,
                        )
                        print(
                            f"JARVIS_FLIP_ENTRY user={user_id} asset={asset} from={direction} "
                            f"to={flip_direction} tf={timeframe}m evidence={flip_evidence.get('evidence_score')} "
                            f"learning_sample={flip_sample}", flush=True
                        )
                    else:
                        print(
                            f"JARVIS_FLIP_VETO asset={asset} tf={timeframe}m "
                            f"open={open_total} daily_pnl={float(today_pnl or 0):.2f} "
                            f"duplicate_or_cooldown={bool(flip_exists)} learning_ok={flip_ok}",
                            flush=True
                        )
            print(
                f"MEMBER_PAPER_SELL_EXIT id={position_id} asset={asset} "
                f"reason={exit_reason} exit={exit_price:.8f} outcome={outcome} "
                f"net_pct={net:.4f} pnl={pnl:.4f}",
                flush=True,
            )
            if outcome == "WIN":
                publish_worker_notification({
                    "id": f"jarvis-win-{position_id}",
                    "recipient_user_id": str(user_id),
                    "event_type": "WIN",
                    "importance": "high",
                    "title": f"JARVIS WIN CONFIRMED · {str(asset).upper()}",
                    "body": f"{str(strategy).upper()} direction was correct at settlement. Net P/L after costs: ${pnl:.2f}.",
                    "asset": str(asset).upper(),
                    "strategy": str(strategy).upper(),
                    "timeframe": f"{int(timeframe)}m",
                    "outcome": "WIN",
                    "pnl": round(float(pnl), 2),
                    "settled_at": now.isoformat(),
                })
        except psycopg.OperationalError as exc:
            print(f"MEMBER_PAPER_DB_RECONNECT sqlstate={getattr(exc, 'sqlstate', None)}", flush=True)
            raise
        except Exception as exc:
            print(f"MEMBER_PAPER_SETTLE_RETRY id={position_id} error={type(exc).__name__}", flush=True)




def publish_worker_notification(notification):
    """Send a settled paper outcome to connected desktop/mobile Jarvis clients."""
    if not isinstance(notification, dict) or not str(notification.get("recipient_user_id") or "").strip():
        return False
    url = os.getenv(
        "OBSIDIAN_WORKER_NOTIFICATION_URL",
        "https://jarvis-obsidian-web-new.onrender.com/api/v1/jarvis/worker-notification",
    ).strip()
    headers = {"User-Agent": "Jarvis-Outcome-Notifier/1.0", "Accept": "application/json",
               "Content-Type": "application/json"}
    headers.update(internal_research_headers())
    if "X-Obsidian-Research-Token" not in headers:
        print("JARVIS_WIN_NOTIFICATION_SKIPPED reason=service_auth_not_configured", flush=True)
        return False
    try:
        req = Request(url, data=json.dumps(notification).encode("utf-8"),
                      headers=headers, method="POST")
        with urlopen(req, timeout=8) as response:
            result = json.loads(response.read().decode("utf-8"))
        return bool(result.get("ok"))
    except Exception as exc:
        print(f"JARVIS_WIN_NOTIFICATION_FAILED error={type(exc).__name__}", flush=True)
        return False


def publish_worker_strategy_updates(updates, recipient_user_id=None, global_update=False):
    """Publish a member's complete market/strategy board in one request."""
    if not updates or (not global_update and not str(recipient_user_id or "").strip()):
        return False
    url = os.getenv(
        "OBSIDIAN_STRATEGY_PUBLISH_URL",
        "https://jarvis-enterprises-web.onrender.com/api/v1/jarvis/worker-strategy-update",
    ).strip()
    headers = {"User-Agent": "Jarvis-Strategy-Publisher/1.0", "Accept": "application/json",
               "Content-Type": "application/json"}
    headers.update(internal_research_headers())
    if "X-Obsidian-Research-Token" not in headers:
        return False
    payload = {
        "recipient_user_id": str(recipient_user_id or ""),
        "global_update": bool(global_update), "updates": updates,
    }
    try:
        req = Request(url, data=json.dumps(payload).encode("utf-8"),
                      headers=headers, method="POST")
        with urlopen(req, timeout=12) as response:
            result = json.loads(response.read().decode("utf-8"))
        if result.get("ok"):
            print(
                f"JARVIS_STRATEGY_COLUMNS_PUBLISHED member_markets={result.get('markets', 0)}",
                flush=True,
            )
            return True
        print("JARVIS_STRATEGY_COLUMNS_REJECTED", flush=True)
    except Exception as exc:
        status = getattr(exc, "code", None)
        print(
            f"JARVIS_STRATEGY_COLUMNS_FAILED error={type(exc).__name__} "
            f"status={status if status is not None else 'unknown'}",
            flush=True,
        )
    return False


def latest_initial_direction(conn, asset, timeframe):
    """Read the last accepted Initial call so an unconfirmed reversal stays anchored."""
    try:
        row = conn.execute("""
          SELECT COALESCE(payload->>'initial_side',payload->>'side',payload->>'initial_call')
          FROM website_signal_events
          WHERE upper(asset)=upper(%s) AND timeframe=%s
            AND payload->>'source'='JARVIS_INITIAL_THREE_BRAIN'
            AND received_at >= to_timestamp(floor(extract(epoch FROM now()) / %s) * %s)
          ORDER BY received_at DESC LIMIT 1
        """, (str(asset).upper(), int(timeframe), int(timeframe) * 60, int(timeframe) * 60)).fetchone()
        side = str(row[0] or "").upper() if row else ""
        return side if side in ("UP", "DOWN") else None
    except Exception:
        return None


def initial_reversal_is_confirmed(previous_direction, evidence):
    """Allow a strong, fresh evidence-led reversal; never anchor to an old call."""
    previous = str(previous_direction or "").upper()
    candidate = str((evidence or {}).get("direction") or "").upper()
    if previous not in ("UP", "DOWN") or candidate not in ("UP", "DOWN") or candidate == previous:
        return True
    consensus = (evidence or {}).get("brain_consensus") or {}
    try:
        votes = int(consensus.get("votes", 0) or 0)
        active = int(consensus.get("active_brains", 0) or 0)
        score = float((evidence or {}).get("evidence_score") or 0)
        flip_risk = float((evidence or {}).get("flip_risk_meter_pct") or 100)
    except (TypeError, ValueError):
        return False
    secondary = (evidence or {}).get("secondary_veto") or {}
    if (
        secondary.get("high_impact_news_risk")
        or secondary.get("bot_conflict")
        or secondary.get("opposing_venue")
    ):
        return False

    # Confirmed reversal path: a fresh majority can correct the old call.
    # Do not require unanimity: one dissenting brain must not freeze a wrong side.
    # Hard safety vetoes above still block news, bot-conflict, and opposing-venue risk.
    # A reversal is higher risk than holding the current call. Require all
    # three independent brains to be live and unanimous, plus stronger evidence.
    # This prevents a 2-of-3 majority from forcing a flip in a noisy market.
    if active == 3 and votes == 3 and flip_risk >= 70 and score >= 75:
        return True

    return False


def publish_initial_market_call(asset, timeframe, evidence, previous_direction=None):
    """Publish the worker's qualified Initial majority to the live Jarvis dashboard."""
    # Restore yesterday's separate LEAN outlook path: it is displayed as
    # direction-only guidance and never treated as an entry confirmation.
    if not evidence or evidence.get("direction") not in ("UP", "DOWN"):
        return False
    consensus = evidence.get("brain_consensus") or {}
    is_watch = bool(evidence.get("initial_watch"))
    is_lean = bool(evidence.get("initial_lean"))
    votes = int(consensus.get("votes", 0) or 0)
    active = int(consensus.get("active_brains", 0) or 0)
    score = float(evidence.get("evidence_score") or 0)
    secondary = evidence.get("secondary_veto") or {}
    flip_risk = float(evidence.get("flip_risk_meter_pct") or 0)
    confirmed_flip = (
        str(previous_direction or "").upper() in ("UP", "DOWN")
        and str(previous_direction or "").upper() != str(evidence.get("direction") or "").upper()
        and initial_reversal_is_confirmed(previous_direction, evidence)
    )
    veto_reasons = [
        name for name, active_veto in (
            ("high_impact_news_risk", secondary.get("high_impact_news_risk")),
            ("existing_bot_conflict", secondary.get("bot_conflict")),
        ) if active_veto
    ]
    if veto_reasons:
        print(
            f"JARVIS_INITIAL_VETO asset={asset} tf={timeframe}m "
            f"reason={','.join(veto_reasons)}",
            flush=True,
        )
        return False
    if not initial_reversal_is_confirmed(previous_direction, evidence):
        print(
            f"JARVIS_INITIAL_REVERSAL_HELD asset={asset} tf={timeframe}m "
            f"previous={str(previous_direction).upper()} candidate={evidence['direction']} "
            f"votes={votes}/{active} score={score:.1f} flip_risk={flip_risk:.1f}",
            flush=True,
        )
        return False
    if is_lean:
        if votes < 1 or active < 1 or active > 3 or votes > active or score < 55:
            return False
    elif active != 3 or votes != 3 or score < 75:
        # Confirmed initial calls require unanimous, fresh 3-brain agreement.
        # Missing/stale brains abstain; they never count as supporting votes.
        print(
            f"JARVIS_INITIAL_VETO asset={asset} tf={timeframe}m "
            f"reason=unanimous_confirmation_required votes={votes}/{active} score={score:.1f}",
            flush=True,
        )
        return False
    def compact_brain(report):
        report = report or {}
        return {
            "name": report.get("name", "BRAIN"),
            "available": bool(report.get("available")),
            "fresh": bool(report.get("fresh")),
            "side": report.get("side"),
            "confidence": float(report.get("confidence") or 0),
            "reason": str(report.get("reason") or "")[:180],
        }
    brains = [
        compact_brain(evidence.get("brain1")),
        compact_brain(evidence.get("brain2")),
        compact_brain(evidence.get("brain3")),
    ]
    direction = evidence["direction"]
    score = float(evidence.get("evidence_score") or 0)
    publish_kind = "watch" if is_watch else ("lean" if is_lean else "confirmed")
    last_sent = getattr(publish_initial_market_call, "_last_sent", {})
    cooldown_key = f"{str(asset).upper()}:{int(timeframe)}:{publish_kind}:{direction}"
    if time.time() - float(last_sent.get(cooldown_key, 0) or 0) < 30:
        return False
    risk = int(evidence.get("flip_risk_meter_pct") or 0)
    venue_disagreement = bool(secondary.get("opposing_venue"))
    # Publish an explicit, non-executable reference plan with every initial call.
    # The entry is a spot reference only until a separate strategy trigger opens
    # a paper position; never imply that a signal event itself filled an order.
    try:
        reference_entry = float(evidence.get("price") or 0)
        stop_distance_pct = max(0.05, min(5.0, float(evidence.get("suggested_stop_distance_pct") or 0.5)))
    except (TypeError, ValueError):
        reference_entry, stop_distance_pct = 0.0, 0.5
    direction_sign = 1.0 if direction == "UP" else -1.0
    target_distance_pct = 1.5 * stop_distance_pct + 0.75
    entry_price = round(reference_entry, 10) if reference_entry > 0 else None
    stop_price = round(reference_entry * (1.0 - direction_sign * stop_distance_pct / 100.0), 10) if reference_entry > 0 else None
    target_price = round(reference_entry * (1.0 + direction_sign * target_distance_pct / 100.0), 10) if reference_entry > 0 else None
    shared = ((evidence.get("brain1") or {}).get("shared_evidence") or {})
    flow = (shared.get("binance_flow") or {})
    flow_imbalance = flow.get("flow_imbalance")
    book_imbalance = flow.get("book_imbalance")
    pressure_values = []
    for raw in (flow_imbalance, book_imbalance):
        try:
            if raw is not None:
                pressure_values.append(max(-1.0, min(1.0, float(raw))))
        except (TypeError, ValueError):
            pass
    pressure_imbalance = sum(pressure_values) / len(pressure_values) if pressure_values else None
    buy_pressure_pct = round(50.0 + 50.0 * pressure_imbalance, 1) if pressure_imbalance is not None else None
    sell_pressure_pct = round(100.0 - buy_pressure_pct, 1) if buy_pressure_pct is not None else None
    payload = {
        "type": "signal_update",
        "source": "JARVIS_INITIAL_THREE_BRAIN",
        "asset": str(asset).upper(),
        "timeframe": int(timeframe),
        "market_window_start": int(time.time() // (int(timeframe) * 60) * (int(timeframe) * 60)),
        "side": direction,
        "initial_side": direction,
        "initial_call": direction,
        "initial_standpoint": direction,
        "initial_votes": votes,
        "initial_active_brains": active,
        "initial_lean": is_lean,
        "initial_watch": is_watch,
        "initial_action": ("WATCH · WAITING FOR CONFIRMATION" if is_watch else
                           "WATCH · VENUE DISAGREEMENT" if venue_disagreement else
                           "INITIAL OUTLOOK · LEAN · ENTRY WAITING" if is_lean else
                           "DIRECTION CONFIRMED · ENTRY WAITING"),
        "action": ("WATCH / NO TRADE" if is_watch else
                   "WATCH / VENUE DISAGREEMENT" if venue_disagreement else
                   "INITIAL LEAN / ENTRY WAITING" if is_lean else
                   "WAIT / INITIAL DIRECTION"),
        "signal_confidence": score,
        "strength": score,
        "evidence_score": score,
        "up_evidence": score if direction == "UP" else 0,
        "down_evidence": score if direction == "DOWN" else 0,
        "initial_up_evidence_pct": score if direction == "UP" else 0,
        "initial_down_evidence_pct": score if direction == "DOWN" else 0,
        "entry_price": entry_price,
        "buy_in_price": entry_price,
        "entry_status": "REFERENCE ONLY · WAIT FOR SEPARATE ENTRY TRIGGER",
        "stop_price": stop_price,
        "target_price": target_price,
        "target_distance_pct": round(target_distance_pct, 3) if entry_price is not None else None,
        "buy_percentage": buy_pressure_pct,
        "sell_percentage": sell_pressure_pct,
        "buy_pressure_pct": buy_pressure_pct,
        "sell_pressure_pct": sell_pressure_pct,
        "pressure_basis": "Average of live executed-flow and displayed-order-book imbalance; not win probability",
        "flip_risk": risk,
        "market_status": ("LIVE INITIAL WATCH" if is_watch else "LIVE INITIAL · VENUE DISAGREEMENT" if venue_disagreement else "LIVE INITIAL LEAN" if is_lean else "LIVE THREE-BRAIN INITIAL"),
        "initial_status": ("WATCH · BRAIN CONFIRMATION PENDING" if is_watch else
                           "WATCH · VENUE DISAGREEMENT · ENTRY BLOCKED" if venue_disagreement else
                           "INITIAL OUTLOOK · LEAN · ENTRY WAITING" if is_lean else
                           "CONFIRMED DIRECTION · ENTRY WAITING"),
        "initial_reason": ("A directional majority exists, but a venue disagrees. Keep this as a watch and do not enter until the conflict resolves." if venue_disagreement else
                           str(evidence.get("risk_reason") or ("One fresh high-quality brain supports this lean; entry remains separately gated." if is_lean else "Two or more fresh directional brains agree; entry remains a separate check."))[:240]),
        "reason": ("Waiting for fresh independent chart, order-flow and context confirmation." if is_watch else
                   "A majority supports this direction, but one venue disagrees. Treat it as a watch; no entry until evidence resolves." if venue_disagreement else
                   "Early chart/order-flow lean only. Wait for independent confirmation before entry." if is_lean else
                   "Initial direction confirmed by the live majority. This spot-market read is not a Polymarket contract entry."),
        "three_brains": brains,
        "initial_brains": brains,
        "observed_at": evidence.get("observed_at") or utcnow().isoformat(),
        "received_ts": time.time(),
    }
    url = os.getenv(
        "OBSIDIAN_INITIAL_PUBLISH_URL",
        "https://jarvis-obsidian-web-new.onrender.com/api/v1/jarvis/initial-call",
    ).strip()
    headers = {"User-Agent": "Jarvis-Initial-Publisher/1.0", "Accept": "application/json",
               "Content-Type": "application/json"}
    headers.update(internal_research_headers())
    if "X-Obsidian-Research-Token" not in headers:
        print(f"JARVIS_INITIAL_PUBLISH_SKIPPED asset={asset} tf={timeframe}m reason=service_auth_not_configured", flush=True)
        return False
    try:
        result = _post_json_with_retry(url, payload, headers, timeout=25, attempts=2)
        if result.get("ok"):
            last_sent[cooldown_key] = time.time()
            publish_initial_market_call._last_sent = last_sent
            print(f"JARVIS_INITIAL_PUBLISHED asset={asset} tf={timeframe}m side={direction} kind={publish_kind} votes={votes}/{active}", flush=True)
            return True
        print(f"JARVIS_INITIAL_PUBLISH_REJECTED asset={asset} tf={timeframe}m", flush=True)
    except Exception as exc:
        print(f"JARVIS_INITIAL_PUBLISH_FAILED asset={asset} tf={timeframe}m error={type(exc).__name__}", flush=True)
    return False


def scan_member_auto_paper_trades(conn):
    """Open separate, risk-capped paper positions for every qualified member strategy."""
    owner_email = os.getenv("OBSIDIAN_OWNER_EMAIL", "").strip().lower()
    members = conn.execute("""
      SELECT u.id,
             CASE WHEN lower(u.email)=lower(%s)
                  THEN ARRAY['BTC','ETH','SOL','XRP','DOGE','BNB','HYPE']::text[]
                  WHEN p.assets IS NULL OR cardinality(p.assets)=0
                  THEN ARRAY['BTC','ETH','SOL','XRP','DOGE','BNB','HYPE']::text[]
                  ELSE p.assets END AS assets,
             CASE WHEN lower(u.email)=lower(%s)
                  THEN ARRAY['initial','risky','scalp','snipe','flip','hold']::text[]
                  WHEN p.strategies IS NULL OR cardinality(p.strategies)=0
                  THEN ARRAY['initial','risky','scalp','snipe','flip','hold']::text[]
                  ELSE p.strategies END AS strategies,
             CASE WHEN lower(u.email)=lower(%s)
                  THEN ARRAY[5,15,60,240]::integer[]
                  WHEN p.timeframes IS NULL OR cardinality(p.timeframes)=0
                  THEN ARRAY[5,15,60,240]::integer[]
                  ELSE p.timeframes END AS timeframes,
             COALESCE((SELECT sum(realized_pnl) FROM obsidian_member_paper_positions x
                       WHERE x.user_id=u.id AND x.status='CLOSED'),0) AS pnl,
             (SELECT count(*) FROM obsidian_member_paper_positions x
              WHERE x.user_id=u.id AND x.status='OPEN') AS open_count,
             CASE WHEN p.user_id IS NULL
                       THEN (g.plan IN ('premium','insane') OR b.plan IN ('premium','insane'))
                  ELSE COALESCE(p.auto_trade,false) END AS auto_trade_enabled,
             CASE WHEN lower(u.email)=lower(%s) THEN 'premium'
                  ELSE COALESCE(g.plan,b.plan,'free') END AS member_plan
      FROM app_users u
      LEFT JOIN obsidian_member_paper_preferences p ON p.user_id=u.id
      LEFT JOIN app_membership_grants g ON g.user_id=u.id
        AND (g.expires_at IS NULL OR g.expires_at>now())
      LEFT JOIN app_billing_accounts b ON b.user_id=u.id
      WHERE u.status='active'
        AND (g.plan IN ('standard','premium','insane')
             OR (b.plan IN ('standard','premium','insane') AND b.status IN ('active','trialing'))
             OR lower(u.email)=lower(%s))
      ORDER BY COALESCE(p.updated_at,u.created_at) DESC LIMIT 250
    """, (owner_email, owner_email, owner_email, owner_email, owner_email)).fetchall()
    if not getattr(scan_member_auto_paper_trades, "_startup_summary_logged", False):
        strategy_slots = sum(len(set(["initial"] + list(row[2] or []))) for row in members)
        timeframe_slots = sum(len(row[3] or []) for row in members)
        print(
            f"MEMBER_PAPER_SCAN_READY accounts={len(members)} "
            f"strategy_slots={strategy_slots} timeframe_slots={timeframe_slots} "
            f"owner_email_configured={bool(owner_email)}",
            flush=True,
        )
        scan_member_auto_paper_trades._startup_summary_logged = True
    ensure_strategy_accounts(conn, [row[0] for row in members])
    sync_strategy_account_events(conn)
    owner_email = os.getenv("OBSIDIAN_OWNER_EMAIL", "").strip().lower()
    owner_row = conn.execute(
        "SELECT id FROM app_users WHERE lower(email)=lower(%s) LIMIT 1",
        (owner_email,),
    ).fetchone() if owner_email else None
    owner_user_id = str(owner_row[0]) if owner_row else ""
    evidence_cache = {}
    kings_five_candle_plans = {}
    for kings_tf, kings_interval in ((5, "5m"), (15, "15m")):
        try:
            kings_rows = fetch_json("klines", {"symbol":"BTCUSDT","interval":kings_interval,"limit":40})
            kings_five_candle_plans[kings_tf] = analyze_five_candle("BTC",kings_tf,kings_rows)
            kp = kings_five_candle_plans[kings_tf]
            if kp.get("direction") in ("UP", "DOWN"):
                veto_review = challenge_brain("BTC", {"price": float(kings_rows[-2][4])})
                veto_side = str(veto_review.get("decision") or "WAIT").upper()
                # A peer may veto only with a fresh, explicit opposing direction.
                # An unavailable/neutral peer abstains; it does not impose a hidden majority gate.
                if veto_side in ("UP", "DOWN") and veto_side != kp["direction"]:
                    kp = dict(kp)
                    kp.update({
                        "direction":"WAIT", "action":"WAIT · OTHER-BRAIN VETO",
                        "status":"VETOED · PAPER ENTRY BLOCKED", "planned_entry_price":None,
                        "planned_target_price":None, "planned_stop_price":None,
                        "entry_price":None, "target_price":None, "stop_price":None,
                        "entry_block_reason":str(veto_review.get("reason") or "Independent brain confirmed the opposing direction.")[:220],
                        "veto_source":veto_review.get("source","COINBASE"),
                    })
                    kings_five_candle_plans[kings_tf] = kp
                    print(f"KINGS_5_CANDLE_VETO tf={kings_tf}m source={veto_review.get('source')} reason={str(veto_review.get('reason') or veto_side)[:120]}",flush=True)
                else:
                    print(f"KINGS_5_CANDLE_PEER_REVIEW tf={kings_tf}m result={veto_side} action={'CONFIRM' if veto_side == kp['direction'] else 'ABSTAIN_NO_VETO'}",flush=True)
            print(f"KINGS_5_CANDLE_SCAN asset=BTC tf={kings_tf}m direction={kp.get('direction')} status={kp.get('status')}",flush=True)
        except Exception as exc:
            kings_five_candle_plans[kings_tf] = {"strategy":"KINGS_5_CANDLE","direction":"WAIT","action":"WAIT · FIVE-CANDLE FEED UNAVAILABLE","status":"WATCHING","evidence_pct":0,"flip_risk_pct":100,"entry_block_reason":f"Live feed unavailable ({type(exc).__name__})."}
            print(f"KINGS_5_CANDLE_SCAN_RETRY tf={kings_tf}m error={type(exc).__name__}",flush=True)
    initial_direction_cache = {
        (asset, timeframe): latest_initial_direction(conn, asset, timeframe)
        for asset in MEMBER_ASSETS for timeframe in (5, 15)
    }
    # Publish the primary outlook for every market first, BTC first. Specialist
    # scans must never delay the dashboard's Initial column for other assets.
    initial_scan_order = ("BTC",) + tuple(a for a in MEMBER_ASSETS if a != "BTC")
    for initial_asset in initial_scan_order:
        for initial_timeframe in (5, 15):
            if STOP:
                break
            initial_key = (initial_asset, initial_timeframe, "initial")
            try:
                initial_evidence = three_brain_decision(
                    initial_asset, initial_timeframe, conn, primary_initial=True,
                )
                evidence_cache[initial_key] = initial_evidence
                if initial_evidence:
                    if publish_initial_market_call(
                        initial_asset, initial_timeframe, initial_evidence,
                        previous_direction=initial_direction_cache.get((initial_asset, initial_timeframe)),
                    ):
                        initial_direction_cache[(initial_asset, initial_timeframe)] = str(
                            initial_evidence.get("direction") or ""
                        ).upper()
            except Exception as exc:
                evidence_cache[initial_key] = None
                print(
                    f"JARVIS_INITIAL_SCAN_RETRY asset={initial_asset} "
                    f"tf={initial_timeframe}m error={type(exc).__name__}",
                    flush=True,
                )

    for user_id, assets, strategies, timeframes, realized_pnl, open_count, auto_trade_enabled, member_plan in members:
        try:
            # Always publish the complete seven-asset x two-timeframe board.
            # A temporary feed outage or a graceful worker restart must leave
            # an explicit WAIT tile, never make a market disappear.
            strategy_display = {
                (asset, timeframe): {
                    "INITIAL": {
                        "strategy": "INITIAL",
                        "direction": "WAIT",
                        "action": "WAIT · FRESH EVIDENCE PENDING",
                        "status": "WATCHING",
                        "evidence_pct": 0,
                        "flip_risk_pct": 100,
                        "entry_block_reason": "Waiting for a fresh independent majority.",
                    }
                }
                for asset in MEMBER_ASSETS
                for timeframe in (5, 15)
            }
            for kings_tf, kings_plan in kings_five_candle_plans.items():
                strategy_display.setdefault(("BTC",kings_tf),{})["KINGS_5_CANDLE"] = dict(kings_plan)
            strategy_performance_cache = {}
            for tracked_strategy in ("initial", "scalp", "snipe", "flip"):
                tracked_snapshot = strategy_account_snapshot(conn, user_id, tracked_strategy)
                tracked_rows = conn.execute("""
                  SELECT e.outcome FROM jarvis_strategy_account_events e
                  JOIN jarvis_strategy_accounts a
                    ON a.user_id=e.user_id AND a.strategy=e.strategy
                  WHERE e.user_id=%s AND e.strategy=%s
                  ORDER BY e.recorded_at DESC,e.id DESC LIMIT 500
                """, (user_id, tracked_strategy)).fetchall()
                tracked_streaks = streak_review([row[0] for row in tracked_rows])
                strategy_performance_cache[tracked_strategy] = {
                    "wins": int(tracked_snapshot.get("wins") or 0),
                    "losses": int(tracked_snapshot.get("losses") or 0),
                    "flips": int(tracked_snapshot.get("flips") or 0),
                    "settled_trades": int(tracked_snapshot.get("settled_trades") or 0),
                    "sample": int(tracked_snapshot.get("settled_trades") or 0),
                    "win_rate": tracked_snapshot.get("win_rate_pct"),
                    "current_streak": int(tracked_streaks.get("current_win_streak") or 0),
                    "best_streak": int(tracked_streaks.get("best_win_streak") or 0),
                }
            # INITIAL is the primary market call and must not disappear merely
            # because saved preferences only list specialist strategies.
            # All six columns run as independent paper strategies; saved preference
            # arrays cannot silently omit a requested specialist brain.
            strategies = list(JARVIS_STRATEGIES)
            if str(member_plan).lower() not in ("premium", "insane"):
                strategies = [
                    strategy for strategy in strategies
                    if str(strategy).lower() not in ("scalp", "snipe", "flip")
                ]
            timeframes = list(dict.fromkeys(list(timeframes or []) + [5, 15, 60, 240]))
            open_count = int(open_count or 0)
            max_open = 18  # Up to three concurrent paper positions per each of six strategy accounts.
            # Keep evaluating every configured asset even at the open-position
            # cap; the cap is enforced only when considering a new entry below.
            equity = max(0.0, 10000.0 + float(realized_pnl or 0))
            member_entries_locked = not bool(auto_trade_enabled) and str(user_id) != owner_user_id
            if member_entries_locked:
                print(
                    f"MEMBER_PAPER_AUTO_TRADE_OFF user={user_id} analysis_continues=true",
                    flush=True,
                )
            if equity < 50:
                print(f"MEMBER_PAPER_EQUITY_LOCK user={user_id} equity={equity:.2f} analysis_continues=true", flush=True)
                member_entries_locked = True
            day_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            prior_pnl, today_pnl = conn.execute("""
              SELECT COALESCE(sum(realized_pnl) FILTER (WHERE closed_at < %s),0),
                     COALESCE(sum(realized_pnl) FILTER (WHERE closed_at >= %s),0)
              FROM obsidian_member_paper_positions
              WHERE user_id=%s AND status='CLOSED'
            """, (day_start, day_start, user_id)).fetchone()
            day_start_equity = max(0.0, 10000.0 + float(prior_pnl or 0))
            if float(today_pnl or 0) <= -(day_start_equity * 0.03):
                print(f"MEMBER_PAPER_DAILY_LOSS_LOCK user={user_id} pnl={float(today_pnl or 0):.2f} analysis_continues=true", flush=True)
                member_entries_locked = True

            for asset in MEMBER_ASSETS:
                if STOP:
                    break
                # Initial is the core end-window forecast for every paid member;
                # member specialist preferences must never switch it off.
                for requested_strategy in list(dict.fromkeys(["initial"] + list(strategies or []))):
                    if STOP:
                        break
                    # Scalp and Flip remain BTC-only specialists.
                    # Snipe belongs to the original seven-market scanner.
                    if requested_strategy in ("scalp", "flip") and asset != "BTC":
                        continue
                    if requested_strategy == "initial":
                        candidate_timeframes = [5, 15]
                    elif requested_strategy in ("scalp", "snipe"):
                        candidate_timeframes = [5, 15]
                    elif requested_strategy == "hold":
                        candidate_timeframes = [60, 240]
                    elif requested_strategy in ("risky", "flip"):
                        candidate_timeframes = [5, 15]
                    else:
                        candidate_timeframes = list(timeframes or [])

                    chosen = None
                    for timeframe in candidate_timeframes:
                        if timeframe not in set(timeframes or []) or timeframe not in (5, 15, 60, 240):
                            continue
                        # SNIPE is part of the original seven-market scanner.
                        # Keep SCALP/FLIP BTC-specialist-only, but do not silently
                        # restrict the independent SNIPE path to BTC.
                        if requested_strategy in ("scalp", "flip") and not specialist_market_allowed(asset, timeframe):
                            continue
                        evidence_key = (asset, timeframe, requested_strategy)
                        if evidence_key not in evidence_cache:
                            try:
                                if requested_strategy == "snipe":
                                    evidence_cache[evidence_key] = snipe_strategy_decision(asset, timeframe, conn)
                                elif requested_strategy == "scalp":
                                    # SCALP is an independent strategy; never relabel
                                    # a high-flip fallback as a scalp entry.
                                    evidence_cache[evidence_key] = scalp_strategy_decision(asset, timeframe, conn)
                                elif requested_strategy in ("risky", "flip", "hold"):
                                    evidence_cache[evidence_key] = three_brain_decision(asset, timeframe, conn)
                                else:
                                    evidence_cache[evidence_key] = three_brain_decision(
                                        asset, timeframe, conn,
                                        primary_initial=(requested_strategy == "initial"),
                                    )
                                    if evidence_cache[evidence_key] is None and requested_strategy in ("hold", "mixed"):
                                        evidence_cache[evidence_key] = high_flip_fallback_decision(
                                            asset, timeframe, conn, min_indicator_votes=2,
                                        )
                            except Exception as exc:
                                print(f"MEMBER_STRATEGY_EVIDENCE_RETRY asset={asset} strategy={requested_strategy} tf={timeframe}m error={type(exc).__name__}", flush=True)
                                evidence_cache[evidence_key] = None
                        evidence = evidence_cache[evidence_key]
                        if requested_strategy == "hold" and timeframe in (60, 240):
                            hold_evidence = float((evidence or {}).get("evidence_score") or 0)
                            hold_available = bool(evidence and evidence.get("direction") in ("UP", "DOWN"))
                            for display_tf in (5, 15):
                                for display_plan in strategy_display.setdefault((asset, display_tf), {}).values():
                                    if hold_available:
                                        display_plan["hold_pct"] = max(0, min(100, hold_evidence))
                        displayable = (
                            timeframe in (5, 15)
                            and requested_strategy in ("initial", "scalp", "snipe", "flip")
                            and (requested_strategy in ("initial", "snipe") or asset == "BTC")
                        )
                        if requested_strategy == "initial" and evidence:
                            previous_initial = initial_direction_cache.get((asset, timeframe))
                            if publish_initial_market_call(
                                asset, timeframe, evidence, previous_direction=previous_initial,
                            ):
                                initial_direction_cache[(asset, timeframe)] = str(
                                    evidence.get("direction") or ""
                                ).upper()
                        if not evidence or evidence.get("direction") not in ("UP", "DOWN"):
                            if displayable:
                                strategy_display.setdefault((asset, timeframe), {})[requested_strategy.upper()] = {
                                    "strategy": requested_strategy.upper(), "direction": "WAIT",
                                    "action": "WAIT · EVIDENCE NOT CONFIRMED", "status": "WATCHING",
                                    "evidence_pct": 0, "flip_risk_pct": 100,
                                    "entry_block_reason": "Waiting for fresh independent market evidence.",
                                    "performance": strategy_performance_cache.get(requested_strategy, {}),
                                }
                            continue
                        votes = int((evidence.get("brain_consensus") or {}).get("votes", 0) or 0)
                        active = int((evidence.get("brain_consensus") or {}).get("active_brains", 0) or 0)
                        score = float(evidence.get("evidence_score") or 0)
                        high_flip = evidence.get("risk_tier") == "HIGH_FLIP_RISK"
                        previous_direction = None
                        if requested_strategy == "flip":
                            prior_call = conn.execute(
                                "SELECT j.original_direction FROM jarvis_strategy_journal j "
                                "JOIN jarvis_strategy_accounts a ON a.user_id=j.user_id AND a.strategy='flip' "
                                "WHERE j.user_id=%s AND j.asset=%s AND j.strategy='INITIAL' "
                                "AND j.entry_at >= a.baseline_at "
                                "ORDER BY j.entry_at DESC LIMIT 1", (user_id, asset)
                            ).fetchone()
                            previous_direction = str(prior_call[0]).upper() if prior_call else None
                        strategy_ok, strategy_reason = jarvis_strategy_gate(
                            requested_strategy, evidence, previous_direction=previous_direction
                        )
                        minimum_score = {"initial": 65, "scalp": 80, "snipe": 75, "flip": 80}.get(requested_strategy, 65)
                        secondary_veto = evidence.get("secondary_veto") or {}
                        initial_safety_veto = (
                            requested_strategy == "initial" and (
                                bool(secondary_veto.get("high_impact_news_risk"))
                                or bool(secondary_veto.get("bot_conflict"))
                                or bool(secondary_veto.get("opposing_venue"))
                                or float(evidence.get("flip_risk_meter_pct") or 0) >= 60
                            )
                        )
                        previous_initial = initial_direction_cache.get((asset, timeframe)) if requested_strategy == "initial" else None
                        initial_reversal_pending = bool(
                            requested_strategy == "initial" and jarvis_initial_reversal_pending(
                                previous_initial, evidence["direction"], votes, active, score, 65
                            )
                        )
                        display_qualified = bool(
                            strategy_ok and votes >= 2 and score >= minimum_score
                            and not initial_safety_veto and not initial_reversal_pending
                        )
                        if displayable:
                            plan_price = float(evidence.get("price") or 0)
                            plan_stop_pct = min(2.0, max(0.25, float(
                                evidence.get("suggested_stop_distance_pct") or 0.5
                            )))
                            plan_multiple = {"snipe": 1.8, "scalp": 1.25}.get(requested_strategy, 1.5)
                            plan_sign = 1 if evidence["direction"] == "UP" else -1
                            flow_packet = (((evidence.get("brain1") or {}).get("shared_evidence") or {}).get("binance_flow") or {})
                            pressure_inputs = []
                            for raw_pressure in (flow_packet.get("flow_imbalance"), flow_packet.get("book_imbalance")):
                                try:
                                    if raw_pressure is not None:
                                        pressure_inputs.append(max(-1.0, min(1.0, float(raw_pressure))))
                                except (TypeError, ValueError):
                                    pass
                            pressure_imbalance = sum(pressure_inputs) / len(pressure_inputs) if pressure_inputs else None
                            buy_pressure_pct = round(50.0 + 50.0 * pressure_imbalance, 1) if pressure_imbalance is not None else None
                            sell_pressure_pct = round(100.0 - buy_pressure_pct, 1) if buy_pressure_pct is not None else None
                            planned_entry = plan_price if display_qualified and plan_price > 0 else None
                            planned_target = (
                                plan_price * (1 + plan_sign * plan_stop_pct * plan_multiple / 100.0)
                                if planned_entry is not None else None
                            )
                            planned_stop = (
                                plan_price * (1 - plan_sign * plan_stop_pct / 100.0)
                                if planned_entry is not None else None
                            )
                            if requested_strategy not in strategy_performance_cache:
                                perf_snapshot = strategy_account_snapshot(conn, user_id, requested_strategy)
                                outcome_rows = conn.execute("""
                                  SELECT e.outcome FROM jarvis_strategy_account_events e
                                  JOIN jarvis_strategy_accounts a
                                    ON a.user_id=e.user_id AND a.strategy=e.strategy
                                  WHERE e.user_id=%s AND e.strategy=%s
                                  ORDER BY e.recorded_at DESC,e.id DESC LIMIT 500
                                """, (user_id, requested_strategy)).fetchall()
                                streaks = streak_review([row[0] for row in outcome_rows])
                                strategy_performance_cache[requested_strategy] = {
                                    "wins": int(perf_snapshot.get("wins") or 0),
                                    "losses": int(perf_snapshot.get("losses") or 0),
                                    "flips": int(perf_snapshot.get("flips") or 0),
                                    "settled_trades": int(perf_snapshot.get("settled_trades") or 0),
                                    "sample": int(perf_snapshot.get("settled_trades") or 0),
                                    "win_rate": perf_snapshot.get("win_rate_pct"),
                                    "current_streak": int(streaks.get("current_win_streak") or 0),
                                    "best_streak": int(streaks.get("best_win_streak") or 0),
                                }
                            display_block_reason = (
                                "Second Brain safety veto: " + ", ".join(
                                    key for key, active_veto in (
                                        ("high-impact news risk", secondary_veto.get("high_impact_news_risk")),
                                        ("existing bot disagreement", secondary_veto.get("bot_conflict")),
                                        ("opposing venue", secondary_veto.get("opposing_venue")),
                                        ("high reversal risk", float(evidence.get("flip_risk_meter_pct") or 0) >= 60),
                                    ) if active_veto
                                )
                                if initial_safety_veto else (
                                    "Reversal held only until a fresh 2-of-3 majority reaches the 65 evidence floor with no hard safety veto."
                                    if initial_reversal_pending else (
                                        "" if display_qualified else str(strategy_reason or "Independent strategy confirmation is not complete.")
                                    )
                                )
                            )
                            strategy_display.setdefault((asset, timeframe), {})[requested_strategy.upper()] = {
                                "strategy": requested_strategy.upper(),
                                "direction": evidence["direction"] if display_qualified else "WATCH",
                                "action": "DIRECTION CONFIRMED · ENTRY WAITING" if display_qualified else "WAIT · NEEDS CONFIRMATION",
                                "status": "CONFIRMED" if display_qualified else "WATCHING",
                                "global_direction": evidence["direction"] if display_qualified else "WATCH",
                                "global_action": "DIRECTION CONFIRMED · ENTRY WAITING" if display_qualified else "WAIT · NEEDS CONFIRMATION",
                                "global_status": "CONFIRMED" if display_qualified else "WATCHING",
                                "global_entry_block_reason": display_block_reason,
                                "evidence_pct": score,
                                "up_evidence_pct": float(evidence.get("up_evidence_pct") or (score if evidence["direction"] == "UP" else 0)),
                                "down_evidence_pct": float(evidence.get("down_evidence_pct") or (score if evidence["direction"] == "DOWN" else 0)),
                                "hold_pct": evidence.get("hold_confidence_pct", evidence.get("hold_pct")),
                                "sell_pct": evidence.get("sell_pressure_pct", evidence.get("sell_pct")),
                                "flip_risk_pct": evidence.get("flip_risk_meter_pct"),
                                "risk_tier": str(evidence.get("risk_tier") or "STANDARD"),
                                "risk_reason": str(evidence.get("risk_reason") or ""),
                                "planned_entry_price": planned_entry,
                                "entry_price": planned_entry,
                                "buy_pct": buy_pressure_pct,
                                "buy_pressure_pct": buy_pressure_pct,
                                "sell_pct": sell_pressure_pct,
                                "sell_pressure_pct": sell_pressure_pct,
                                "pressure_basis": "Average of live executed-flow and displayed-order-book imbalance; not win probability",
                                "entry_status": "REFERENCE ONLY · PAPER ENTRY REQUIRES STRATEGY TRIGGER" if planned_entry is not None else "WAIT · ENTRY NOT QUALIFIED",
                                "planned_target_price": planned_target,
                                "planned_stop_price": planned_stop,
                                "safe_exit_price": planned_target,
                                "safe_exit_roi_pct": (plan_stop_pct * plan_multiple) if planned_entry is not None else None,
                                "performance": strategy_performance_cache[requested_strategy],
                                "entry_block_reason": display_block_reason,
                            }
                        if not strategy_ok:
                            continue
                        if requested_strategy == "initial":
                            if votes < 2 or score < 65:
                                continue
                        elif high_flip and (votes < 1 or score < 50):
                            continue
                        elif not high_flip and (votes < 2 or score < 65):
                            continue

                        selected_strategy = requested_strategy
                        if requested_strategy == "mixed":
                            selected_strategy = (
                                "snipe" if bool((evidence.get("brain2") or {}).get("snipe_candidate"))
                                else ("scalp" if timeframe == 5 else "hold")
                            )
                        if selected_strategy == "snipe" and not bool(
                            (evidence.get("brain2") or {}).get("snipe_candidate")
                        ):
                            continue

                        if selected_strategy == "initial":
                            # Always publish the live majority call; learning still
                            # records outcomes but cannot silence the primary read.
                            learning_ok, strategy_sample, strategy_rate = True, 0, None
                        else:
                            learning_ok, strategy_sample, strategy_rate = account_learning_gate(
                                conn, user_id, asset, timeframe, selected_strategy
                            )
                            if not learning_ok:
                                print(
                                    f"JARVIS_STRATEGY_LEARNING_VETO asset={asset} strategy={selected_strategy} "
                                    f"tf={timeframe}m sample={strategy_sample} fresh_baseline_win_rate={strategy_rate}% "
                                    f"threshold=40%", flush=True
                                )
                                if displayable:
                                    blocked_plan = strategy_display.get((asset, timeframe), {}).get(selected_strategy.upper())
                                    if blocked_plan:
                                        blocked_plan.update({
                                            "direction": "WATCH",
                                            "action": "WAIT · LEARNING PROTECTION",
                                            "status": "PAUSED BY LEARNING",
                                            "planned_entry_price": None,
                                            "planned_target_price": None,
                                            "planned_stop_price": None,
                                            "safe_exit_price": None,
                                            "safe_exit_roi_pct": None,
                                            "entry_block_reason": f"Recent settled results are below the 40% safety floor ({strategy_rate}% across {strategy_sample} outcomes).",
                                        })
                                continue

                        # Cooldown and duplicate protection are strategy-specific.
                        if conn.execute("""
                          SELECT 1 FROM obsidian_member_paper_positions
                          WHERE user_id=%s AND asset=%s AND strategy=%s AND status='OPEN'
                          LIMIT 1
                        """, (user_id, asset, selected_strategy)).fetchone():
                            continue
                        if conn.execute("""
                          SELECT 1 FROM obsidian_member_paper_positions
                          WHERE user_id=%s AND asset=%s AND strategy=%s AND status='CLOSED'
                            AND closed_at > now() - (%s * interval '1 minute')
                          LIMIT 1
                        """, (user_id, asset, selected_strategy, timeframe)).fetchone():
                            continue

                        # The strategy-owned fresh-baseline learning gate above is
                        # authoritative; do not let the legacy shared-run history
                        # veto one specialist using another strategy's outcomes.
                        candidate = (selected_strategy, timeframe, evidence, votes, score)
                        if chosen is None or score > chosen[4]:
                            chosen = candidate
                        # Evaluate the other configured horizon too; select the
                        # strongest qualified entry only after both are reviewed.
                        continue

                    if not chosen:
                        continue

                    strategy, timeframe, evidence, votes, score = chosen
                    strategy_open_count = conn.execute(
                        "SELECT count(*) FROM obsidian_member_paper_positions "
                        "WHERE user_id=%s AND strategy=%s AND status='OPEN'",
                        (user_id, strategy),
                    ).fetchone()[0]
                    if open_count >= max_open or int(strategy_open_count or 0) >= 3:
                        print(f"MEMBER_PAPER_CAPACITY asset={asset} strategy={strategy} total_cap={max_open} strategy_cap=3", flush=True)
                        continue
                    price = float(evidence.get("price") or 0)
                    strategy_snapshot = strategy_account_snapshot(conn, user_id, strategy)
                    today_strategy_pnl = conn.execute(
                        "SELECT COALESCE(sum(realized_pnl),0) FROM obsidian_member_paper_positions "
                        "WHERE user_id=%s AND strategy=%s AND status='CLOSED' "
                        "AND closed_at >= date_trunc('day',now())",
                        (user_id, strategy),
                    ).fetchone()[0]
                    if member_entries_locked:
                        print(
                            f"MEMBER_PAPER_ENTRY_PAUSED user={user_id} asset={asset} "
                            f"strategy={strategy} reason=account_protection_lock",
                            flush=True,
                        )
                        locked_plan = strategy_display.get((asset, timeframe), {}).get(strategy.upper())
                        if locked_plan and locked_plan.get("status") == "CONFIRMED":
                            locked_plan.update({
                                "status": "ENTRY LOCKED",
                                "action": "DIRECTION CONFIRMED · ACCOUNT LOSS LIMIT",
                                "entry_block_reason": "Account daily-loss protection is active. Jarvis continues monitoring; new paper entries are paused.",
                            })
                        continue
                    if float(today_strategy_pnl or 0) <= -(strategy_snapshot["starting_balance"] * 0.03):
                        print(f"JARVIS_STRATEGY_DAILY_LOCK strategy={strategy} pnl={float(today_strategy_pnl or 0):.2f} analysis_continues=true", flush=True)
                        for locked_tf in (5, 15):
                            locked_plan = strategy_display.get((asset, locked_tf), {}).get(strategy.upper())
                            if locked_plan:
                                locked_plan.update({
                                    "status": "ENTRY LOCKED",
                                    "action": "DIRECTION CONFIRMED · STRATEGY LOSS LIMIT",
                                    "entry_block_reason": "This strategy reached its daily paper-loss limit. Jarvis continues monitoring; new entries are paused.",
                                })
                        continue
                    reserved = conn.execute(
                        "SELECT COALESCE(sum(notional),0) FROM obsidian_member_paper_positions "
                        "WHERE user_id=%s AND strategy=%s AND status='OPEN'",
                        (user_id, strategy),
                    ).fetchone()[0]
                    strategy_snapshot["balance"] = max(0.0, strategy_snapshot["balance"] - float(reserved or 0))
                    notional = stake_for_account(strategy_snapshot)
                    if notional is None:
                        print("JARVIS_ACCOUNT_STAKE_VETO strategy=" + strategy, flush=True)
                        continue
                    stop_pct = min(2.0, max(0.25, float(
                        evidence.get("suggested_stop_distance_pct") or 0.5
                    )))
                    if price <= 0:
                        continue
                    high_flip = evidence.get("risk_tier") == "HIGH_FLIP_RISK"
                    reward_multiple = {"snipe": 1.8, "scalp": 1.25, "hold": 2.0}.get(strategy, 1.5)
                    target_pct = stop_pct * reward_multiple
                    sign = 1 if evidence["direction"] == "UP" else -1
                    stop = price * (1 - sign * stop_pct / 100.0)
                    target = price * (1 + sign * target_pct / 100.0)
                    opened = utcnow()
                    expires = opened.timestamp() + int(timeframe) * 60
                    reason = dict(evidence)
                    reason["member_auto_entry"] = {
                        "strategy": strategy, "brain_votes": votes,
                        "evidence_score": score, "required_score": 50 if high_flip else 65,
                        "risk_tier": "HIGH_FLIP_RISK" if high_flip else "STANDARD",
                        "flip_risk_meter_pct": evidence.get("flip_risk_meter_pct"),
                        "risk_reason": evidence.get("risk_reason"),
                        "explanation": (
                            "High-flip-risk fallback: two chart indicators align with the completed higher-timeframe trend; reduced paper size and strict stop apply."
                            if high_flip else
                            "Independent opt-in paper strategy: this strategy passed its own flow/chart, venue-conflict, learning, cooldown and risk checks."
                        ),
                        "risk": {
                            "stop_pct": stop_pct, "target_pct": target_pct,
                            "reward_multiple": reward_multiple,
                            "max_allocation_pct": 0.15 if high_flip else 0.5, "estimated_cost_pct": 0.30,
                        },
                    }
                    position_id = str(uuid.uuid4())
                    journal_strategy = {"initial": "INITIAL", "risky": "RISKY", "snipe": "SNIPE", "scalp": "SCALP", "hold": "HOLD", "flip": "FLIP"}.get(strategy, "INITIAL")
                    journal_args = {
                        "user_id": user_id, "position_id": position_id,
                        "asset": asset, "timeframe": timeframe,
                        "direction": evidence["direction"], "entry_price": price,
                        "evidence": reason, "entry_at": opened,
                    }
                    with conn.transaction():
                        conn.execute("""
                          INSERT INTO obsidian_member_paper_positions
                            (id,user_id,asset,symbol,direction,strategy,timeframe_minutes,
                             entry_price,notional,stop_price,target_price,opened_at,expires_at,reasoning)
                          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,to_timestamp(%s),%s)
                        """, (position_id, user_id, asset, asset + "USDT",
                              evidence["direction"], strategy, timeframe, price, notional,
                              stop, target, opened, expires, Jsonb(reason)))
                        # Each strategy owns its own journal row and performance history.
                        jarvis_record_entry(conn, strategy=journal_strategy, **journal_args)
                    open_count += 1
                    print(
                        f"MEMBER_PAPER_AUTO_ENTRY user={user_id} asset={asset} "
                        f"strategy={strategy} tf={timeframe} side={evidence['direction']} "
                        f"score={score:.1f} votes={votes}/3 risk={evidence.get('risk_tier', 'STANDARD')} "
                        f"entry={price:.8f} target={target:.8f} stop={stop:.8f}",
                        flush=True,
                    )
            if member_entries_locked:
                for locked_market_plans in strategy_display.values():
                    for locked_market_plan in locked_market_plans.values():
                        if locked_market_plan.get("status") == "CONFIRMED":
                            locked_market_plan.update({
                                "status": "ENTRY LOCKED",
                                "action": "DIRECTION CONFIRMED · ACCOUNT LOSS LIMIT",
                                "entry_block_reason": "Account daily-loss protection is active. Jarvis continues monitoring; new paper entries are paused.",
                            })
            # Push one complete member board in a single request rather than
            # issuing a separate network round-trip for every market window.
            market_updates = []
            for (display_asset, display_tf), by_strategy in strategy_display.items():
                if "INITIAL" not in by_strategy:
                    by_strategy["INITIAL"] = {
                        "strategy": "INITIAL", "direction": "WAIT",
                        "action": "WAIT · INITIAL MAJORITY PENDING",
                        "status": "WATCHING", "evidence_pct": 0,
                        "flip_risk_pct": 100,
                        "entry_block_reason": "Waiting for the independent Initial majority.",
                        "performance": strategy_performance_cache.get("initial", {}),
                    }
                names = ["INITIAL"]
                if display_asset=="BTC" and display_tf in (5,15):
                    names.append("KINGS_5_CANDLE")
                if str(member_plan).lower() in ("premium", "insane"):
                    if specialist_market_allowed(display_asset, display_tf):
                        names += ["SCALP"]
                    if snipe_market_allowed(display_asset, display_tf):
                        names += ["SNIPE"]
                    if specialist_market_allowed(display_asset, display_tf):
                        names += ["FLIP"]
                plans = [
                    by_strategy.get(name, {
                        "strategy": name, "direction": "WAIT",
                        "action": "WAIT · STRATEGY CHECK PENDING",
                        "status": "WATCHING", "evidence_pct": 0,
                        "flip_risk_pct": 100,
                        "entry_block_reason": "No qualified setup on this market window yet.",
                        "performance": strategy_performance_cache.get(name.lower(), {}),
                    })
                    for name in names
                ]
                market_updates.append({
                    "asset": display_asset, "timeframe": display_tf, "strategies": plans,
                })
            publish_worker_strategy_updates(market_updates, user_id)
            if owner_user_id and str(user_id) == owner_user_id:
                # Share only strategy decisions globally; member performance
                # remains private and is delivered in the per-member overlay.
                public_updates = []
                for market_update in market_updates:
                    public_plans = []
                    for plan in market_update["strategies"]:
                        public_plan = dict(plan)
                        public_plan["direction"] = plan.get("global_direction", plan.get("direction", "WATCH"))
                        public_plan["action"] = plan.get("global_action", plan.get("action", "WAIT"))
                        public_plan["status"] = plan.get("global_status", plan.get("status", "WATCHING"))
                        public_plan["entry_block_reason"] = plan.get("global_entry_block_reason", plan.get("entry_block_reason", ""))
                        public_plan["performance"] = {}
                        for private_key in ("global_direction", "global_action", "global_status", "global_entry_block_reason"):
                            public_plan.pop(private_key, None)
                        public_plans.append(public_plan)
                    public_updates.append({
                        "asset": market_update["asset"],
                        "timeframe": market_update["timeframe"],
                        "strategies": public_plans,
                    })
                publish_worker_strategy_updates(public_updates, global_update=True)
        except psycopg.OperationalError as exc:
            print(f"MEMBER_PAPER_DB_RECONNECT sqlstate={getattr(exc, 'sqlstate', None)}", flush=True)
            raise
        except Exception as exc:
            diag = getattr(exc, "diag", None)
            sqlstate = getattr(exc, "sqlstate", None)
            constraint = getattr(diag, "constraint_name", None) if diag else None
            detail = getattr(diag, "message_detail", None) if diag else None
            print(
                f"MEMBER_PAPER_SCAN_RETRY user={user_id} error={type(exc).__name__} "
                f"message={str(exc)[:180]} sqlstate={sqlstate} "
                f"constraint={constraint} detail={str(detail or '')[:180]}",
                flush=True,
            )


def kings_five_candle_background_loop():
    """Independently evaluate completed BTC candles under a dedicated session lock."""
    while not STOP:
        try:
            with psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=8) as king_lock_conn:
                lock_acquired = False
                while not STOP and not lock_acquired:
                    lock_acquired = bool(
                        king_lock_conn.execute("SELECT pg_try_advisory_lock(781204996)").fetchone()[0]
                    )
                    if not lock_acquired:
                        print("KINGS_5_CANDLE_LOCK_WAIT another scanner owns the method; retrying in 5s", flush=True)
                        for _ in range(5):
                            if STOP:
                                return
                            time.sleep(1)
                if STOP:
                    return
                print("KINGS_5_CANDLE_ENGINE_STARTED independent_lock=true mode=paper", flush=True)
                last_completed = {}
                while not STOP:
                    # Keep the lock session alive and detect a dropped connection before publishing.
                    king_lock_conn.execute("SELECT 1")
                    for timeframe, interval in ((5, "5m"), (15, "15m")):
                        if STOP:
                            break
                        try:
                            rows = fetch_json("klines", {"symbol": "BTCUSDT", "interval": interval, "limit": 40})
                            if not isinstance(rows, list) or len(rows) < 30:
                                plan = {
                                    "strategy": "KINGS_5_CANDLE", "direction": "WAIT",
                                    "action": "WAIT · CANDLE HISTORY WARMING",
                                    "status": "WATCHING", "evidence_pct": 0, "flip_risk_pct": 100,
                                    "reason": "Waiting for at least 30 BTC candles before evaluating the five-candle structure.",
                                    "entry_block_reason": "Candle history is warming; no paper entry is allowed.",
                                }
                                candle_key = "warming"
                            else:
                                completed = rows[-2]
                                candle_key = str(completed[6])
                                if last_completed.get(timeframe) == candle_key:
                                    continue
                                plan = analyze_five_candle("BTC", timeframe, rows)
                                if plan.get("direction") in ("UP", "DOWN"):
                                    peer = challenge_brain("BTC", {"price": float(completed[4])})
                                    peer_side = str(peer.get("decision") or "WAIT").upper()
                                    if peer_side in ("UP", "DOWN") and peer_side != plan["direction"]:
                                        plan = dict(plan)
                                        plan.update({
                                            "direction": "WAIT", "action": "WAIT · OTHER-BRAIN VETO",
                                            "status": "VETOED · PAPER ENTRY BLOCKED",
                                            "entry_price": None, "target_price": None, "stop_price": None,
                                            "planned_entry_price": None, "planned_target_price": None,
                                            "planned_stop_price": None,
                                            "entry_block_reason": str(peer.get("reason") or "Independent brain confirmed the opposing direction.")[:220],
                                            "veto_source": peer.get("source", "COINBASE"),
                                        })
                                        print(f"KINGS_5_CANDLE_VETO tf={timeframe}m source={peer.get('source')} reason={str(peer.get('reason') or peer_side)[:120]}", flush=True)
                                    else:
                                        print(f"KINGS_5_CANDLE_PEER_REVIEW tf={timeframe}m result={peer_side} action={'CONFIRM' if peer_side == plan['direction'] else 'ABSTAIN_NO_VETO'}", flush=True)
                                plan = dict(plan)
                                plan["reason"] = str(plan.get("reason") or plan.get("entry_block_reason") or "Five-candle structure evaluated from completed candles.")[:240]
                                plan["relative_volume"] = plan.get("volume_ratio")
                            last_completed[timeframe] = candle_key
                            print(
                                f"KINGS_5_CANDLE_SCAN asset=BTC tf={timeframe}m direction={plan.get('direction')} "
                                f"status={plan.get('status')} candle_close={candle_key}",
                                flush=True,
                            )
                            sent = publish_worker_strategy_updates(
                                [{"asset": "BTC", "timeframe": timeframe, "strategies": [plan]}],
                                global_update=True,
                            )
                            print(
                                f"KINGS_5_CANDLE_PUBLISH tf={timeframe}m success={str(bool(sent)).lower()} "
                                f"direction={plan.get('direction')}",
                                flush=True,
                            )
                        except Exception as exc:
                            print(
                                f"KINGS_5_CANDLE_LOOP_RETRY tf={timeframe}m error={type(exc).__name__} "
                                f"message={str(exc)[:160]}",
                                flush=True,
                            )
                    for _ in range(5):
                        if STOP:
                            return
                        time.sleep(1)
        except psycopg.OperationalError as exc:
            print(
                f"KINGS_5_CANDLE_LOCK_RECONNECT error={type(exc).__name__} "
                f"sqlstate={getattr(exc, 'sqlstate', None)}",
                flush=True,
            )
            time.sleep(5)
        except Exception as exc:
            print(f"KINGS_5_CANDLE_ENGINE_RETRY error={type(exc).__name__} message={str(exc)[:160]}", flush=True)
            time.sleep(5)


def member_paper_background_loop():
    """Run member paper accounts under a lock independent of the global test run."""
    while not STOP:
        try:
            with psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=8) as member_conn:
                while not STOP and not member_conn.execute(
                    "SELECT pg_try_advisory_lock(781204994)"
                ).fetchone()[0]:
                    time.sleep(5)
                if STOP:
                    return
                # Global worker startup has already prepared the shared journal schema.
                print("JARVIS_CONTINUOUS_LEARNING_READY journal=persistent strategies=INITIAL,RISKY,SCALP,SNIPE,FLIP,HOLD assets=7 timeframes=5,15,60,240 mode=paper", flush=True)
                member_ids = [row[0] for row in member_conn.execute("SELECT id FROM app_users WHERE status='active'").fetchall()]
                ensure_strategy_accounts(member_conn, member_ids)
                sync_strategy_account_events(member_conn)
                print("JARVIS_SIX_STRATEGY_ACCOUNTS_READY accounts=6 starting_balance=100 goal_profit=500 stake_range=1-10 baseline=reset_without_deleting_history", flush=True)
                print("OBSIDIAN_MEMBER_PAPER_ENGINE_STARTED independent_lock=true", flush=True)
                last_heartbeat = time.monotonic()
                while not STOP:
                    try:
                        settle_member_paper_positions(member_conn)
                        sync_strategy_account_events(member_conn)
                        scan_member_auto_paper_trades(member_conn)
                        if time.monotonic() - last_heartbeat >= 60:
                            open_positions, closed_positions = member_conn.execute("""
                              SELECT count(*) FILTER (WHERE status='OPEN'),
                                     count(*) FILTER (WHERE status='CLOSED')
                              FROM obsidian_member_paper_positions
                            """).fetchone()
                            print(
                                f"JARVIS_HEARTBEAT mode=paper open_positions={int(open_positions or 0)} "
                                f"closed_positions={int(closed_positions or 0)} "
                                f"scanned_at={utcnow().isoformat()}",
                                flush=True,
                            )
                            last_heartbeat = time.monotonic()
                    except psycopg.OperationalError as exc:
                        print(f"MEMBER_PAPER_ENGINE_RECONNECT sqlstate={getattr(exc, 'sqlstate', None)} detail={str(exc)[:240]}", flush=True)
                        raise
                    except Exception as exc:
                        diag = getattr(exc, "diag", None)
                        constraint = getattr(diag, "constraint_name", None) if diag else None
                        print(
                            f"MEMBER_PAPER_ENGINE_RETRY error={type(exc).__name__} "
                            f"sqlstate={getattr(exc, 'sqlstate', None)} constraint={constraint} "
                            f"detail={str(exc)[:240]}",
                            flush=True,
                        )
                    time.sleep(SCAN_SECONDS)
        except Exception as exc:
            print(f"MEMBER_PAPER_ENGINE_CONNECT_RETRY error={type(exc).__name__}", flush=True)
            time.sleep(5)




def apply_configured_one_time_premium_grant(conn):
    """Apply one explicitly configured 30-day Premium grant once, without touching Stripe."""
    email = os.getenv("OBSIDIAN_ONE_TIME_PREMIUM_GRANT_EMAIL", "").strip().lower()
    owner_email = os.getenv("OBSIDIAN_OWNER_EMAIL", "").strip().lower()
    if not email:
        print("OBSIDIAN_ONE_TIME_PREMIUM_GRANT configured=false", flush=True)
        return
    conn.execute("SELECT pg_advisory_lock(781204995)")
    try:
        print("OBSIDIAN_ONE_TIME_PREMIUM_GRANT configured=true", flush=True)
        conn.execute("""
          CREATE TABLE IF NOT EXISTS obsidian_one_time_membership_grants (
            email TEXT PRIMARY KEY,
            plan TEXT NOT NULL,
            granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            applied_by UUID NOT NULL REFERENCES app_users(id)
          )
        """)
        if conn.execute("SELECT 1 FROM obsidian_one_time_membership_grants WHERE email=%s", (email,)).fetchone():
            print("OBSIDIAN_ONE_TIME_PREMIUM_GRANT already_applied=true", flush=True)
            return
        member = conn.execute(
            "SELECT id,status,email_verified_at FROM app_users WHERE lower(email)=%s", (email,)
        ).fetchone()
        owner = conn.execute(
            "SELECT id FROM app_users WHERE lower(email)=%s AND status='active'", (owner_email,)
        ).fetchone() if owner_email else None
        if not member or member[1] != "active" or member[2] is None or not owner:
            print("OBSIDIAN_ONE_TIME_PREMIUM_GRANT waiting_for_active_verified_account=true", flush=True)
            return
        conn.execute("""
          CREATE TABLE IF NOT EXISTS app_temporary_membership_grants (
            user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
            plan TEXT NOT NULL CHECK (plan='premium'),
            granted_by UUID NOT NULL REFERENCES app_users(id),
            granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            expires_at TIMESTAMPTZ NOT NULL,
            note TEXT
          )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS app_temporary_membership_grants_expiry_idx ON app_temporary_membership_grants(expires_at)")
        with conn.transaction():
            existing = conn.execute("""
              SELECT b.plan FROM app_billing_accounts b
              WHERE b.user_id=%s AND b.status IN ('active','trialing')
            """, (member[0],)).fetchone()
            if existing and str(existing[0] or "").lower() == "insane":
                print("OBSIDIAN_ONE_TIME_PREMIUM_GRANT skipped_existing_insane=true", flush=True)
                return
            grant = conn.execute("""
              INSERT INTO app_temporary_membership_grants(user_id,plan,granted_by,granted_at,expires_at,note)
              VALUES(%s,'premium',%s,now(),now()+interval '30 days','One-time owner-authorized 30-day Premium access')
              ON CONFLICT(user_id) DO UPDATE SET plan='premium',granted_by=EXCLUDED.granted_by,
                granted_at=now(),expires_at=now()+interval '30 days',
                note='One-time owner-authorized 30-day Premium access'
              RETURNING expires_at
            """, (member[0], owner[0])).fetchone()
            conn.execute("""
              INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
              VALUES(%s,'membership.premium_month_granted','success',%s::jsonb)
            """, (member[0], json.dumps({"plan":"premium","duration_days":30,"granted_by":str(owner[0])})))
            conn.execute("""
              INSERT INTO obsidian_one_time_membership_grants(email,plan,expires_at,applied_by)
              VALUES(%s,'premium',%s,%s)
            """, (email, grant[0], owner[0]))
        print("OBSIDIAN_ONE_TIME_PREMIUM_GRANT applied=true duration_days=30", flush=True)
    finally:
        conn.execute("SELECT pg_advisory_unlock(781204995)")


def reclassify_directional_paper_outcomes(conn):
    """Align current paper scoreboards with Jarvis' directional WIN/LOSS definition."""
    practice = conn.execute("""
      UPDATE obsidian_practice_calls
      SET outcome=CASE WHEN gross_return_pct>0 THEN 'WIN'
                       WHEN gross_return_pct<0 THEN 'LOSS' ELSE 'TIE' END
      WHERE settled_at IS NOT NULL AND gross_return_pct IS NOT NULL
        AND outcome IN ('WIN','LOSS','TIE')
        AND outcome IS DISTINCT FROM
          CASE WHEN gross_return_pct>0 THEN 'WIN'
               WHEN gross_return_pct<0 THEN 'LOSS' ELSE 'TIE' END
    """).rowcount
    member = conn.execute("""
      UPDATE obsidian_member_paper_positions
      SET outcome=CASE
        WHEN exit_reason IN ('CONFIRMED_REVERSAL_EXIT','FLIP_EXIT','MEMBER_FLIPPED') THEN 'FLIP'
        WHEN direction='UP' AND exit_price>entry_price THEN 'WIN'
        WHEN direction='DOWN' AND exit_price<entry_price THEN 'WIN'
        WHEN exit_price=entry_price THEN 'TIE'
        ELSE 'LOSS' END
      WHERE status='CLOSED' AND exit_price IS NOT NULL
        AND outcome IN ('WIN','LOSS','FLIP','TIE')
        AND outcome IS DISTINCT FROM CASE
          WHEN exit_reason IN ('CONFIRMED_REVERSAL_EXIT','FLIP_EXIT','MEMBER_FLIPPED') THEN 'FLIP'
          WHEN direction='UP' AND exit_price>entry_price THEN 'WIN'
          WHEN direction='DOWN' AND exit_price<entry_price THEN 'WIN'
          WHEN exit_price=entry_price THEN 'TIE'
          ELSE 'LOSS' END
    """).rowcount
    journal = conn.execute("""
      UPDATE jarvis_strategy_journal
      SET outcome=CASE
        WHEN exit_reason IN ('CONFIRMED_REVERSAL_EXIT','FLIP_EXIT','MEMBER_FLIPPED') THEN 'FLIP'
        WHEN original_direction='UP' AND exit_price>entry_price THEN 'WIN'
        WHEN original_direction='DOWN' AND exit_price<entry_price THEN 'WIN'
        WHEN exit_price=entry_price THEN 'TIE'
        ELSE 'LOSS' END
      WHERE settled_at IS NOT NULL AND exit_price IS NOT NULL
        AND outcome IN ('WIN','LOSS','FLIP','TIE')
        AND outcome IS DISTINCT FROM CASE
          WHEN exit_reason IN ('CONFIRMED_REVERSAL_EXIT','FLIP_EXIT','MEMBER_FLIPPED') THEN 'FLIP'
          WHEN original_direction='UP' AND exit_price>entry_price THEN 'WIN'
          WHEN original_direction='DOWN' AND exit_price<entry_price THEN 'WIN'
          WHEN exit_price=entry_price THEN 'TIE'
          ELSE 'LOSS' END
    """).rowcount
    events = conn.execute("""
      UPDATE jarvis_strategy_account_events e
      SET outcome=p.outcome
      FROM obsidian_member_paper_positions p
      WHERE e.user_id=p.user_id AND e.position_id=p.id
        AND p.status='CLOSED' AND p.outcome IS NOT NULL
        AND e.outcome IS DISTINCT FROM p.outcome
    """).rowcount
    print(
        f"JARVIS_DIRECTIONAL_OUTCOMES_RECONCILED practice={practice} "
        f"member={member} journal={journal} account_events={events} "
        "pnl_preserved=true legacy_archive_preserved=true",
        flush=True,
    )


def main():
    global STOP
    print(f"OBSIDIAN_WORKER_SHARD_CONFIG shard_id={WORKER_SHARD_ID} shard_count={WORKER_SHARD_COUNT} assignment=stable_helper_ready scanner_sharding=held_until_global_coordination_replacement", flush=True)
    if LIVE_TRADING_ENABLED or PRACTICE_MODE != "paper":
        raise RuntimeError("Safety stop: this worker only permits PAPER mode; live trading must remain disabled")
    # The web service applies numbered SQL migrations at startup. The worker
    # must do the same before starting its member-paper thread, otherwise a
    # rolling deploy can start a scanner against an older strategy CHECK
    # constraint (for example, rejecting INITIAL or FLIP paper positions).
    web_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
    if web_dir not in sys.path:
        sys.path.insert(0, web_dir)
    from db_migrations import apply_pending_migrations
    applied_migrations = apply_pending_migrations()
    print(
        "OBSIDIAN_SCHEMA_MIGRATIONS_READY "
        f"applied={','.join(applied_migrations) if applied_migrations else 'none'}",
        flush=True,
    )
    register_coinbase_assets(MEMBER_COINBASE_ASSETS)
    register_kraken_assets(MEMBER_ASSETS)
    print("OBSIDIAN_PUBLIC_ORDERBOOKS_REGISTERED coinbase=enabled kraken=enabled api_keys=none mode=read_only", flush=True)
    # Start the independent five-candle stream before the shared practice lock.
    threading.Thread(target=kings_five_candle_background_loop, name="jarvis-kings-five-candle", daemon=True).start()
    with psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=8) as conn:
        # Apply the one-off member promotion independently of the long-running practice lock.
        # A separate session lock makes this safe across Render's multiple worker instances.
        apply_configured_one_time_premium_grant(conn)
        # A session-level lock prevents two copies from recording the same run.
        # During Render rolling restarts, wait instead of crashing/restart-looping.
        lock_acquired = False
        lock_wait_started = time.monotonic()
        lock_handoff_attempted = False
        while not STOP:
            lock_acquired = bool(
                conn.execute("SELECT pg_try_advisory_lock(781204993)").fetchone()[0]
            )
            if lock_acquired:
                break
            # A rolling deploy can leave the previous one-instance worker holding
            # the session lock while the replacement waits forever. After 90s,
            # release only older lock-holder sessions from this same Render
            # container address; never terminate a peer from another host.
            if not lock_handoff_attempted and time.monotonic() - lock_wait_started >= 90:
                lock_handoff_attempted = True
                try:
                    old_holders = conn.execute("""
                      SELECT DISTINCT owner.pid
                      FROM pg_locks held
                      JOIN pg_stat_activity owner ON owner.pid=held.pid
                      JOIN pg_stat_activity current_conn ON current_conn.pid=pg_backend_pid()
                      WHERE held.locktype='advisory' AND held.granted
                        AND held.classid=0 AND held.objsubid=1
                        AND held.objid IN (781204993,781204994)
                        AND owner.pid<>current_conn.pid
                        AND owner.backend_start < current_conn.backend_start
                    """).fetchall()
                    released = 0
                    for (old_pid,) in old_holders:
                        if conn.execute("SELECT pg_terminate_backend(%s)", (old_pid,)).fetchone()[0]:
                            released += 1
                    print(f"OBSIDIAN_LOCK_HANDOFF attempted=true old_sessions_released={released}", flush=True)
                except Exception as exc:
                    print(f"OBSIDIAN_LOCK_HANDOFF failed={type(exc).__name__} message={str(exc)[:160]}", flush=True)
            print("OBSIDIAN_LOCK_WAIT another worker owns the run; retrying in 5s", flush=True)
            for _ in range(5):
                if STOP:
                    break
                time.sleep(1)
        if STOP or not lock_acquired:
            print("OBSIDIAN_WORKER_STOPPED during_lock_wait=true", flush=True)
            return
        print("OBSIDIAN_LOCK_ACQUIRED", flush=True)
        # Prepare all shared journals before starting background loops so
        # schema changes never race the live scanner or member-paper thread.
        initialize(conn)
        reclassify_directional_paper_outcomes(conn)
        # Only the process that owns the global run lock may launch shared
        # research/member background loops. During Render rolling deploys,
        # standby instances wait here instead of duplicating provider traffic.
        threading.Thread(target=market_research_refresh_loop, name="obsidian-web-research", daemon=True).start()
        threading.Thread(target=member_paper_background_loop, name="obsidian-member-paper", daemon=True).start()
        # Archive a prior run before this new test token; later restarts keep the current token.
        if FRESH_RUN and LAUNCH_TOKEN:
            previous = conn.execute("""
              SELECT r.run_id FROM obsidian_practice_runs r
              WHERE r.status='running' AND NOT EXISTS (
                SELECT 1 FROM obsidian_practice_launches l
                WHERE l.run_id=r.run_id AND l.launch_token=%s
              ) ORDER BY r.started_at DESC LIMIT 1
            """, (LAUNCH_TOKEN,)).fetchone()
            if previous:
                settle_due(conn, previous[0])
                conn.execute("UPDATE obsidian_practice_runs SET status='legacy_archived',finished_at=now() WHERE run_id=%s", (previous[0],))
                print(f"OBSIDIAN_BASELINE_ARCHIVED run_id={previous[0]} reason=restored_engine_version", flush=True)
        run_id = active_run(conn)
        if not run_id:
            print("OBSIDIAN_PRACTICE_IDLE member_paper_engine=separate_worker_thread waiting_for_global_test_run=true", flush=True)
            while not STOP:
                time.sleep(60)
            return
        while not STOP:
            try:
                settle_due(conn, run_id)
                settled, pending, wins, losses, ties, total = counts(conn, run_id)
                current_equity = paper_equity(conn, run_id)
                if current_equity >= TARGET_EQUITY_USD and pending == 0:
                    conn.execute("UPDATE obsidian_practice_runs SET status='completed',finished_at=now() WHERE run_id=%s", (run_id,))
                    rate = (100.0 * wins / (wins + losses)) if wins + losses else 0.0
                    print(f"OBSIDIAN_PRACTICE_COMPLETED run_id={run_id} reason=equity_goal equity=${current_equity:.2f} target=${TARGET_EQUITY_USD:.2f} settled={settled} total={total} wins={wins} losses={losses} ties={ties} win_rate={rate:.1f}%", flush=True)
                    break
                if total >= MAX_CALLS and pending == 0:
                    conn.execute("UPDATE obsidian_practice_runs SET status='safety_limit_reached',finished_at=now() WHERE run_id=%s", (run_id,))
                    print(f"OBSIDIAN_PRACTICE_STOPPED run_id={run_id} reason=emergency_call_ceiling total={total} equity=${current_equity:.2f} target=${TARGET_EQUITY_USD:.2f}", flush=True)
                    break
                # The hidden target is $5,000 simulated equity. A settled-trade
                # checkpoint is informational; it must not stop the practice run.
                if total < MAX_CALLS and current_equity < TARGET_EQUITY_USD:
                    scan_best_opportunity(conn, run_id)

                conn.execute("UPDATE obsidian_practice_runs SET last_scan_at=now() WHERE run_id=%s", (run_id,))
                time.sleep(SCAN_SECONDS)
            except Exception as exc:
                if _is_connection_closed_error(exc):
                    # A rolling deploy deliberately terminates the previous
                    # lock-holding DB session. Stop this entire process so its
                    # member/research daemon threads cannot keep publishing
                    # from a stale worker after the new instance takes over.
                    STOP = True
                    print(
                        f"OBSIDIAN_LOCK_CONNECTION_LOST stopping_stale_worker error={type(exc).__name__}",
                        flush=True,
                    )
                    raise SystemExit(1)
                print(f"WORKER_LOOP_RETRY error={type(exc).__name__}", flush=True)
                time.sleep(SCAN_SECONDS)
        if run_id and not STOP:
            print("OBSIDIAN_GLOBAL_TEST_FINISHED member_paper_engine=separate_worker_thread_continues", flush=True)
            while not STOP:
                time.sleep(60)
        print(f"OBSIDIAN_PRACTICE_STOPPED run_id={run_id}", flush=True)


if __name__ == "__main__":
    main()
