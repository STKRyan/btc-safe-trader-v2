"""Read-only OKX public market-data brain for SignalForge."""
from __future__ import annotations
import json, threading, time, urllib.parse, urllib.request
from collections import deque

_BASE="https://openapi.okx.com"
_SYMBOLS={"BTC":"BTC-USDT","ETH":"ETH-USDT","SOL":"SOL-USDT","XRP":"XRP-USDT","DOGE":"DOGE-USDT","BNB":"BNB-USDT","HYPE":"HYPE-USDT"}
_LOCK=threading.RLock()
_STATE={}
_ASSETS=set()
_STARTED=False
_POLL_SECONDS=4.0
_MAX_AGE=10.0

def _request_json(path,params=None,timeout=7):
    query=urllib.parse.urlencode(params or {})
    req=urllib.request.Request(_BASE+path+(("?"+query) if query else ""),headers={"User-Agent":"SignalForge-Public-Market-Data/1.0","Accept":"application/json"})
    with urllib.request.urlopen(req,timeout=timeout) as response: payload=json.loads(response.read().decode("utf-8"))
    if str(payload.get("code","0"))!="0": raise ValueError("OKX API error: "+str(payload.get("msg","unknown"))[:120])
    return payload.get("data",[])

def _state(symbol):
    return _STATE.setdefault(symbol,{"trades":deque(maxlen=600),"bids":[],"asks":[],"book_ts":0.0,"trade_ts":0.0,"candle_ts":0.0,"candles":[],"last_price":None,"last_error":None})

def _poll_symbol(asset,symbol,fetch_json=None):
    fetch=fetch_json or _request_json
    book_rows=fetch("/api/v5/market/books",{"instId":symbol,"sz":"20"})
    trade_rows=fetch("/api/v5/market/trades",{"instId":symbol,"limit":"100"})
    candle_rows=fetch("/api/v5/market/candles",{"instId":symbol,"bar":"1m","limit":"30"})
    received=time.time()
    if not book_rows: raise ValueError("OKX order book empty")
    book=book_rows[0]
    bids=sorted([(float(x[0]),float(x[1])) for x in book.get("bids",[]) if float(x[0])>0 and float(x[1])>0],key=lambda x:x[0],reverse=True)
    asks=sorted([(float(x[0]),float(x[1])) for x in book.get("asks",[]) if float(x[0])>0 and float(x[1])>0],key=lambda x:x[0])
    if not bids or not asks or bids[0][0]>asks[0][0]: raise ValueError("OKX returned empty or crossed book")
    parsed=[]
    for row in trade_rows or []:
        try:
            stamp=float(row["ts"])/1000.0; side=str(row["side"]).lower(); price=float(row["px"]); size=float(row["sz"])
            if side in ("buy","sell") and price>0 and size>0: parsed.append((stamp,side,price,size))
        except (KeyError,TypeError,ValueError): continue
    candles=[]
    for row in candle_rows or []:
        try: candles.append((float(row[0])/1000.0,float(row[1]),float(row[2]),float(row[3]),float(row[4]),float(row[5])))
        except (IndexError,TypeError,ValueError): continue
    with _LOCK:
        st=_state(symbol); existing=set(st["trades"])
        for trade in parsed:
            if trade not in existing: st["trades"].append(trade); existing.add(trade)
        st.update({"bids":bids[:20],"asks":asks[:20],"book_ts":received,"trade_ts":received if parsed else st["trade_ts"],"candle_ts":received if candles else st["candle_ts"],"candles":candles,"last_price":parsed[0][2] if parsed else st["last_price"],"last_error":None})
    return True

def register_okx_assets(assets):
    global _STARTED
    with _LOCK:
        _ASSETS.update(str(a).upper() for a in assets if str(a).upper() in _SYMBOLS)
        for asset in _ASSETS: _state(_SYMBOLS[asset])
        if not _STARTED and _ASSETS:
            _STARTED=True
            threading.Thread(target=_poll_loop,daemon=True,name="okx-public-market-data").start()

def _poll_loop():
    while True:
        with _LOCK: assets=sorted(_ASSETS)
        for asset in assets:
            symbol=_SYMBOLS[asset]
            try: _poll_symbol(asset,symbol)
            except Exception as exc:
                with _LOCK: _state(symbol)["last_error"]=type(exc).__name__
        time.sleep(_POLL_SECONDS)

def okx_snapshot(asset,seconds=10):
    asset=str(asset).upper(); symbol=_SYMBOLS.get(asset)
    empty={"source":"OKX","asset":asset,"symbol":symbol,"available":False,"fresh":False,"trade_count":0,"buy_notional":0.0,"sell_notional":0.0,"net_flow_pct":None,"bid":None,"ask":None,"spread_pct":None,"imbalance":None,"depth_usd":None,"book_age":None,"trade_age":None,"candle_age":None,"candle_move_pct":None,"volume_ratio":None,"last_price":None,"reason":"feed not registered"}
    if not symbol: empty["reason"]="OKX symbol unavailable"; return empty
    now=time.time()
    with _LOCK:
        st=_STATE.get(symbol)
        if not st: return empty
        bids,asks,trades=list(st["bids"]),list(st["asks"]),list(st["trades"])
        book_ts,trade_ts,candle_ts=st["book_ts"],st["trade_ts"],st["candle_ts"]
        candles,last_price,error=list(st["candles"]),st["last_price"],st["last_error"]
    book_age=now-book_ts if book_ts else None
    trade_age=now-trade_ts if trade_ts else None
    candle_age=now-candle_ts if candle_ts else None
    fresh=all(x is not None and x<=min(_MAX_AGE,seconds) for x in (book_age,trade_age,candle_age))
    recent=[t for t in trades if now-t[0]<=seconds]
    buy=sum(px*sz for _,side,px,sz in recent if side=="buy")
    sell=sum(px*sz for _,side,px,sz in recent if side=="sell")
    total=buy+sell; bid=bids[0][0] if bids else None; ask=asks[0][0] if asks else None
    bd=sum(px*sz for px,sz in bids[:10]); ad=sum(px*sz for px,sz in asks[:10])
    depth=min(bd,ad) if bids and asks else None
    imbalance=(bd-ad)/max(1.0,bd+ad) if bids and asks else None
    spread=(ask-bid)/((ask+bid)/2)*100 if bid is not None and ask is not None and ask>=bid else None
    candle_move=None; volume_ratio=None
    if len(candles)>=3:
        newest,older=candles[0],candles[2]
        if older[4]>0: candle_move=(newest[4]/older[4]-1)*100
        vols=[x[5] for x in candles[1:21] if x[5]>=0]
        if vols:
            avg=sum(vols)/len(vols); volume_ratio=newest[5]/avg if avg>0 else None
    count=len(recent); available=bool(fresh and count>=3 and depth is not None and candle_move is not None)
    return {**empty,"available":available,"fresh":fresh,"trade_count":count,"buy_notional":buy,"sell_notional":sell,"net_flow_pct":100*(buy-sell)/total if total else None,"bid":bid,"ask":ask,"spread_pct":spread,"imbalance":imbalance,"depth_usd":depth,"book_age":book_age,"trade_age":trade_age,"candle_age":candle_age,"candle_move_pct":candle_move,"volume_ratio":volume_ratio,"last_price":last_price,"reason":"fresh OKX book, trade flow and candles" if available else error or "OKX feed stale or insufficient; brain abstains"}
