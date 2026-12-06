"""Coinbase BTC order-flow, depth-wall and RSI monitor (read-only)."""
from __future__ import annotations
import time
from collections import deque
from datetime import datetime, timezone
from urllib.request import Request, urlopen
import json

BASE = "https://api.exchange.coinbase.com"
PRODUCT = "BTC-USD"
MIN_LARGE_USD = 100_000.0
WHALE_USD = 1_000_000.0
MEGA_WHALE_USD = 10_000_000.0

def _get(path):
    req = Request(BASE + path, headers={"User-Agent":"Jarvis-Obsidian/1.0","Accept":"application/json"})
    with urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))

def _rsi(closes, period=14):
    """Standard Wilder RSI using the full available one-minute close series."""
    if len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    gains = [max(0.0, x) for x in changes]
    losses = [max(0.0, -x) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return round(100 - (100 / (1 + avg_gain/avg_loss)), 1)

class CoinbaseBTCMonitor:
    def __init__(self):
        self.last_trade_id = 0
        self.last_wall_alert = {}
        self.last_candles = 0.0
        self.closes = deque(maxlen=200)
        self.last_update = None
        self.last_alerts = deque(maxlen=30)

    def poll(self):
        now = time.time()
        book = _get("/products/" + PRODUCT + "/book?level=2")
        bids = book.get("bids") or []
        asks = book.get("asks") or []
        def levels(rows, side):
            out=[]
            for row in rows[:50]:
                try:
                    price, size = float(row[0]), float(row[1])
                    usd=price*size
                    if price>0 and size>0:
                        out.append({"price":price,"size":size,"usd":round(usd,2),"side":side,"large":usd>=MIN_LARGE_USD})
                except (TypeError,ValueError,IndexError):
                    continue
            return out
        bid_levels, ask_levels = levels(bids,"BUY"), levels(asks,"SELL")
        bid_depth=sum(x["usd"] for x in bid_levels[:10])
        ask_depth=sum(x["usd"] for x in ask_levels[:10])
        best_bid=bid_levels[0]["price"] if bid_levels else None
        best_ask=ask_levels[0]["price"] if ask_levels else None
        spread_bps=round((best_ask-best_bid)/((best_ask+best_bid)/2)*10000,2) if best_bid and best_ask and best_ask>=best_bid else None

        alerts=[]
        for level in bid_levels+ask_levels:
            if level["usd"] < MIN_LARGE_USD:
                continue
            key=level["side"]+":"+str(round(level["price"],1))
            old=self.last_wall_alert.get(key,0)
            if now-old>60:
                self.last_wall_alert[key]=now
                alerts.append({"kind":"RESTING_ORDER","side":level["side"],"notional_usd":level["usd"],"price":level["price"],"title":"BTC · LARGE RESTING "+level["side"],"priority":"LARGE","executed":False,"reason":"Coinbase visible book liquidity only; this order can be moved or canceled and is not a confirmed trade."})

        trades=_get("/products/"+PRODUCT+"/trades?limit=100")
        trades=sorted(trades,key=lambda x:int(x.get("trade_id",0)))
        fresh=[]
        if self.last_trade_id == 0 and trades:
            self.last_trade_id=max(int(x.get("trade_id",0)) for x in trades)
            trades=[]  # Establish a baseline; never alert on historical prints at startup.
        for trade in trades:
            tid=int(trade.get("trade_id",0))
            if tid<=self.last_trade_id:
                continue
            self.last_trade_id=max(self.last_trade_id,tid)
            try:
                price=float(trade["price"]); size=float(trade["size"])
                usd=price*size
                # Coinbase Exchange REST reports the maker side; invert to identify taker aggression.
                maker=str(trade.get("side","")).lower()
                side="SELL" if maker=="buy" else "BUY" if maker=="sell" else "UNKNOWN"
                row={"trade_id":tid,"side":side,"price":price,"size":size,"notional_usd":round(usd,2),"time":trade.get("time")}
                fresh.append(row)
                if usd>=MIN_LARGE_USD and side in ("BUY","SELL"):
                    whale=usd>=WHALE_USD
                    mega=usd>=MEGA_WHALE_USD
                    tier="MEGA WHALE" if mega else "WHALE" if whale else "LARGE"
                    alerts.append({"kind":"EXECUTED_TRADE","side":side,"notional_usd":round(usd,2),"price":price,"title":"BTC · "+tier+" EXECUTED "+side,"priority":tier.replace(" ","_"),"executed":True,"trade_id":tid,"time":trade.get("time"),"reason":"Confirmed Coinbase trade print. Aggressor side is inferred by inverting the exchange REST maker-side field."})
            except (TypeError,ValueError,KeyError):
                continue

        if now-self.last_candles>=55 or len(self.closes)<15:
            candles=_get("/products/"+PRODUCT+"/candles?granularity=60")
            rows=sorted(candles,key=lambda x:x[0])
            self.closes.clear()
            self.closes.extend(float(row[4]) for row in rows if len(row)>=5 and float(row[4])>0)
            self.last_candles=now
        rsi=_rsi(list(self.closes),14)
        price=float(bids[0][0]) if bids else (float(asks[0][0]) if asks else None)
        payload={"type":"coinbase_btc_intel","asset":"BTC","exchange":"Coinbase Exchange","product":PRODUCT,"price":price,"rsi14":rsi,"rsi_state":"OVERBOUGHT" if rsi is not None and rsi>=70 else "OVERSOLD" if rsi is not None and rsi<=30 else "NEUTRAL" if rsi is not None else "WARMING UP","bid_depth_10":round(bid_depth,2),"ask_depth_10":round(ask_depth,2),"depth_imbalance_pct":round((bid_depth-ask_depth)/max(1,bid_depth+ask_depth)*100,1),"spread_bps":spread_bps,"bids":bid_levels[:20],"asks":ask_levels[:20],"large_buy_count":sum(x["side"]=="BUY" for x in fresh if x["notional_usd"]>=MIN_LARGE_USD),"large_sell_count":sum(x["side"]=="SELL" for x in fresh if x["notional_usd"]>=MIN_LARGE_USD),"large_trades": [x for x in fresh if x["notional_usd"]>=MIN_LARGE_USD][-12:],"alerts":alerts,"received_ts":now,"updated_at":datetime.now(timezone.utc).isoformat(),"source":"Coinbase Exchange public REST · 1m candles, level-2 book and recent trades","status":"LIVE"}
        self.last_update=payload
        return payload
