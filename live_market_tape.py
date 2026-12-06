"""Realtime public Polymarket contract tape plus Binance spot trade/book/candle feeds."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import urllib.request
import urllib.parse
from collections import deque

# Polymarket outcome-token stream
WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
_LOCK = threading.RLock()
_STATE = {}
_QUEUE = set()
_SUBSCRIBED = set()
_STARTED = False
_CONNECTED = False

# Binance public spot market stream; exchange data is reference evidence, not settlement.
_BX_LOCK = threading.RLock()
_BX_STATE = {}
_BX_SYMBOLS = set()
_BX_STARTED = False
_BX_CONNECTED = False
_BX_REST_MODE = False
# REST fallback is deliberately paced and backs off per symbol on provider errors.
_BX_REST_POLL_INTERVAL = 4.0
_BX_REST_NEXT_POLL = {}
_BX_REST_BACKOFF = {}
_BX_REST_LAST_SUCCESS = {}

# Optional non-blocking event tap used by the standalone live dashboard.
_EVENT_SINK = None
_EVENT_SINK_LOCK = threading.Lock()

def set_live_event_sink(callback):
    global _EVENT_SINK
    with _EVENT_SINK_LOCK:
        _EVENT_SINK = callback

def _emit_live_event(event):
    with _EVENT_SINK_LOCK:
        sink = _EVENT_SINK
    if sink:
        try: sink(event)
        except Exception: pass

_ASSET_SYMBOLS = {
    "BTC":"btcusdt", "ETH":"ethusdt", "SOL":"solusdt",
    "XRP":"xrpusdt", "DOGE":"dogeusdt", "BNB":"bnbusdt", "HYPE":"hypeusdt"
}


def _state(token):
    return _STATE.setdefault(str(token), {
        "trades": deque(maxlen=600), "bids": [], "asks": [],
        "bid": None, "ask": None, "imbalance": 0.0,
        "book_ts": 0.0, "quote_ts": 0.0, "book_history":deque(maxlen=1200)
    })


def register_live_tokens(token_ids):
    global _STARTED
    ids=[str(x) for x in token_ids if x]
    if not ids:
        return
    with _LOCK:
        for token in ids:
            _state(token)
            if token not in _SUBSCRIBED:
                _QUEUE.add(token)
        if not _STARTED:
            _STARTED=True
            threading.Thread(target=_loop,daemon=True,name="polymarket-live-tape").start()


def _handle(raw):
    try:
        payload=json.loads(raw)
    except Exception:
        return
    events=payload if isinstance(payload,list) else [payload]
    receipt=time.time()
    for event in events:
        if not isinstance(event,dict):
            continue
        kind=str(event.get("event_type","")).lower()
        if kind=="last_trade_price":
            token=str(event.get("asset_id",""))
            try:
                price=float(event.get("price",0)); size=float(event.get("size",0))
            except (TypeError,ValueError):
                continue
            side=str(event.get("side","")).upper()
            if token and price>0 and size>0 and side in ("BUY","SELL"):
                with _LOCK:
                    _state(token)["trades"].append((receipt,side,price,size))
                _emit_live_event({"type":"contract_trade","token_id":token,"side":side,"price":price,"size":size,"received_ts":receipt})
        elif kind=="book":
            token=str(event.get("asset_id",""))
            try:
                bids=sorted([(float(x["price"]),float(x["size"])) for x in (event.get("bids") or [])],key=lambda x:x[0],reverse=True)
                asks=sorted([(float(x["price"]),float(x["size"])) for x in (event.get("asks") or [])],key=lambda x:x[0])
                if not token or not bids or not asks: continue
                bd=sum(p*z for p,z in bids[:10]); ad=sum(p*z for p,z in asks[:10])
                with _LOCK:
                    st=_state(token)
                    st.update({"bids":bids,"asks":asks,"bid":bids[0][0],"ask":asks[0][0],
                               "imbalance":(bd-ad)/max(1.0,bd+ad),"book_ts":receipt,"quote_ts":receipt})
                _emit_live_event({"type":"contract_book","token_id":token,"bid":bids[0][0],"ask":asks[0][0],"bids":bids[:10],"asks":asks[:10],"imbalance":(bd-ad)/max(1.0,bd+ad),"received_ts":receipt})
            except (TypeError,ValueError,KeyError):
                continue
        elif kind in ("price_change","best_bid_ask"):
            changes=event.get("price_changes") or [event]
            with _LOCK:
                for change in changes:
                    token=str(change.get("asset_id",event.get("asset_id","")))
                    if not token: continue
                    st=_state(token)
                    try:
                        if change.get("best_bid") not in (None,""): st["bid"]=float(change["best_bid"])
                        if change.get("best_ask") not in (None,""): st["ask"]=float(change["best_ask"])
                        if st["bid"] is not None and st["ask"] is not None: st["quote_ts"]=receipt
                    except (TypeError,ValueError):
                        continue
                    _emit_live_event({"type":"contract_quote","token_id":token,"bid":st.get("bid"),"ask":st.get("ask"),"received_ts":receipt})


def large_print_summary(trades, seconds=10, minimum_notional=5000.0):
    """Flag unusually large executed aggressor prints against a 60-second median."""
    now=time.time()
    history=[x for x in trades if now-x[0]<=60]
    recent=[x for x in history if now-x[0]<=seconds]
    notionals=[float(x[2])*float(x[3]) for x in history if float(x[2])*float(x[3])>0]
    threshold=float(minimum_notional)
    if notionals:
        ordered=sorted(notionals); threshold=max(threshold,ordered[len(ordered)//2]*4.0)
    large=[x for x in recent if float(x[2])*float(x[3])>=threshold]
    buys=[x for x in large if x[1]=="BUY"]; sells=[x for x in large if x[1]=="SELL"]
    buy_value=sum(float(x[2])*float(x[3]) for x in buys)
    sell_value=sum(float(x[2])*float(x[3]) for x in sells)
    total=buy_value+sell_value
    return {"large_trade_threshold":threshold,"large_buy_count":len(buys),
            "large_sell_count":len(sells),"large_buy_notional":buy_value,
            "large_sell_notional":sell_value,
            "large_net_flow_pct":100*(buy_value-sell_value)/total if total else 0.0}



def adaptive_large_trade_threshold(trades, minimum_notional=5000.0, multiplier=4.0, now=None):
    """Market-relative threshold using the prior 60s median executed notional."""
    current = time.time() if now is None else float(now)
    history = [
        float(row[2]) * float(row[3])
        for row in trades
        if len(row) >= 4 and 0 <= current - float(row[0]) <= 60
        and float(row[2]) > 0 and float(row[3]) > 0
    ]
    history.sort()
    median = history[len(history) // 2] if history else 0.0
    return max(float(minimum_notional), median * float(multiplier))


def exchange_large_trade_threshold(asset, minimum_notional=5000.0, multiplier=4.0):
    """Threshold for the next print; exclude the newest print from its own baseline."""
    symbol = _ASSET_SYMBOLS.get(str(asset).upper())
    if not symbol:
        return float(minimum_notional)
    with _BX_LOCK:
        state = _BX_STATE.get(symbol)
        history = list(state["trades"])[:-1] if state else []
    return adaptive_large_trade_threshold(history, minimum_notional, multiplier)


def flow_snapshot(token, seconds=10):
    now=time.time()
    empty={"trade_count":0,"buy_trade_count":0,"sell_trade_count":0,"buy_notional":0.0,"sell_notional":0.0,"net_flow_pct":0.0,
           "trade_move_pct":None,"last_trade_price":None,"trade_age":None,"bid":None,
           "ask":None,"imbalance":0.0,"book_age":None,"quote_age":None,"stream_connected":_CONNECTED}
    if not token: return empty
    with _LOCK:
        st=_STATE.get(str(token))
        if not st: return empty
        all_trades=list(st["trades"])
        trades=[x for x in all_trades if now-x[0]<=seconds]
        bid=st["bid"]; ask=st["ask"]; imbalance=st["imbalance"]; book_ts=st["book_ts"]; quote_ts=st["quote_ts"]
        large=large_print_summary(all_trades,seconds,minimum_notional=100.0)
    buy=sum(p*z for _,side,p,z in trades if side=="BUY"); sell=sum(p*z for _,side,p,z in trades if side=="SELL")
    total=buy+sell; prices=[x[2] for x in trades]
    move=(prices[-1]/prices[0]-1)*100 if len(prices)>=2 and prices[0]>0 else None
    last=trades[-1][0] if trades else None
    return {"trade_count":len(trades),"buy_notional":buy,"sell_notional":sell,
            "net_flow_pct":100*(buy-sell)/total if total else 0.0,
            "trade_move_pct":move,"last_trade_price":prices[-1] if prices else None,
            "trade_age":now-last if last else None,"bid":bid,"ask":ask,"imbalance":imbalance,
            "book_age":now-book_ts if book_ts else None,"quote_age":now-quote_ts if quote_ts else None,
            **large,"stream_connected":_CONNECTED}


def streamed_book_stats(token):
    flow=flow_snapshot(token,seconds=0)
    if flow.get("book_age") is None or flow["book_age"]>30: return None
    if flow.get("quote_age") is None or flow["quote_age"]>5: return None
    with _LOCK:
        st=_STATE.get(str(token),{}); bids=list(st.get("bids",[])); asks=list(st.get("asks",[]))
    if not bids or not asks: return None
    bid=float(flow["bid"] if flow["bid"] is not None else bids[0][0])
    ask=float(flow["ask"] if flow["ask"] is not None else asks[0][0])
    bd=sum(p*z for p,z in bids[:10]); ad=sum(p*z for p,z in asks[:10])
    return {"bid":bid,"ask":ask,"spread":ask-bid,"depth":min(bd,ad),
            "imbalance":(bd-ad)/max(1.0,bd+ad),"source":"live websocket"}


def _loop():
    global _CONNECTED
    try: import websocket
    except Exception:
        print("Live Polymarket tape unavailable: websocket-client dependency missing",flush=True); return
    while True:
        ws=None
        try:
            ws=websocket.create_connection(WS_URL,timeout=5,enable_multithread=True); ws.settimeout(1)
            with _LOCK: initial=list(_QUEUE); _QUEUE.clear()
            if not initial:
                ws.close(); time.sleep(1); continue
            ws.send(json.dumps({"assets_ids":initial,"type":"market","custom_feature_enabled":True}))
            with _LOCK: _SUBSCRIBED.update(initial)
            _CONNECTED=True
            print("Polymarket live trade tape connected; outcome tokens subscribed",flush=True)
            last_ping=time.time()
            while True:
                with _LOCK: additions=list(_QUEUE); _QUEUE.clear()
                if additions:
                    ws.send(json.dumps({"assets_ids":additions,"operation":"subscribe"}))
                    with _LOCK: _SUBSCRIBED.update(additions)
                if time.time()-last_ping>=15: ws.ping(); last_ping=time.time()
                try: message=ws.recv()
                except websocket.WebSocketTimeoutException: continue
                if message: _handle(message)
        except Exception as exc:
            _CONNECTED=False
            print(f"Polymarket live tape reconnect: {type(exc).__name__}: {str(exc)[:140]}",flush=True)
            with _LOCK: _QUEUE.update(_SUBSCRIBED); _SUBSCRIBED.clear()
            time.sleep(2)
        finally:
            _CONNECTED=False
            try:
                if ws: ws.close()
            except Exception: pass


def live_flow_snapshot(token, seconds=10):
    return flow_snapshot(token,seconds)


# Binance spot exchange data: aggressor trades, top-10 depth and live 1m candles.
def _bx_state(symbol):
    return _BX_STATE.setdefault(symbol,{"trades":deque(maxlen=3000),"bids":[],"asks":[],
        "bid":None,"ask":None,"book_ts":0.0,"quote_ts":0.0,
        "candles":deque(maxlen=240),"book_history":deque(maxlen=1200),"last_price":None,"last_price_ts":0.0,"last_agg_id":None})


def register_exchange_assets(assets):
    global _BX_STARTED
    symbols={_ASSET_SYMBOLS[a] for a in assets if a in _ASSET_SYMBOLS}
    if not symbols: return
    with _BX_LOCK:
        _BX_SYMBOLS.update(symbols)
        for symbol in symbols: _bx_state(symbol)
        if not _BX_STARTED:
            _BX_STARTED=True
            threading.Thread(target=_bx_loop,daemon=True,name="binance-exchange-tape").start()


def _bx_handle(raw):
    try: envelope=json.loads(raw)
    except Exception: return
    data=envelope.get("data",envelope)
    stream=str(envelope.get("stream","")).lower()
    if not isinstance(data,dict): return
    event=str(data.get("e","")).lower()
    symbol=str(data.get("s","")).lower()
    if not symbol and stream: symbol=stream.split("@",1)[0]
    if not symbol: return
    receipt=time.time()
    with _BX_LOCK:
        st=_bx_state(symbol)
        if event in ("aggtrade","trade"):
            try:
                price=float(data.get("p",0)); qty=float(data.get("q",0))
                # Binance m=true means buyer was maker, hence seller was aggressor.
                side="SELL" if bool(data.get("m",False)) else "BUY"
                if price>0 and qty>0:
                    st["trades"].append((receipt,side,price,qty)); st["last_price"]=price; st["last_price_ts"]=receipt
                    _emit_live_event({"type":"spot_trade","symbol":symbol.upper(),"side":side,"price":price,"quantity":qty,"received_ts":receipt})
            except (TypeError,ValueError): pass
        elif event in ("depthupdate",""):
            bids=data.get("b") or data.get("bids") or []
            asks=data.get("a") or data.get("asks") or []
            try:
                parsed_b=sorted([(float(x[0]),float(x[1])) for x in bids if float(x[1])>0],key=lambda x:x[0],reverse=True)
                parsed_a=sorted([(float(x[0]),float(x[1])) for x in asks if float(x[1])>0],key=lambda x:x[0])
                if parsed_b and parsed_a:
                    bd=sum(p*q for p,q in parsed_b[:10]); ad=sum(p*q for p,q in parsed_a[:10])
                    imb=(bd-ad)/max(1.0,bd+ad); depth=min(bd,ad)
                    st.update({"bids":parsed_b[:10],"asks":parsed_a[:10],"bid":parsed_b[0][0],
                               "ask":parsed_a[0][0],"imbalance":imb,"book_ts":receipt,"quote_ts":receipt})
                    bid_wall=max(parsed_b[:5],key=lambda x:x[0]*x[1],default=(0.0,0.0))
                    ask_wall=max(parsed_a[:5],key=lambda x:x[0]*x[1],default=(0.0,0.0))
                    st["book_history"].append((receipt,imb,depth,bid_wall[0],bid_wall[0]*bid_wall[1],ask_wall[0],ask_wall[0]*ask_wall[1]))
                    _emit_live_event({"type":"spot_book","symbol":symbol.upper(),"bid":parsed_b[0][0],"ask":parsed_a[0][0],"bids":parsed_b[:10],"asks":parsed_a[:10],"imbalance":imb,"depth":depth,"received_ts":receipt})
            except (TypeError,ValueError,IndexError): pass
        elif event=="kline":
            k=data.get("k",{})
            try:
                candle={"open_time":int(k.get("t",0)),"open":float(k.get("o",0)),
                        "high":float(k.get("h",0)),"low":float(k.get("l",0)),
                        "close":float(k.get("c",0)),"volume":float(k.get("v",0)),
                        "closed":bool(k.get("x",False)),"received_at":receipt}
                if candle["open"]>0 and candle["close"]>0:
                    rows=st["candles"]
                    if rows and rows[-1]["open_time"]==candle["open_time"]: rows[-1]=candle
                    else: rows.append(candle)
                    _emit_live_event({"type":"spot_candle","symbol":symbol.upper(),"candle":candle,"received_ts":receipt})
            except (TypeError,ValueError): pass


def _bx_rest_poll_symbol(symbol):
    """Poll Binance's market-data-only REST API when the public WebSocket is region-blocked."""
    base="https://data-api.binance.vision/api/v3/"
    def fetch(path, params):
        query=urllib.parse.urlencode(params)
        req=urllib.request.Request(base+path+"?"+query,headers={"User-Agent":"SignalForge-Paper-Scanner/1.0"})
        with urllib.request.urlopen(req,timeout=7) as response:
            return json.loads(response.read().decode("utf-8"))
    with _BX_LOCK:
        st=_bx_state(symbol); last_id=st.get("last_agg_id")
    trade_params={"symbol":symbol.upper(),"limit":100}
    if last_id is not None: trade_params["fromId"]=int(last_id)+1
    trades=fetch("aggTrades",trade_params)
    depth=fetch("depth",{"symbol":symbol.upper(),"limit":20})
    klines=fetch("klines",{"symbol":symbol.upper(),"interval":"1m","limit":8})
    receipt=time.time(); now_ms=int(receipt*1000)
    with _BX_LOCK:
        st=_bx_state(symbol)
        for row in trades:
            try:
                trade_id=int(row["a"])
                if st["last_agg_id"] is not None and trade_id<=st["last_agg_id"]: continue
                price=float(row["p"]); qty=float(row["q"])
                side="SELL" if bool(row["m"]) else "BUY"
                if price>0 and qty>0:
                    trade_ts=float(row.get("T",now_ms))/1000.0
                    st["trades"].append((trade_ts,side,price,qty))
                    st["last_price"]=price; st["last_price_ts"]=trade_ts
                    _emit_live_event({"type":"spot_trade","symbol":symbol.upper(),"side":side,"price":price,"quantity":qty,"received_ts":trade_ts})
                st["last_agg_id"]=trade_id
            except (TypeError,ValueError,KeyError): continue
        bids=sorted([(float(x[0]),float(x[1])) for x in depth.get("bids",[]) if float(x[1])>0],key=lambda x:x[0],reverse=True)
        asks=sorted([(float(x[0]),float(x[1])) for x in depth.get("asks",[]) if float(x[1])>0],key=lambda x:x[0])
        if bids and asks:
            bd=sum(p*q for p,q in bids[:10]); ad=sum(p*q for p,q in asks[:10])
            imb=(bd-ad)/max(1.0,bd+ad); depth=min(bd,ad)
            st.update({"bids":bids[:10],"asks":asks[:10],"bid":bids[0][0],"ask":asks[0][0],
                       "imbalance":imb,"book_ts":receipt,"quote_ts":receipt})
            bid_wall=max(bids[:5],key=lambda x:x[0]*x[1],default=(0.0,0.0))
            ask_wall=max(asks[:5],key=lambda x:x[0]*x[1],default=(0.0,0.0))
            st["book_history"].append((receipt,imb,depth,bid_wall[0],bid_wall[0]*bid_wall[1],ask_wall[0],ask_wall[0]*ask_wall[1]))
            _emit_live_event({"type":"spot_book","symbol":symbol.upper(),"bid":bids[0][0],"ask":asks[0][0],"bids":bids[:10],"asks":asks[:10],"imbalance":imb,"depth":depth,"received_ts":receipt})
        rows=st["candles"]
        for k in klines:
            try:
                candle={"open_time":int(k[0]),"open":float(k[1]),"high":float(k[2]),"low":float(k[3]),
                        "close":float(k[4]),"volume":float(k[5]),"closed":int(k[6])<now_ms,
                        "received_at":receipt}
                if candle["open"]<=0 or candle["close"]<=0: continue
                _emit_live_event({"type":"spot_candle","symbol":symbol.upper(),"candle":candle,"received_ts":receipt})
                if rows and rows[-1]["open_time"]==candle["open_time"]: rows[-1]=candle
                elif not rows or candle["open_time"]>rows[-1]["open_time"]: rows.append(candle)
            except (TypeError,ValueError,IndexError): continue
        st["last_price_ts"]=max(st.get("last_price_ts",0.0),receipt if not trades else st.get("last_price_ts",receipt))


def _bx_rest_poll_cycle():
    """Poll due symbols with bounded concurrency and per-symbol backoff."""
    global _BX_CONNECTED
    now=time.time()
    with _BX_LOCK:
        symbols=sorted(_BX_SYMBOLS)
        due=[symbol for symbol in symbols if now >= _BX_REST_NEXT_POLL.get(symbol,0.0)]
    if not due:
        _BX_CONNECTED=any(now-stamp<=20.0 for stamp in _BX_REST_LAST_SUCCESS.values())
        return 0

    successes=0
    with ThreadPoolExecutor(max_workers=max(1,min(4,len(due))),thread_name_prefix="binance-rest") as pool:
        futures={pool.submit(_bx_rest_poll_symbol,symbol):symbol for symbol in due}
        for future in as_completed(futures):
            symbol=futures[future]
            completed_at=time.time()
            try:
                future.result()
                successes+=1
                _BX_REST_BACKOFF[symbol]=_BX_REST_POLL_INTERVAL
                _BX_REST_NEXT_POLL[symbol]=completed_at+_BX_REST_POLL_INTERVAL
                _BX_REST_LAST_SUCCESS[symbol]=completed_at
            except Exception as exc:
                code=getattr(exc,"code",None)
                previous=_BX_REST_BACKOFF.get(symbol,_BX_REST_POLL_INTERVAL)
                delay=20.0 if code==429 else min(60.0,max(8.0,previous*2.0))
                _BX_REST_BACKOFF[symbol]=delay
                _BX_REST_NEXT_POLL[symbol]=completed_at+delay
                if completed_at-getattr(_bx_rest_poll_cycle,"last_error_log",0)>30:
                    print(f"Binance REST fallback backing off {symbol} for {int(delay)}s: {type(exc).__name__}: {str(exc)[:120]}",flush=True)
                    _bx_rest_poll_cycle.last_error_log=completed_at

    now=time.time()
    _BX_CONNECTED=any(now-stamp<=20.0 for stamp in _BX_REST_LAST_SUCCESS.values())
    if successes and not getattr(_bx_rest_poll_cycle,"announced",False):
        print(f"Binance REST market-data fallback active: {successes}/{len(due)} due assets; paced trades + depth + 1m candles",flush=True)
        _bx_rest_poll_cycle.announced=True
    return successes

def _bx_loop():
    global _BX_CONNECTED, _BX_REST_MODE
    try: import websocket
    except Exception:
        print("Binance WebSocket dependency missing; using REST market-data fallback",flush=True)
        _BX_REST_MODE=True
    while True:
        if _BX_REST_MODE:
            _bx_rest_poll_cycle()
            time.sleep(1)
            continue
        ws=None
        try:
            with _BX_LOCK: symbols=sorted(_BX_SYMBOLS)
            streams=[]
            for symbol in symbols:
                streams.extend([f"{symbol}@aggTrade",f"{symbol}@depth10@100ms",f"{symbol}@kline_1m"])
            if not streams: time.sleep(2); continue
            url="wss://stream.binance.com:9443/stream?streams="+"/".join(streams)
            ws=websocket.create_connection(url,timeout=8,enable_multithread=True); ws.settimeout(1)
            _BX_CONNECTED=True
            print(f"Binance spot live feed connected: {', '.join(symbols)} trades + depth + 1m candles",flush=True)
            last_ping=time.time()
            while True:
                if time.time()-last_ping>=20: ws.ping(); last_ping=time.time()
                try: message=ws.recv()
                except websocket.WebSocketTimeoutException: continue
                if message: _bx_handle(message)
        except Exception as exc:
            _BX_CONNECTED=False
            status=getattr(exc,"status_code",None)
            if status==451 or "Handshake status 451" in str(exc):
                _BX_REST_MODE=True
                print("Binance WebSocket rejected with HTTP 451; switching to data-api.binance.vision REST polling instead of reconnecting endlessly.",flush=True)
            else:
                print(f"Binance exchange feed reconnect: {type(exc).__name__}: {str(exc)[:140]}",flush=True)
            time.sleep(2)
        finally:
            _BX_CONNECTED=False
            try:
                if ws: ws.close()
            except Exception: pass


def exchange_snapshot(asset, seconds=10):
    symbol=_ASSET_SYMBOLS.get(str(asset).upper())
    empty={"asset":str(asset).upper(),"symbol":symbol.upper() if symbol else None,
           "trade_count":0,"buy_notional":0.0,"sell_notional":0.0,"net_flow_pct":0.0,
           "trade_move_pct":None,"trade_age":None,"bid":None,"ask":None,
           "spread_pct":None,"imbalance":0.0,"depth_usd":0.0,"book_age":None,
           "quote_age":None,"last_price":None,"candle_1m_pct":None,"candle_5m_pct":None,
           "candle_bias":"UNKNOWN","candle_high":None,"candle_low":None,
           "stack_side":"NEUTRAL","stack_persistence_pct":0.0,"stack_observations":0,
           "large_trade_threshold":5000.0,"large_buy_count":0,"large_sell_count":0,
           "large_buy_notional":0.0,"large_sell_notional":0.0,"large_net_flow_pct":0.0,
           "stream_connected":_BX_CONNECTED}
    if not symbol: return empty
    now=time.time()
    with _BX_LOCK:
        st=_BX_STATE.get(symbol)
        if not st: return empty
        all_trades=list(st["trades"])
        trades=[x for x in all_trades if now-x[0]<=seconds]
        bids=list(st["bids"]); asks=list(st["asks"]); bid=st["bid"]; ask=st["ask"]
        book_ts=st["book_ts"]; quote_ts=st["quote_ts"]; candles=list(st["candles"])
        book_history=[x for x in st.get("book_history",[]) if now-x[0]<=5]
        last_price=st["last_price"]; last_price_ts=st["last_price_ts"]
    large=large_print_summary(all_trades,seconds,minimum_notional=5000.0)
    buy=sum(p*q for _,side,p,q in trades if side=="BUY")
    sell=sum(p*q for _,side,p,q in trades if side=="SELL")
    total=buy+sell; prices=[x[2] for x in trades]
    move=(prices[-1]/prices[0]-1)*100 if len(prices)>=2 and prices[0]>0 else None
    trade_age=now-trades[-1][0] if trades else None
    bd=sum(p*q for p,q in bids[:10]); ad=sum(p*q for p,q in asks[:10])
    top3_bd=sum(p*q for p,q in bids[:3]); top3_ad=sum(p*q for p,q in asks[:3])
    top3_imbalance=(top3_bd-top3_ad)/max(1.0,top3_bd+top3_ad) if bids and asks else 0.0
    top5_bids=bids[:5]; top5_asks=asks[:5]
    top5_bd=sum(p*q for p,q in top5_bids); top5_ad=sum(p*q for p,q in top5_asks)
    top5_bid_levels=[{"price":p,"size":q,"notional":p*q} for p,q in top5_bids]
    top5_ask_levels=[{"price":p,"size":q,"notional":p*q} for p,q in top5_asks]
    small_bid_usd=sum(x["notional"] for x in top5_bid_levels if x["notional"]<5000)
    large_bid_usd=sum(x["notional"] for x in top5_bid_levels if 5000<=x["notional"]<25000)
    whale_bid_usd=sum(x["notional"] for x in top5_bid_levels if x["notional"]>=25000)
    small_ask_usd=sum(x["notional"] for x in top5_ask_levels if x["notional"]<5000)
    large_ask_usd=sum(x["notional"] for x in top5_ask_levels if 5000<=x["notional"]<25000)
    whale_ask_usd=sum(x["notional"] for x in top5_ask_levels if x["notional"]>=25000)
    top5_imbalance=(top5_bd-top5_ad)/max(1.0,top5_bd+top5_ad) if bids and asks else 0.0
    max_bid_wall=max((p*q for p,q in top5_bids),default=0.0)
    max_ask_wall=max((p*q for p,q in top5_asks),default=0.0)
    # A wall is whale-sized resting liquidity, not proof of a buyer identity.
    whale_side=("UP" if max_bid_wall>=25000 and max_bid_wall>=max(1.8*max_ask_wall,50000) else
                "DOWN" if max_ask_wall>=25000 and max_ask_wall>=max(1.8*max_bid_wall,50000) else "NONE")
    liquidity_side="UP" if top5_imbalance>=0.08 else "DOWN" if top5_imbalance<=-0.08 else "BALANCED"
    imbalance=(bd-ad)/max(1.0,bd+ad) if bids and asks else 0.0
    depth=min(bd,ad) if bids and asks else 0.0
    stack_side="UP" if imbalance>=0.04 else "DOWN" if imbalance<=-0.04 else "NEUTRAL"
    stack_persistence=100*sum(1 for row in book_history if (row[1]>=0.04 if stack_side=="UP" else row[1]<=-0.04 if stack_side=="DOWN" else False))/max(1,len(book_history))
    bid_wall_level=max(top5_bids,key=lambda x:x[0]*x[1],default=(0.0,0.0))
    ask_wall_level=max(top5_asks,key=lambda x:x[0]*x[1],default=(0.0,0.0))
    bid_wall_price,bid_wall_usd=bid_wall_level[0],bid_wall_level[0]*bid_wall_level[1]
    ask_wall_price,ask_wall_usd=ask_wall_level[0],ask_wall_level[0]*ask_wall_level[1]
    def wall_persistence(price,notional,price_index,notional_index):
        if price<=0 or notional<25000 or len(book_history)<3: return 0.0
        matches=0
        for row in book_history:
            if len(row)<=notional_index: continue
            hist_price=float(row[price_index] or 0); hist_notional=float(row[notional_index] or 0)
            if hist_price>0 and abs(hist_price-price)/price<=0.0008 and hist_notional>=max(5000.0,notional*0.50):
                matches+=1
        return 100.0*matches/max(1,len(book_history))
    bid_wall_persistence=wall_persistence(bid_wall_price,bid_wall_usd,3,4)
    ask_wall_persistence=wall_persistence(ask_wall_price,ask_wall_usd,5,6)
    large_buy_count=int(large.get("large_buy_count",0) or 0)
    large_sell_count=int(large.get("large_sell_count",0) or 0)
    large_net_flow=float(large.get("large_net_flow_pct",0) or 0)
    bid_wall_confirmed=(bid_wall_usd>=25000 and bid_wall_persistence>=60 and len(book_history)>=5
                        and large_buy_count>=1 and large_net_flow>=10)
    ask_wall_confirmed=(ask_wall_usd>=25000 and ask_wall_persistence>=60 and len(book_history)>=5
                        and large_sell_count>=1 and large_net_flow<=-10)
    spoof_side=("UP" if whale_side=="UP" and len(book_history)>=5 and bid_wall_persistence<45 and not bid_wall_confirmed
                else "DOWN" if whale_side=="DOWN" and len(book_history)>=5 and ask_wall_persistence<45 and not ask_wall_confirmed
                else "NONE")
    spoof_risk=80.0 if spoof_side in ("UP","DOWN") else (
        55.0 if (whale_side=="UP" and bid_wall_persistence<60 or whale_side=="DOWN" and ask_wall_persistence<60) else 0.0)
    validated_imbalance=imbalance
    validated_top3_imbalance=top3_imbalance
    if spoof_side=="UP":
        if validated_imbalance>0: validated_imbalance=0.0
        if validated_top3_imbalance>0: validated_top3_imbalance=0.0
    elif spoof_side=="DOWN":
        if validated_imbalance<0: validated_imbalance=0.0
        if validated_top3_imbalance<0: validated_top3_imbalance=0.0
    closed_for_regime=[x for x in candles if x.get("closed")]
    ranges=[100.0*(x["high"]-x["low"])/x["open"] for x in closed_for_regime[-60:] if x.get("open",0)>0]
    atr_1m_pct=sum(ranges[-5:])/len(ranges[-5:]) if ranges else None
    baseline=sorted(ranges[:-5] or ranges)
    baseline_median=baseline[len(baseline)//2] if baseline else None
    volatility_ratio=(atr_1m_pct/baseline_median if atr_1m_pct is not None and baseline_median and baseline_median>0 else 1.0)
    volatility_regime="FAST" if volatility_ratio>=1.5 else "QUIET" if volatility_ratio<=0.65 else "NORMAL"
    hour=time.gmtime(now).tm_hour
    session_bucket="ASIA" if hour<7 else "EUROPE" if hour<13 else "US" if hour<21 else "LATE"
    spread_pct=((ask-bid)/((ask+bid)/2)*100) if bid and ask and ask>=bid else None
    closed=[x for x in candles if x["closed"]]
    c1=c5=None; bias="UNKNOWN"; hi=lo=None
    if closed:
        latest=closed[-1]; c1=(latest["close"]/latest["open"]-1)*100 if latest["open"] else None
        sample=closed[-5:]
        if len(sample)>=5 and sample[0]["open"]:
            c5=(sample[-1]["close"]/sample[0]["open"]-1)*100
            hi=max(x["high"] for x in sample); lo=min(x["low"] for x in sample)
            bias="UP" if c5>0.03 and c1 is not None and c1>0 else "DOWN" if c5< -0.03 and c1 is not None and c1<0 else "MIXED"
        elif c1 is not None: bias="UP" if c1>0 else "DOWN" if c1<0 else "MIXED"
    return {"asset":str(asset).upper(),"symbol":symbol.upper(),"trade_count":len(trades),
            "buy_trade_count":sum(1 for _,side,_,_ in trades if side=="BUY"),
            "sell_trade_count":sum(1 for _,side,_,_ in trades if side=="SELL"),
            "buy_notional":buy,"sell_notional":sell,
            "net_flow_pct":100*(buy-sell)/total if total else 0.0,
            "trade_move_pct":move,"trade_age":trade_age,"bid":bid,"ask":ask,
            "spread_pct":spread_pct,"imbalance":imbalance,"depth_usd":depth,
            "top3_imbalance":top3_imbalance,"top3_bid_depth_usd":top3_bd,"top3_ask_depth_usd":top3_ad,
            "top5_bid_depth_usd":top5_bd,"top5_ask_depth_usd":top5_ad,"top5_imbalance":top5_imbalance,
            "top5_bid_levels":top5_bid_levels,"top5_ask_levels":top5_ask_levels,
            "top5_small_bid_usd":small_bid_usd,"top5_large_bid_usd":large_bid_usd,"top5_whale_bid_usd":whale_bid_usd,
            "top5_small_ask_usd":small_ask_usd,"top5_large_ask_usd":large_ask_usd,"top5_whale_ask_usd":whale_ask_usd,
            "whale_book_side":whale_side,"whale_bid_wall_usd":max_bid_wall,"whale_ask_wall_usd":max_ask_wall,
            "bid_wall_price":bid_wall_price,"ask_wall_price":ask_wall_price,
            "bid_wall_persistence_pct":bid_wall_persistence,"ask_wall_persistence_pct":ask_wall_persistence,
            "bid_wall_confirmed":bid_wall_confirmed,"ask_wall_confirmed":ask_wall_confirmed,
            "spoof_side":spoof_side,"spoof_risk":spoof_risk,
            "validated_imbalance":validated_imbalance,"validated_top3_imbalance":validated_top3_imbalance,
            "volatility_regime":volatility_regime,"volatility_ratio":volatility_ratio,
            "atr_1m_pct":atr_1m_pct,"session_bucket":session_bucket,
            "top5_liquidity_side":liquidity_side,
            "book_age":now-book_ts if book_ts else None,"quote_age":now-quote_ts if quote_ts else None,
            "last_price":last_price,"price_age":now-last_price_ts if last_price_ts else None,
            "candle_1m_pct":c1,"candle_5m_pct":c5,"candle_bias":bias,
            "candle_high":hi,"candle_low":lo,
            "stack_side":stack_side,"stack_persistence_pct":stack_persistence,
            "stack_observations":len(book_history),**large,"stream_connected":_BX_CONNECTED}


def live_flow_snapshot(token, seconds=10):
    return flow_snapshot(token,seconds)
