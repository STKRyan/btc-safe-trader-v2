"""Read-only cross-venue intelligence for Jarvis Obsidian.

Coinbase is handled by independent_brain_feeds.py. This module adds public
Polymarket and Kalshi market discovery plus optional CoinGlass derivatives
context. It never authenticates to member accounts or places orders.

Venue prices are comparable only when event wording, outcome, expiry and
settlement rules match. Discovery results are context, not executable quotes.
"""
from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")
_CACHE = {}
_LOCK = threading.RLock()
_TTL = max(15, int(os.getenv("JARVIS_CROSS_VENUE_CACHE_SECONDS", "30")))
# CoinGlass Hobbyist plans allow 30 requests/minute; 3 endpoints x 7 assets
# need a separate slower cache so a full scan stays comfortably under quota.
_COINGLASS_TTL = max(90, int(os.getenv("JARVIS_COINGLASS_CACHE_SECONDS", "120")))
_COINGLASS_CACHE = {}
_COINGLASS_CACHE_LOCK = threading.RLock()
_COINGLASS_AUTH_PROBE_LOCK = threading.Lock()
_COINGLASS_AUTH_PROBE = None
_TIMEOUT = max(3, min(10, int(os.getenv("JARVIS_CROSS_VENUE_TIMEOUT_SECONDS", "6"))))
_COINGLASS_KEY = os.getenv("COINGLASS_API_KEY", "").strip()


def _get_json(url, headers=None):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Jarvis-Obsidian-Paper-Research/1.0",
                 "Accept": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _asset_terms(asset):
    aliases = {"BTC": ("BTC", "BITCOIN"), "ETH": ("ETH", "ETHEREUM"),
               "SOL": ("SOL", "SOLANA"), "XRP": ("XRP", "RIPPLE"),
               "DOGE": ("DOGE", "DOGECOIN"), "BNB": ("BNB",),
               "HYPE": ("HYPE", "HYPERLIQUID")}
    return aliases.get(str(asset).upper(), (str(asset).upper(),))


def _mentions_asset(text, asset):
    upper = str(text or "").upper()
    return any(re.search(r"(?<![A-Z0-9])" + re.escape(term) + r"(?![A-Z0-9])", upper)
               for term in _asset_terms(asset))


def _clob_book(token_id):
    url = "https://clob.polymarket.com/book?" + urllib.parse.urlencode({"token_id": token_id})
    payload = _get_json(url)
    bids = sorted([(float(x.get("price", 0)), float(x.get("size", 0)))
                   for x in payload.get("bids", [])
                   if float(x.get("price", 0)) > 0 and float(x.get("size", 0)) > 0],
                  key=lambda x: x[0], reverse=True)
    asks = sorted([(float(x.get("price", 0)), float(x.get("size", 0)))
                   for x in payload.get("asks", [])
                   if float(x.get("price", 0)) > 0 and float(x.get("size", 0)) > 0],
                  key=lambda x: x[0])
    if not bids or not asks or asks[0][0] < bids[0][0]:
        return {"book_status": "UNAVAILABLE", "best_bid": None, "best_ask": None,
                "spread": None, "bid_depth_usd": 0.0, "ask_depth_usd": 0.0}
    return {"book_status": "LIVE", "best_bid": bids[0][0], "best_ask": asks[0][0],
            "spread": asks[0][0] - bids[0][0],
            "bid_depth_usd": round(sum(p * s for p, s in bids[:5]), 2),
            "ask_depth_usd": round(sum(p * s for p, s in asks[:5]), 2)}


def _polymarket(asset):
    url = "https://gamma-api.polymarket.com/markets?" + urllib.parse.urlencode({
        "active": "true", "closed": "false", "limit": "100",
        "order": "volume24hr", "ascending": "false",
    })
    payload = _get_json(url)
    rows = payload if isinstance(payload, list) else []
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        question = str(row.get("question") or row.get("title") or "")
        if not _mentions_asset(question, asset):
            continue
        try:
            prices = row.get("outcomePrices", [])
            if isinstance(prices, str):
                prices = json.loads(prices)
            tokens = row.get("clobTokenIds", [])
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            market = {
                "question": question[:240], "slug": row.get("slug"),
                "end_date": row.get("endDate"), "outcomes": row.get("outcomes"),
                "outcome_prices": prices if isinstance(prices, list) else [],
                "token_ids": tokens if isinstance(tokens, list) else [],
                "volume_24h": row.get("volume24hr"), "liquidity": row.get("liquidity"),
                "active": bool(row.get("active", True)), "closed": bool(row.get("closed", False)),
                "source": "POLYMARKET_GAMMA", "quote_is_executable": False,
            }
            books = []
            for token in (tokens if isinstance(tokens, list) else [])[:4]:
                try:
                    books.append({"token_id": str(token), **_clob_book(str(token))})
                except Exception as exc:
                    books.append({"token_id": str(token), "book_status": "UNAVAILABLE",
                                  "error": type(exc).__name__})
            market["order_books"] = books
            market["quote_is_executable"] = any(x.get("book_status") == "LIVE" for x in books)
            matches.append(market)
        except (TypeError, ValueError):
            continue
    matches.sort(key=lambda x: float(x.get("volume_24h") or 0), reverse=True)
    return {"status": "LIVE" if matches else "NO_MATCH",
            "markets": matches[:12], "market_count": len(matches),
            "note": "Discovery metadata only; confirm live CLOB bid/ask and depth before paper entry."}


def _kalshi(asset):
    url = "https://api.elections.kalshi.com/trade-api/v2/markets?" + urllib.parse.urlencode({
        "status": "open", "limit": "1000",
    })
    payload = _get_json(url)
    rows = payload.get("markets", []) if isinstance(payload, dict) else []
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or row.get("subtitle") or row.get("ticker") or "")
        ticker = str(row.get("ticker") or "")
        haystack = title + " " + ticker
        if not _mentions_asset(haystack, asset):
            continue
        market = {
            "ticker": ticker, "title": title[:240],
            "event_ticker": row.get("event_ticker"), "close_time": row.get("close_time"),
            "expiration_time": row.get("expiration_time"),
            "yes_bid": row.get("yes_bid"), "yes_ask": row.get("yes_ask"),
            "no_bid": row.get("no_bid"), "no_ask": row.get("no_ask"),
            "volume": row.get("volume"), "open_interest": row.get("open_interest"),
            "status": row.get("status"), "source": "KALSHI",
        }
        try:
            book_url = "https://api.elections.kalshi.com/trade-api/v2/markets/" + urllib.parse.quote(ticker, safe="") + "/orderbook"
            book = _get_json(book_url)
            orderbook = book.get("orderbook") if isinstance(book, dict) else {}
            market["orderbook"] = orderbook if isinstance(orderbook, dict) else {}
            market["orderbook_status"] = "LIVE"
        except Exception as exc:
            market["orderbook"] = {}
            market["orderbook_status"] = "UNAVAILABLE"
            market["orderbook_error"] = type(exc).__name__
        matches.append(market)
    matches.sort(key=lambda x: int(x.get("volume") or 0), reverse=True)
    return {"status": "LIVE" if matches else "NO_MATCH",
            "markets": matches[:12], "market_count": len(matches),
            "note": "Public market discovery/quotes; fetch the market order book before comparing executable prices."}


def _coinglass(asset):
    global _COINGLASS_AUTH_PROBE
    if not _COINGLASS_KEY:
        return {"status": "NOT_CONFIGURED", "available": False,
                "note": "COINGLASS_API_KEY is not configured; no fabricated derivatives data."}
    symbol = str(asset).upper()
    now = time.time()
    with _COINGLASS_CACHE_LOCK:
        cached = _COINGLASS_CACHE.get(symbol)
        if cached and now - cached[0] <= _COINGLASS_TTL:
            return {**cached[1], "cached": True,
                    "age_seconds": round(now - cached[0], 2)}
        rejected_probe = dict(_COINGLASS_AUTH_PROBE) if _COINGLASS_AUTH_PROBE else None
    # A single provider auth/plan rejection disables this optional feed for the
    # process and is cached across assets. Do not hammer every asset with endpoints the account cannot use.
    # Coinbase, Kraken, OKX and Binance remain independent live market sources.
    if rejected_probe and rejected_probe.get("status") == "AUTH_REJECTED":
        result = {
            "status": "UNAVAILABLE", "available": False, "symbol": symbol,
            "auth_probe": rejected_probe, "valid_endpoints": [],
            "errors": ["CoinGlass plan or key is not authorized; using independent exchange feeds"],
            "note": "Optional derivatives source unavailable; exchange market data remains active.",
        }
        with _COINGLASS_CACHE_LOCK:
            _COINGLASS_CACHE[symbol] = (now, result)
        return {**result, "cached": False, "age_seconds": 0.0}
    headers = {"CG-API-KEY": _COINGLASS_KEY}
    base = "https://open-api-v4.coinglass.com/api"
    result = {"status": "UNAVAILABLE", "available": False, "symbol": symbol}
    errors = []
    valid = []
    # Endpoint query contracts differ: funding exchange-list takes no params,
    # open interest requires symbol, and liquidation requires a range.
    endpoints = {
        "funding": ("/futures/funding-rate/exchange-list", {}),
        "open_interest": ("/futures/open-interest/exchange-list", {"symbol": symbol}),
        "liquidation": ("/futures/liquidation/exchange-list", {"symbol": symbol, "range": "1h"}),
    }
    for key, (path, params) in endpoints.items():
        try:
            query = urllib.parse.urlencode(params)
            url = base + path + (("?" + query) if query else "")
            payload = _get_json(url, headers)
            # CoinGlass can return HTTP 200 for authentication, permission and
            # quota failures. Only business code 0 is a successful response.
            if not isinstance(payload, dict) or str(payload.get("code")) != "0":
                code = str(payload.get("code", "UNKNOWN")) if isinstance(payload, dict) else "INVALID_RESPONSE"
                # Preserve CoinGlass's own diagnostic text (never the secret key).
                # A 401 may mean endpoint/plan permission, not necessarily a bad key.
                message = str(payload.get("msg") or "")[:160] if isinstance(payload, dict) else ""
                details = str(payload.get("details") or "")[:160] if isinstance(payload, dict) else ""
                diagnostic = " ".join(x for x in (message, details) if x)
                errors.append(key + ":CG_CODE_" + code + (":" + diagnostic if diagnostic else ""))
                continue
            data = payload.get("data")
            # Funding exchange-list returns multiple assets; isolate the requested
            # symbol so one asset's derivatives context cannot leak into another.
            if isinstance(data, list):
                matching = [row for row in data if isinstance(row, dict)
                            and str(row.get("symbol") or "").upper() == symbol]
                if matching:
                    data = matching
                elif any(isinstance(row, dict) and row.get("symbol") for row in data):
                    data = []
            result[key] = data
            valid.append(key)
        except Exception as exc:
            errors.append(key + ":" + type(exc).__name__)
    # If every market endpoint rejects the request, make one cached probe
    # against CoinGlass' all-plans Supported Coins endpoint. This distinguishes
    # a missing/invalid key from a market-endpoint permission issue without
    # ever logging or returning the secret.
    if not valid and any("CG_CODE_401" in item for item in errors):
        with _COINGLASS_AUTH_PROBE_LOCK:
            if _COINGLASS_AUTH_PROBE is None:
                try:
                    probe = _get_json(base + "/futures/supported-coins", headers)
                    probe_code = str(probe.get("code", "UNKNOWN")) if isinstance(probe, dict) else "INVALID_RESPONSE"
                    probe_msg = str(probe.get("msg") or "")[:160] if isinstance(probe, dict) else ""
                    _COINGLASS_AUTH_PROBE = {
                        "status": "KEY_ACCEPTED" if probe_code == "0" else "AUTH_REJECTED",
                        "code": probe_code, "message": probe_msg or "No provider message",
                    }
                except Exception as exc:
                    _COINGLASS_AUTH_PROBE = {
                        "status": "PROBE_FAILED", "code": type(exc).__name__,
                        "message": "Could not reach the public authentication test endpoint",
                    }
        result["auth_probe"] = dict(_COINGLASS_AUTH_PROBE)

    result.update({
        "available": bool(valid),
        "status": "LIVE" if len(valid) == len(endpoints) else ("PARTIAL" if valid else "UNAVAILABLE"),
        "valid_endpoints": valid,
        "errors": errors,
        "note": "Derivatives context only; not a prediction-contract price.",
    })
    with _COINGLASS_CACHE_LOCK:
        _COINGLASS_CACHE[symbol] = (now, result)
    probe_status = (result.get("auth_probe") or {}).get("status", "NOT_NEEDED")
    print("COINGLASS_FEED_STATUS asset={} status={} endpoints={} auth_probe={} errors={}".format(
        symbol, result["status"], ",".join(valid) or "none", probe_status,
        ",".join(errors) or "none"
    ), flush=True)
    return {**result, "cached": False, "age_seconds": 0.0}


def cross_market_snapshot(asset):
    """Return cached venue discovery with explicit availability and freshness."""
    asset = str(asset).upper().strip()
    if asset not in ASSETS:
        return {"asset": asset, "available": False, "status": "UNSUPPORTED"}
    now = time.time()
    with _LOCK:
        cached = _CACHE.get(asset)
        if cached and now - cached[0] <= _TTL:
            return {**cached[1], "cached": True,
                    "age_seconds": round(now - cached[0], 2)}
    loaders = {"polymarket": lambda: _polymarket(asset),
               "kalshi": lambda: _kalshi(asset),
               "coinglass": lambda: _coinglass(asset)}
    providers = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="jarvis-venue") as pool:
        futures = {pool.submit(loader): name for name, loader in loaders.items()}
        for future in as_completed(futures):
            name = futures[future]
            try:
                providers[name] = future.result()
            except Exception as exc:
                providers[name] = {"status": "UNAVAILABLE", "available": False,
                                   "error": type(exc).__name__}
    live = sum(1 for row in providers.values() if row.get("status") == "LIVE")
    payload = {
        "type": "cross_market_intelligence",
        "asset": asset,
        "providers": providers,
        "available": live > 0,
        "status": "LIVE" if live else "PARTIAL_OR_UNAVAILABLE",
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "robinhood": {
            "status": "EXCLUDED_UNLESS_SIDE_BY_SIDE",
            "eligible": False,
            "reason": "No verified matching event-contract feed in this runtime. Only include if outcome, expiry, settlement rules and live prices are demonstrably comparable to Polymarket.",
        },
        "comparison_policy": {
            "require_same_outcome": True,
            "require_matching_expiry": True,
            "require_matching_resolution_rules": True,
            "require_fresh_bid_ask_and_depth": True,
            "discovery_metadata_is_not_executable_quote": True,
        },
        "paper_only": True,
    }
    with _LOCK:
        _CACHE[asset] = (now, payload)
    return {**payload, "cached": False, "age_seconds": 0.0}


def clear_cache():
    with _LOCK:
        _CACHE.clear()
