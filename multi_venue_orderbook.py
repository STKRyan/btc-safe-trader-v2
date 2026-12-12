"""Five-exchange public Level-2 order-book consensus for Jarvis (read-only)."""
from __future__ import annotations
import json, statistics, threading, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
_PAIRS={
"BTC":{"BINANCE":"BTCUSDT","COINBASE":"BTC-USD","KRAKEN":"XBTUSD","OKX":"BTC-USDT","BYBIT":"BTCUSDT"},
"ETH":{"BINANCE":"ETHUSDT","COINBASE":"ETH-USD","KRAKEN":"ETHUSD","OKX":"ETH-USDT","BYBIT":"ETHUSDT"},
"SOL":{"BINANCE":"SOLUSDT","COINBASE":"SOL-USD","KRAKEN":"SOLUSD","OKX":"SOL-USDT","BYBIT":"SOLUSDT"},
"XRP":{"BINANCE":"XRPUSDT","COINBASE":"XRP-USD","KRAKEN":"XRPUSD","OKX":"XRP-USDT","BYBIT":"XRPUSDT"},
"DOGE":{"BINANCE":"DOGEUSDT","COINBASE":"DOGE-USD","KRAKEN":"XDGUSD","OKX":"DOGE-USDT","BYBIT":"DOGEUSDT"},
"BNB":{"BINANCE":"BNBUSDT","COINBASE":"BNB-USD","KRAKEN":"BNBUSD","OKX":"BNB-USDT","BYBIT":"BNBUSDT"},
"HYPE":{"BINANCE":"HYPEUSDT","COINBASE":"HYPE-USD","KRAKEN":"HYPEUSD","OKX":"HYPE-USDT","BYBIT":"HYPEUSDT"}}
_CACHE={}; _LOCK=threading.Lock(); _TTL=4.0
def _get(url):
 req=urllib.request.Request(url,headers={"User-Agent":"Jarvis-Orderbook-Brain/1.0","Accept":"application/json"})
 with urllib.request.urlopen(req,timeout=5) as r:return json.loads(r.read().decode("utf-8"))
def _levels(rows,reverse):
 out=[]
 for row in rows or []:
  try:
   p,q=float(row[0]),float(row[1])
   if p>0 and q>0:out.append([p,q])
  except (TypeError,ValueError,IndexError):pass
 return sorted(out,key=lambda z:z[0],reverse=reverse)[:10]
def _fetch(venue,pair):
 if venue=="BINANCE":
  d=_get("https://data-api.binance.vision/api/v3/depth?"+urllib.parse.urlencode({"symbol":pair,"limit":20})); raw=d
  bids=_levels(raw.get("bids"),True);asks=_levels(raw.get("asks"),False)
 elif venue=="COINBASE":
  raw=_get("https://api.exchange.coinbase.com/products/"+pair+"/book?level=2")
  bids=_levels(raw.get("bids"),True);asks=_levels(raw.get("asks"),False)
 elif venue=="KRAKEN":
  raw=_get("https://api.kraken.com/0/public/Depth?"+urllib.parse.urlencode({"pair":pair,"count":20}))
  if raw.get("error") or not raw.get("result"):raise ValueError("Kraken book unavailable")
  raw=next(iter(raw["result"].values()));bids=_levels(raw.get("bids"),True);asks=_levels(raw.get("asks"),False)
 elif venue=="OKX":
  raw=_get("https://www.okx.com/api/v5/market/books?"+urllib.parse.urlencode({"instId":pair,"sz":20}))
  if raw.get("code")!="0" or not raw.get("data"):raise ValueError("OKX book unavailable")
  raw=raw["data"][0];bids=_levels(raw.get("bids"),True);asks=_levels(raw.get("asks"),False)
 else:
  raw=_get("https://api.bybit.com/v5/market/orderbook?"+urllib.parse.urlencode({"category":"spot","symbol":pair,"limit":50}))
  if str(raw.get("retCode"))!="0" or not raw.get("result"):raise ValueError("Bybit book unavailable")
  raw=raw["result"];bids=_levels(raw.get("b"),True);asks=_levels(raw.get("a"),False)
 if not bids or not asks or bids[0][0]>=asks[0][0]:raise ValueError("empty or crossed book")
 bd=sum(p*q for p,q in bids);ad=sum(p*q for p,q in asks);total=bd+ad
 return {"venue":venue,"available":True,"best_bid":bids[0][0],"best_ask":asks[0][0],
 "spread_pct":(asks[0][0]-bids[0][0])/((asks[0][0]+bids[0][0])/2)*100,
 "bid_depth_usd":round(bd,2),"ask_depth_usd":round(ad,2),
 "imbalance":(bd-ad)/total if total else 0.0,"observed_at":time.time()}
def multi_venue_orderbook_snapshot(asset):
 asset=str(asset or "").upper()
 if asset not in _PAIRS:return {"live_count":0,"venues":[],"consensus":{"median_imbalance":None}}
 now=time.monotonic()
 with _LOCK:
  old=_CACHE.get(asset)
  if old and now-old[0]<_TTL:return old[1]
 venues=[]
 with ThreadPoolExecutor(max_workers=5) as pool:
  futures={pool.submit(_fetch,v,p):v for v,p in _PAIRS[asset].items()}
  for future in as_completed(futures):
   v=futures[future]
   try:venues.append(future.result())
   except Exception as exc:venues.append({"venue":v,"available":False,"reason":type(exc).__name__})
 venues.sort(key=lambda x:list(_PAIRS[asset]).index(x["venue"]))
 live=[v for v in venues if v.get("available")]
 imbalances=[v["imbalance"] for v in live]
 spreads=[v["spread_pct"] for v in live]
 result={"asset":asset,"venues":venues,"live_count":len(live),"venue_count":5,
 "consensus":{"median_imbalance":round(statistics.median(imbalances),4) if imbalances else None,
 "median_spread_pct":round(statistics.median(spreads),5) if spreads else None,
 "direction":"UP" if len(imbalances)>=2 and statistics.median(imbalances)>=.08 else "DOWN" if len(imbalances)>=2 and statistics.median(imbalances)<=-.08 else None,
 "method":"median of fresh independent venue books; no cross-venue depth summing"}}
 with _LOCK:_CACHE[asset]=(time.monotonic(),result)
 return result
