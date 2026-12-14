"""Read-only Coinbase Exchange market-data brain for SignalForge.

Uses public product book/trade endpoints only. No account endpoints, API keys,
orders, or trading permissions are used. Missing/stale data abstains.
"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime

_BASE = "https://api.exchange.coinbase.com"
_PRODUCTS = {
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "SOL": "SOL-USD",
    "XRP": "XRP-USD",
    "DOGE": "DOGE-USD",
    "BNB": "BNB-USD",
}
_LOCK = threading.RLock()
_STATE = {}
_ASSETS = set()
_STARTED = False
_CONNECTED = False
_POLL_SECONDS = 2.0
_MAX_AGE = 9.0


def _state(product):
    return _STATE.setdefault(product, {
        "trades": deque(maxlen=500),
        "bids": [],
        "asks": [],
        "book_ts": 0.0,
        "book_history": deque(maxlen=120),
        "trade_ts": 0.0,
        "last_price": None,
        "last_error": None,
    })


def _request_json(path, params=None, timeout=7):
    query = urllib.parse.urlencode(params or {})
    url = _BASE + path + (("?" + query) if query else "")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "SignalForge-Public-Market-Data/1.0",
                 "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _parse_time(value, fallback):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, OverflowError):
        return fallback


def _poll_product(asset, product, fetch_json=None):
    fetch = fetch_json or _request_json
    # Coinbase Exchange public endpoints; level 2 is a full book snapshot.
    book = fetch(f"/products/{product}/book", {"level": 2})
    trades = fetch(f"/products/{product}/trades", {"limit": 100})
    received = time.time()
    bids = sorted(
        [(float(row[0]), float(row[1])) for row in book.get("bids", [])
         if float(row[0]) > 0 and float(row[1]) > 0],
        key=lambda row: row[0], reverse=True,
    )
    asks = sorted(
        [(float(row[0]), float(row[1])) for row in book.get("asks", [])
         if float(row[0]) > 0 and float(row[1]) > 0],
        key=lambda row: row[0],
    )
    if not bids or not asks or bids[0][0] > asks[0][0]:
        raise ValueError("Coinbase returned an empty or crossed order book")
    parsed_trades = []
    for row in trades if isinstance(trades, list) else []:
        try:
            side = str(row.get("side", "")).upper()
            price, size = float(row["price"]), float(row["size"])
            if side not in ("BUY", "SELL") or price <= 0 or size <= 0:
                continue
            stamp = _parse_time(row.get("time"), received)
            parsed_trades.append((stamp, side, price, size))
        except (TypeError, ValueError, KeyError):
            continue
    top3_bid = sum(price * size for price, size in bids[:3])
    top3_ask = sum(price * size for price, size in asks[:3])
    top3_imbalance = (top3_bid - top3_ask) / max(1.0, top3_bid + top3_ask)
    with _LOCK:
        st = _state(product)
        # Deduplicate the descending recent-trades response by timestamp/price/size/side.
        existing = set(st["trades"])
        for trade in parsed_trades:
            if trade not in existing:
                st["trades"].append(trade)
                existing.add(trade)
        st.update({
            "bids": bids[:20],
            "asks": asks[:20],
            "book_ts": received,
            "trade_ts": received if parsed_trades else st["trade_ts"],
            "last_price": parsed_trades[0][2] if parsed_trades else st["last_price"],
            "last_error": None,
        })
        st["book_history"].append((received, top3_imbalance))
    return True


def register_coinbase_assets(assets):
    """Start one daemon poller for supported assets; safe to call each scan cycle."""
    global _STARTED
    with _LOCK:
        _ASSETS.update(str(asset).upper() for asset in assets if str(asset).upper() in _PRODUCTS)
        for asset in _ASSETS:
            _state(_PRODUCTS[asset])
        if not _STARTED and _ASSETS:
            _STARTED = True
            threading.Thread(target=_poll_loop, daemon=True,
                             name="coinbase-public-market-data").start()


def _poll_loop():
    """Refresh Coinbase assets concurrently so one slow product cannot delay the rest."""
    global _CONNECTED
    with ThreadPoolExecutor(max_workers=7, thread_name_prefix="coinbase-book") as pool:
        while True:
            with _LOCK:
                assets = sorted(_ASSETS)
            futures = {pool.submit(_poll_product, asset, _PRODUCTS[asset]): _PRODUCTS[asset]
                       for asset in assets}
            successes = 0
            for future in as_completed(futures):
                product = futures[future]
                try:
                    future.result()
                    successes += 1
                except Exception as exc:
                    with _LOCK:
                        _state(product)["last_error"] = type(exc).__name__
            _CONNECTED = successes > 0
            time.sleep(_POLL_SECONDS)


def coinbase_snapshot(asset, seconds=10):
    """Return fresh public Coinbase order-flow/book evidence or an abstention."""
    asset = str(asset).upper()
    product = _PRODUCTS.get(asset)
    empty = {
        "source": "COINBASE", "asset": asset, "product": product,
        "available": False, "fresh": False, "trade_count": 0,
        "buy_notional": 0.0, "sell_notional": 0.0, "net_flow_pct": None,
        "bid": None, "ask": None, "spread_pct": None,
        "imbalance": None, "depth_usd": None, "book_age": None,
        "trade_age": None, "last_price": None,
        "book_persistence_pct": 0.0, "persistent_book_side": None, "trade_move_pct": None,
        "reason": "feed not registered",
    }
    if not product:
        empty["reason"] = "Coinbase USD market unavailable for this asset"
        return empty
    now = time.time()
    with _LOCK:
        st = _STATE.get(product)
        if not st:
            return empty
        bids, asks = list(st["bids"]), list(st["asks"])
        trades_all = list(st["trades"])
        book_ts, trade_ts = st["book_ts"], st["trade_ts"]
        book_history = [x for x in st.get("book_history", []) if now - x[0] <= 8]
        last_price, error = st["last_price"], st["last_error"]
    book_age = now - book_ts if book_ts else None
    trade_age = now - trade_ts if trade_ts else None
    fresh = (book_age is not None and book_age <= min(_MAX_AGE, seconds)
             and trade_age is not None and trade_age <= min(_MAX_AGE, seconds))
    recent = [row for row in trades_all if now - row[0] <= seconds]
    buy = sum(price * size for _, side, price, size in recent if side == "BUY")
    sell = sum(price * size for _, side, price, size in recent if side == "SELL")
    total = buy + sell
    bid = bids[0][0] if bids else None
    ask = asks[0][0] if asks else None
    bid_depth = sum(price * size for price, size in bids[:10])
    ask_depth = sum(price * size for price, size in asks[:10])
    top3_bid_depth = sum(price * size for price, size in bids[:3])
    top3_ask_depth = sum(price * size for price, size in asks[:3])
    top3_depth = min(top3_bid_depth, top3_ask_depth) if bids and asks else None
    top3_imbalance = ((top3_bid_depth - top3_ask_depth) / max(1.0, top3_bid_depth + top3_ask_depth)
                      if bids and asks else None)
    top3_side = ("UP" if top3_imbalance is not None and top3_imbalance >= 0.04 else
                 "DOWN" if top3_imbalance is not None and top3_imbalance <= -0.04 else None)
    persistent_samples = sum(1 for _, value in book_history
                             if (top3_side == "UP" and value >= 0.04) or
                                (top3_side == "DOWN" and value <= -0.04))
    book_persistence = 100.0 * persistent_samples / max(1, len(book_history))
    persistent_book_side = top3_side if len(book_history) >= 3 and book_persistence >= 60 else None
    ordered_recent = sorted(recent, key=lambda row: row[0])
    trade_move = ((ordered_recent[-1][2] / ordered_recent[0][2] - 1.0) * 100.0
                  if len(ordered_recent) >= 2 and ordered_recent[0][2] > 0 else None)
    depth = min(bid_depth, ask_depth) if bids and asks else None
    imbalance = ((bid_depth - ask_depth) / max(1.0, bid_depth + ask_depth)
                 if bids and asks else None)
    spread = ((ask - bid) / ((ask + bid) / 2) * 100
              if bid is not None and ask is not None and ask >= bid else None)
    result = {
        **empty,
        "available": bool(fresh and recent and depth is not None),
        "fresh": bool(fresh),
        "trade_count": len(recent),
        "taker_buy_count": sum(1 for _, side, _, _ in recent if side == "BUY"),
        "taker_sell_count": sum(1 for _, side, _, _ in recent if side == "SELL"),
        "buy_notional": buy,
        "sell_notional": sell,
        "net_flow_pct": 100.0 * (buy - sell) / total if total else None,
        "bid": bid, "ask": ask, "spread_pct": spread,
        "imbalance": imbalance, "depth_usd": depth,
        "top3_imbalance": top3_imbalance, "top3_depth_usd": top3_depth,
        "top3_bid_usd": top3_bid_depth, "top3_ask_usd": top3_ask_depth,
        "book_persistence_pct": book_persistence, "persistent_book_side": persistent_book_side,
        "trade_move_pct": trade_move,
        "book_age": book_age, "trade_age": trade_age,
        "last_price": last_price,
        "reason": ("fresh Coinbase book and trades" if fresh and recent
                   else error or "Coinbase book/trade data stale or insufficient"),
    }
    return result
