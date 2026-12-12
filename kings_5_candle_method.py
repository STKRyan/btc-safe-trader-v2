"""Independent King's 5 Candle Method paper-signal evaluator."""
from __future__ import annotations
def _watch(reason):
    return {"strategy":"KINGS_5_CANDLE","direction":"WAIT","action":"WAIT · FIVE-CANDLE SETUP NOT CONFIRMED","status":"WATCHING","evidence_pct":0,"flip_risk_pct":100,"reason":reason,"entry_block_reason":reason,"risk_tier":"STANDARD"}
def analyze_five_candle(asset,timeframe,candles):
    if str(asset or "").upper()!="BTC" or int(timeframe) not in (5,15) or not isinstance(candles,list) or len(candles)<30:
        return _watch("Waiting for 30+ BTC candles on the 5m or 15m chart.")
    bars=[]
    for row in candles:
        try: bars.append({"open":float(row[1]),"high":float(row[2]),"low":float(row[3]),"close":float(row[4]),"volume":float(row[5])})
        except (TypeError,ValueError,IndexError): continue
    bars=bars[:-1]
    if len(bars)<25: return _watch("Waiting for five completed candles and enough structure history.")
    five,structure=bars[-5:],bars[-25:-5]
    last,prior=five[-1],five[-2]
    price=last["close"]; support=min(x["low"] for x in structure); resistance=max(x["high"] for x in structure)
    avg_range=sum(max(x["high"]-x["low"],price*.00001) for x in structure[-10:])/10
    body=abs(last["close"]-last["open"]); lower=min(last["open"],last["close"])-last["low"]; upper=last["high"]-max(last["open"],last["close"])
    greens=sum(x["close"]>x["open"] for x in five); reds=sum(x["close"]<x["open"] for x in five)
    volbase=sum(x["volume"] for x in structure[-10:])/10; volratio=last["volume"]/max(volbase,1e-12)
    br=last["low"]<=support+avg_range*.25 and last["close"]>last["open"] and lower>=max(body,avg_range*.15)
    sr=last["high"]>=resistance-avg_range*.25 and last["close"]<last["open"] and upper>=max(body,avg_range*.15)
    bb=last["close"]>resistance and prior["close"]>resistance and greens>=3
    sb=last["close"]<support and prior["close"]<support and reds>=3
    bc=last["close"]>prior["high"] and greens>=3; sc=last["close"]<prior["low"] and reds>=3
    up=(2 if br else 0)+(3 if bb else 0)+(1 if bc else 0)+(1 if greens>=4 else 0)+(1 if volratio>=1.25 else 0)
    down=(2 if sr else 0)+(3 if sb else 0)+(1 if sc else 0)+(1 if reds>=4 else 0)+(1 if volratio>=1.25 else 0)
    direction="UP" if up>=5 and up>=down+2 else "DOWN" if down>=5 and down>=up+2 else "WAIT"
    rejection = "Bullish rejection at support" if br else "Bearish rejection at resistance" if sr else "No confirmed rejection"
    breakout = "Confirmed bullish breakout" if bb else "Confirmed bearish breakdown" if sb else "No confirmed breakout"
    structure_label = "Bullish support rejection" if br else "Bearish resistance rejection" if sr else "Bullish breakout" if bb else "Bearish breakdown" if sb else "Mixed / waiting for structure"
    structure_reason = f"{greens}/5 bullish candles · {reds}/5 bearish candles · relative volume {volratio:.2f}× · UP {up} vs DOWN {down}"
    if direction=="WAIT":
        reason = "Five-candle structure is not decisive; monitoring support, resistance and rejection. " + structure_reason
        out=_watch(reason)
        out.update({
            "support":support,"resistance":resistance,
            "five_candle_up_points":up,"five_candle_down_points":down,
            "volume_ratio":round(volratio,2),"relative_volume":round(volratio,2),
            "bullish_candles":greens,"bearish_candles":reds,
            "structure_label":structure_label,"structure_reason":structure_reason,
            "rejection":rejection,"breakout":breakout,"reason":reason,
        })
        return out
    stop=min(support,last["low"]-avg_range*.15) if direction=="UP" else max(resistance,last["high"]+avg_range*.15)
    risk=abs(price-stop)
    if risk<=0 or risk/price>.025: return _watch("Risk distance is too wide; no protected paper entry.")
    target=price+risk*1.5 if direction=="UP" else price-risk*1.5
    score=min(92,60+max(up,down)*4+(4 if volratio>=1.25 else 0))
    reason = ("Bullish five-candle setup confirmed" if direction=="UP" else "Bearish five-candle setup confirmed") + " · " + structure_reason
    return {
        "strategy":"KINGS_5_CANDLE","direction":direction,
        "action":"PAPER BUY" if direction=="UP" else "PAPER SELL",
        "status":"CONFIRMED · PAPER ONLY","evidence_pct":score,
        "up_evidence_pct":score if direction=="UP" else 0,
        "down_evidence_pct":score if direction=="DOWN" else 0,
        "entry_price":price,"planned_entry_price":price,
        "target_price":target,"planned_target_price":target,
        "stop_price":stop,"planned_stop_price":stop,
        "support":support,"resistance":resistance,
        "volume_ratio":round(volratio,2),"relative_volume":round(volratio,2),
        "bullish_candles":greens,"bearish_candles":reds,
        "five_candle_up_points":up,"five_candle_down_points":down,
        "structure_label":structure_label,"structure_reason":structure_reason,
        "rejection":rejection,"breakout":breakout,"reason":reason,
        "risk_tier":"STANDARD",
        "risk_reason":"Five completed candles, structure and risk-distance checks passed.",
        "entry_block_reason":"Independent five-candle paper signal; no majority vote is used.",
        "flip_risk_pct":35,
    }
