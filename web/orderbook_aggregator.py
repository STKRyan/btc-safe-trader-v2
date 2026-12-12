"""Read-only five-venue Level-2 order-book comparison for Jarvis.

Every venue remains separate; cross-venue depth is not summed because that
would double-count liquidity. Consensus uses the median venue imbalance.
"""
from __future__ import annotations
import json
import statistics
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

_ASSETS = {
    "BTC": {"binance":"BTCUSDT","coinbase":"BTC-USD","kraken":"XBTUSD","okx":"BTC-USDT","bybit":"BTCUSDT"},
    "ETH": {"binance":"ETHUSDT","coinbase":"ETH-USD","kraken":"ETHUSD","okx":"ETH-USDT","bybit":"ETHUSDT"},
    "SOL": {"binance":"SOLUSDT","coinbase":"SOL-USD","kraken":"SOLUSD","okx":"SOL-USDT","bybit":"SOLUSDT"},
    "XRP": {"binance":"XRPUSDT","coinbase":"XRP-USD","kraken":"XRPUSD","okx":"XRP-USDT","bybit":"XRPUSDT"},
    "DOGE":{"binance":"DOGEUSDT","coinbase":"DOGE-USD","kraken":"XDGUSD","okx":"DOGE-USDT","bybit":"DOGEUSDT"},
    "BNB": {"binance":"BNBUSDT","coinbase":"BNB-USD","kraken":"BNBUSD","okx":"BNB-USDT","bybit":"BNBUSDT"},
    "HYPE":{"binance":"HYPEUSDT","coinbase":"HYPE-USD","kraken":"HYPEUSD","okx":"HYPE-USDT","bybit":"HYPEUSDT"},
}
_CACHE = {}
_LOCK = threading.Lock()
_TTL = 2.0
_MAX_AGE = 8.0

def _get(url, headers=None):
    req = urllib.request.Request(url, headers={"User-Agent":"Jarvis-Market-Data/1.0","Accept":"application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))

def _levels(rows, reverse):
    out=[]
    for row in rows or []:
        try:
            p,q=float(row[0]),float(row[1])
            if p>0 and q>0: out.append([p,q])
        except (TypeError,ValueError,IndexError):
            continue
    return sorted(out,key=lambda x:x[0],reverse=reverse)[:10]

def _venue(name, asset, pair):
    if name=="binance":
        payload=_get("https://data-api.binance.vision/api/v3/depth?"+urllib.parse.urlencode({"symbol":pair,"limit":20}))
        bids=_levels(payload.get("bids"),True); asks=_levels(payload.get("asks"),False)
    elif name=="coinbase":
        payload=_get("https://api.exchange.coinbase.com/products/"+pair+"/book?level=2")
        bids=_levels(payload.get("bids"),True); asks=_levels(payload.get("asks"),False)
    elif name=="kraken":
        payload=_get("https://api.kraken.com/0/public/Depth?"+urllib.parse.urlencode({"pair":pair,"count":20}))
        if payload.get("error"): raise ValueError("Kraken returned an error")
        result=payload.get("result") or {}
        if not result: raise ValueError("Kraken returned no book")
        raw=next(iter(result.values()))
        bids=_levels(raw.get("bids"),True); asks=_levels(raw.get("asks"),False)
    elif name=="okx":
        payload=_get("https://www.okx.com/api/v5/market/books?"+urllib.parse.urlencode({"instId":pair,"sz":20}))
        if payload.get("code")!="0" or not payload.get("data"): raise ValueError("OKX returned no book")
        raw=payload["data"][0]
        bids=_levels(raw.get("bids"),True); asks=_levels(raw.get("asks"),False)
    else:
        payload=_get("https://api.bybit.com/v5/market/orderbook?"+urllib.parse.urlencode({"category":"spot","symbol":pair,"limit":50}))
        if str((payload.get("retCode")))!="0" or not payload.get("result"): raise ValueError("Bybit returned no book")
        raw=payload["result"]
        bids=_levels(raw.get("b"),True); asks=_levels(raw.get("a"),False)
    if not bids or not asks or bids[0][0]>=asks[0][0]:
        raise ValueError("empty or crossed order book")
    bid_depth=sum(p*q for p,q in bids)
    ask_depth=sum(p*q for p,q in asks)
    total=bid_depth+ask_depth
    stamp=time.time()
    return {"venue":name.upper(),"status":"LIVE","available":True,"observed_at":stamp,
            "best_bid":bids[0][0],"best_ask":asks[0][0],
            "spread_pct":(asks[0][0]-bids[0][0])/((asks[0][0]+bids[0][0])/2)*100,
            "bid_depth_usd":round(bid_depth,2),"ask_depth_usd":round(ask_depth,2),
            "imbalance":(bid_depth-ask_depth)/total if total else 0.0,
            "bids":[{"price":p,"size":q,"notional":round(p*q,2)} for p,q in bids],
            "asks":[{"price":p,"size":q,"notional":round(p*q,2)} for p,q in asks]}

def orderbook_snapshot(asset):
    asset=str(asset or "BTC").upper().strip()
    if asset not in _ASSETS: return {"ok":False,"asset":asset,"venues":[],"error":"Unsupported market"}
    now=time.monotonic()
    with _LOCK:
        cached=_CACHE.get(asset)
        if cached and now-cached[0]<_TTL: return cached[1]
    specs=_ASSETS[asset]
    venues=[]
    with ThreadPoolExecutor(max_workers=5,thread_name_prefix="jarvis-book") as pool:
        futures={pool.submit(_venue,name,asset,pair):name for name,pair in specs.items()}
        for future in as_completed(futures):
            name=futures[future]
            try: venues.append(future.result())
            except Exception as exc:
                venues.append({"venue":name.upper(),"status":"UNAVAILABLE","available":False,
                               "reason":type(exc).__name__+": "+str(exc)[:120]})
    venues.sort(key=lambda x:["BINANCE","COINBASE","KRAKEN","OKX","BYBIT"].index(x["venue"]))
    live=[x for x in venues if x.get("available")]
    imbalances=[x["imbalance"] for x in live if x.get("imbalance") is not None]
    spreads=[x["spread_pct"] for x in live if x.get("spread_pct") is not None]
    result={"ok":bool(live),"asset":asset,"updated_at":time.time(),"venues":venues,
            "live_count":len(live),"venue_count":5,
            "consensus":{"median_imbalance":round(statistics.median(imbalances),4) if imbalances else None,
                         "median_spread_pct":round(statistics.median(spreads),5) if spreads else None,
                         "direction":"BUY_PRESSURE" if len(imbalances)>=2 and statistics.median(imbalances)>=0.08 else
                                     "SELL_PRESSURE" if len(imbalances)>=2 and statistics.median(imbalances)<=-0.08 else "BALANCED_OR_MIXED",
                         "method":"median of fresh independent venue snapshots; depth is never summed across exchanges"}}
    with _LOCK: _CACHE[asset]=(time.monotonic(),result)
    return result
