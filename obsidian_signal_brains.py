"""Independent, read-only chart and OKX market-data brain for Obsidian.

No credentials, account endpoints, or order placement. Indicator scores are
confluence filters, never calibrated probabilities or win-rate promises.
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request

from btc_live_snipe_layer import btc_live_second_opinion

BINANCE = "https://data-api.binance.vision/api/v3/"
OKX = "https://www.okx.com/api/v5/market/"


def _get(url, params=None):
    query = urllib.parse.urlencode(params or {})
    req = urllib.request.Request(
        url + (("?" + query) if query else ""),
        headers={"User-Agent": "Obsidian-Paper-Research/1.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=7) as response:
        return json.loads(response.read().decode("utf-8"))


def _ema(values, period):
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [sum(values[:period]) / period]
    for value in values[period:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def _rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes[-period:]]
    losses = [max(-x, 0.0) for x in changes[-period:]]
    avg_gain, avg_loss = sum(gains) / period, sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    return 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))


def _macd(values):
    fast, slow = _ema(values, 12), _ema(values, 26)
    if not fast or not slow:
        return None, None
    # Align the 12-period EMA to the tail of the 26-period EMA.
    fast_tail = fast[-len(slow):]
    line = [a - b for a, b in zip(fast_tail, slow)]
    signal = _ema(line, 9)
    if not signal:
        return None, None
    return line[-1], signal[-1]


def chart_brain(asset, market=None, timeframe=5):
    """Brain 2: chart confluence plus BTC Live's independent 5m snipe challenge."""
    symbol = asset.upper() + "USDT"
    five = _get(BINANCE + "klines", {"symbol": symbol, "interval": "5m", "limit": 100})
    fifteen = _get(BINANCE + "klines", {"symbol": symbol, "interval": "15m", "limit": 80})
    one_minute = []
    if int(timeframe) == 5:
        try:
            one_minute = _get(BINANCE + "klines", {"symbol": symbol, "interval": "1m", "limit": 16})
        except Exception:
            one_minute = []
    if len(five) < 60 or len(fifteen) < 55:
        return {"decision": "VETO", "reason": "Not enough 5m/15m candle history", "source": "CHART"}
    # Ignore the currently-forming candle to avoid repainting signals.
    f, q = five[:-1], fifteen[:-1]
    closes = [float(x[4]) for x in f]
    highs = [float(x[2]) for x in f]
    lows = [float(x[3]) for x in f]
    volumes = [float(x[5]) for x in f]
    qclose = [float(x[4]) for x in q]
    if min(closes[-55:]) <= 0 or min(qclose[-55:]) <= 0:
        return {"decision": "VETO", "reason": "Invalid candle values", "source": "CHART"}
    e20, e50 = _ema(closes, 20), _ema(closes, 50)
    q20, q50 = _ema(qclose, 20), _ema(qclose, 50)
    macd, macd_signal = _macd(closes)
    rsi = _rsi(closes)
    if not e20 or not e50 or not q20 or not q50 or macd is None or rsi is None:
        return {"decision": "VETO", "reason": "Indicator warm-up incomplete", "source": "CHART"}
    typical = [(float(x[2]) + float(x[3]) + float(x[4])) / 3.0 for x in f[-20:]]
    vwap_vol = volumes[-20:]
    vwap = sum(p * v for p, v in zip(typical, vwap_vol)) / max(sum(vwap_vol), 1e-12)
    last = closes[-1]
    vol_base = sum(volumes[-21:-1]) / 20.0
    vol_ratio = volumes[-1] / max(vol_base, 1e-12)
    checks = {
        "macd": "UP" if macd > macd_signal else "DOWN",
        "rsi": "UP" if rsi >= 52 else ("DOWN" if rsi <= 48 else None),
        "ema_trend": "UP" if e20[-1] > e50[-1] else "DOWN",
        "vwap": "UP" if last > vwap else "DOWN",
        "15m_trend": "UP" if q20[-1] > q50[-1] else "DOWN",
    }
    up = sum(v == "UP" for v in checks.values())
    down = sum(v == "DOWN" for v in checks.values())
    direction = "UP" if up >= 4 else ("DOWN" if down >= 4 else None)
    # A sweep is only a candidate when price takes a recent swing and closes back inside.
    prior_high, prior_low = max(highs[-13:-1]), min(lows[-13:-1])
    last_high, last_low = highs[-1], lows[-1]
    sweep = None
    if last_low < prior_low and last > prior_low and vol_ratio >= 1.5:
        sweep = "LOW_SWEEP_RECLAIM"
    elif last_high > prior_high and last < prior_high and vol_ratio >= 1.5:
        sweep = "HIGH_SWEEP_REJECT"
    quality = min(95.0, 68.0 + 5.0 * max(up, down) + min(7.0, max(0.0, vol_ratio - 1.0) * 4.0))
    btc_live = {"available": False, "side": "WAIT", "score": 0,
                "agrees": False, "flip_risk": 95, "reason": "1m confirmation feed unavailable"}
    if direction in ("UP", "DOWN") and int(timeframe) == 5 and len(one_minute) >= 13:
        one_closes = [float(x[4]) for x in one_minute[:-1]]
        if len(one_closes) >= 11 and min(one_closes[-11:]) > 0:
            move1 = (one_closes[-1] / one_closes[-2] - 1.0) * 100.0
            move3 = (one_closes[-1] / one_closes[-4] - 1.0) * 100.0
            move10 = (one_closes[-1] / one_closes[-11] - 1.0) * 100.0
            range_low, range_high = min(lows[-20:]), max(highs[-20:])
            range_position = ((last - range_low) / max(range_high - range_low, 1e-12)) * 100.0
            btc_live = btc_live_second_opinion(
                {"move1": move1, "move3": move3, "move10": move10,
                 "rsi": rsi, "range_position": range_position, "score": max(up, down)},
                {"imbalance": float((market or {}).get("book_imbalance", 0.0) or 0.0)},
                direction
            )
            btc_live["available"] = True
            btc_live["reason"] = "BTC Live 1m/3m/10m momentum, book, RSI and range challenge"
    if direction is None or quality < 85.0:
        return {
            "decision": "VETO", "reason": "5m/15m technical confluence below threshold",
            "source": "CHART", "checks": checks, "rsi": round(rsi, 2),
            "macd": round(macd, 8), "macd_signal": round(macd_signal, 8),
            "vwap": round(vwap, 8), "volume_ratio": round(vol_ratio, 3),
            "sweep": sweep, "evidence_quality": round(quality, 1),
            "btc_live": btc_live,
        }
    return {
        "decision": direction, "direction": direction, "source": "CHART",
        "evidence_quality": round(quality, 1), "checks": checks,
        "rsi": round(rsi, 2), "macd": round(macd, 8),
        "macd_signal": round(macd_signal, 8), "vwap": round(vwap, 8),
        "volume_ratio": round(vol_ratio, 3), "sweep": sweep,
        "snipe_candidate": bool(
            int(timeframe) == 5 and sweep and checks["rsi"] == direction
            and checks["macd"] == direction and btc_live.get("available")
            and btc_live.get("agrees") and int(btc_live.get("flip_risk", 100)) < 65
        ),
        "btc_live": btc_live,
        "observed_at": time.time(),
    }


def okx_flow_snapshot(asset, reference_price):
    """Third independent venue: public OKX book + recent aggressor trades."""
    inst = asset.upper() + "-USDT"
    try:
        books = _get(OKX + "books", {"instId": inst, "sz": "20"})
        trades = _get(OKX + "trades", {"instId": inst, "limit": "100"})
        if books.get("code") != "0" or not books.get("data") or not trades.get("data"):
            return {"available": False, "reason": "OKX public feed unavailable"}
        book = books["data"][0]
        bids = [(float(x[0]), float(x[1])) for x in book.get("bids", [])[:10]]
        asks = [(float(x[0]), float(x[1])) for x in book.get("asks", [])[:10]]
        rows = trades["data"]
        if not bids or not asks or len(rows) < 10:
            return {"available": False, "reason": "OKX book/trade depth insufficient"}
        bid_usd = sum(p * q for p, q in bids)
        ask_usd = sum(p * q for p, q in asks)
        imbalance = (bid_usd - ask_usd) / max(bid_usd + ask_usd, 1e-12)
        buy = sum(float(x["px"]) * float(x["sz"]) for x in rows if x.get("side") == "buy")
        sell = sum(float(x["px"]) * float(x["sz"]) for x in rows if x.get("side") == "sell")
        total = buy + sell
        flow = 100.0 * (buy - sell) / total if total else 0.0
        bid, ask = bids[0][0], asks[0][0]
        mid = (bid + ask) / 2.0
        spread = (ask - bid) / mid * 100.0 if mid else 999.0
        price = float(rows[0]["px"])
        divergence = abs(price / reference_price - 1.0) * 100.0 if reference_price else 999.0
        if spread > 0.20 or divergence > 0.35 or min(bid_usd, ask_usd) < 10000:
            return {"available": False, "reason": "OKX spread, depth, or price divergence failed",
                    "spread_pct": round(spread, 4), "depth_usd": round(min(bid_usd, ask_usd), 2),
                    "price_divergence_pct": round(divergence, 4)}
        if flow >= 6.0 and imbalance >= 0.06:
            direction = "UP"
        elif flow <= -6.0 and imbalance <= -0.06:
            direction = "DOWN"
        else:
            direction = None
        return {
            "available": direction is not None, "direction": direction,
            "source": "OKX", "flow_pct": round(flow, 3),
            "book_imbalance": round(imbalance, 4), "spread_pct": round(spread, 4),
            "depth_usd": round(min(bid_usd, ask_usd), 2),
            "price_divergence_pct": round(divergence, 4),
            "trade_count": len(rows), "observed_at": time.time(),
            "reason": "OKX liquidity confirms" if direction else "OKX flow/book do not align",
        }
    except Exception as exc:
        return {"available": False, "reason": "OKX feed error: " + type(exc).__name__}
