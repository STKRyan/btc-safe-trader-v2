"""Unauthenticated Kraken public Level-2 order-book snapshots for Jarvis.

This feed is corroborating market context only. It never places orders and
never supplies Polymarket contract fills. Stale, crossed, or malformed books
are marked unavailable rather than reused as live evidence.
"""
from __future__ import annotations

import threading
import time
import urllib.parse
import urllib.request
import json
from concurrent.futures import ThreadPoolExecutor, as_completed

_PAIRS = {
    "BTC": "XBTUSD", "ETH": "ETHUSD", "SOL": "SOLUSD",
    "XRP": "XRPUSD", "DOGE": "XDGUSD", "BNB": "BNBUSD",
    "HYPE": "HYPEUSD",
}
_LOCK = threading.RLock()
_ASSETS = set()
_BOOKS = {}
_STARTED = False
_POLL_SECONDS = 3.0
_MAX_AGE_SECONDS = 10.0


def _fetch_book(asset, pair):
    query = urllib.parse.urlencode({"pair": pair, "count": 20})
    request = urllib.request.Request(
        "https://api.kraken.com/0/public/Depth?" + query,
        headers={"User-Agent": "Jarvis-Obsidian-Public-Market-Data/1.0",
                 "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=7) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("error"):
        raise ValueError("Kraken public depth returned an error")
    result = payload.get("result") or {}
    if not result:
        raise ValueError("Kraken public depth was empty")
    raw = next(iter(result.values()))
    bids = sorted([(float(x[0]), float(x[1])) for x in raw.get("bids", [])
                   if float(x[0]) > 0 and float(x[1]) > 0],
                  key=lambda x: x[0], reverse=True)
    asks = sorted([(float(x[0]), float(x[1])) for x in raw.get("asks", [])
                   if float(x[0]) > 0 and float(x[1]) > 0],
                  key=lambda x: x[0])
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise ValueError("Kraken book is empty or crossed")
    observed = time.time()
    with _LOCK:
        _BOOKS[asset] = {
            "bids": bids[:20], "asks": asks[:20],
            "observed_at": observed, "error": None,
        }


def _poll_loop():
    with ThreadPoolExecutor(max_workers=7, thread_name_prefix="kraken-depth") as pool:
        while True:
            with _LOCK:
                assets = sorted(_ASSETS)
            futures = {pool.submit(_fetch_book, asset, _PAIRS[asset]): asset
                       for asset in assets}
            for future in as_completed(futures):
                asset = futures[future]
                try:
                    future.result()
                except Exception as exc:
                    with _LOCK:
                        previous = _BOOKS.get(asset, {})
                        previous["error"] = type(exc).__name__
                        _BOOKS[asset] = previous
            time.sleep(_POLL_SECONDS)


def register_kraken_assets(assets):
    global _STARTED
    with _LOCK:
        _ASSETS.update(str(asset).upper() for asset in assets
                       if str(asset).upper() in _PAIRS)
        if not _STARTED and _ASSETS:
            _STARTED = True
            threading.Thread(target=_poll_loop, daemon=True,
                             name="kraken-public-orderbook").start()


def kraken_snapshot(asset, max_age_seconds=_MAX_AGE_SECONDS):
    asset = str(asset).upper()
    now = time.time()
    with _LOCK:
        book = dict(_BOOKS.get(asset) or {})
    bids, asks = book.get("bids") or [], book.get("asks") or []
    stamp = book.get("observed_at")
    age = now - stamp if stamp else None
    fresh = bool(age is not None and age <= max_age_seconds and bids and asks)
    bid_depth = sum(price * size for price, size in bids[:10])
    ask_depth = sum(price * size for price, size in asks[:10])
    total = bid_depth + ask_depth
    return {
        "source": "KRAKEN", "asset": asset,
        "status": "LIVE" if fresh else "STALE_OR_UNAVAILABLE",
        "available": fresh, "fresh": fresh,
        "best_bid": bids[0][0] if bids else None,
        "best_ask": asks[0][0] if asks else None,
        "spread_pct": ((asks[0][0] - bids[0][0]) /
                       ((asks[0][0] + bids[0][0]) / 2) * 100)
                      if bids and asks else None,
        "bid_depth_usd_top10": round(bid_depth, 2),
        "ask_depth_usd_top10": round(ask_depth, 2),
        "imbalance_top10": ((bid_depth - ask_depth) / total) if total else None,
        "book_age_seconds": round(age, 2) if age is not None else None,
        "observed_at": stamp,
        "reason": ("fresh public Level-2 snapshot" if fresh else
                   book.get("error") or "Kraken book has not warmed or is stale"),
    }
