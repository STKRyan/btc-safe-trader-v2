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


_OKX_CHART_BARS = {
    "5m": "5m", "15m": "15m", "1h": "1H",
    "4h": "4H", "12h": "12H", "1d": "1D", "1w": "1W",
}


def _fetch_chart_rows(asset, interval, limit=100):
    """Prefer Binance candles, then use independent OKX candles if unavailable."""
    errors = []
    symbol = str(asset).upper() + "USDT"
    try:
        rows = _get(BINANCE + "klines", {
            "symbol": symbol, "interval": interval, "limit": limit,
        })
        if isinstance(rows, list) and len(rows) >= 60:
            return rows, "BINANCE"
        errors.append("Binance candle history incomplete")
    except Exception as exc:
        errors.append("Binance " + type(exc).__name__)

    okx_bar = _OKX_CHART_BARS.get(str(interval).lower())
    if okx_bar:
        try:
            payload = _get(OKX + "candles", {
                "instId": str(asset).upper() + "-USDT",
                "bar": okx_bar, "limit": str(limit),
            })
            rows = payload.get("data") if isinstance(payload, dict) else None
            rows = [row for row in (rows or []) if isinstance(row, (list, tuple)) and len(row) >= 6]
            rows.sort(key=lambda row: int(row[0]))
            if len(rows) >= 60:
                return rows, "OKX"
            errors.append("OKX candle history incomplete")
        except Exception as exc:
            errors.append("OKX " + type(exc).__name__)
    raise RuntimeError("; ".join(errors) or "No independent candle source available")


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


def adjudicate_bot_signals(rows, timeframe_minutes=15, max_age_seconds=90.0):
    """Collapse fresh external bot updates into one conservative consensus vote.

    Rows are (JSON payload, age_seconds), newest first. Repeated updates from
    one publisher count once; only distinct named bot sources add independent
    votes. Scores are evidence filters, never calibrated win probabilities.
    """
    try:
        timeframe = int(timeframe_minutes)
    except (TypeError, ValueError):
        return {"available": False, "fresh": False, "side": None,
                "source_count": 0, "sources": [], "reason": "Invalid timeframe"}
    if timeframe not in (5, 15, 60, 240, 720, 1440):
        return {"available": False, "fresh": False, "side": None,
                "source_count": 0, "sources": [], "reason": "Unsupported timeframe"}
    latest_by_source = {}
    for payload, age_seconds in rows or []:
        if not isinstance(payload, dict):
            continue
        try:
            age = float(age_seconds)
        except (TypeError, ValueError):
            continue
        if age < 0 or age > max_age_seconds:
            continue
        raw_timeframe = payload.get("timeframe", payload.get("timeframe_minutes", timeframe))
        if isinstance(raw_timeframe, str):
            label = raw_timeframe.strip().lower()
            units = {"m": 1, "h": 60, "d": 1440}
            suffix = label[-1:] if label else ""
            try:
                event_tf = int(float(label[:-1]) * units[suffix]) if suffix in units else int(label)
            except (TypeError, ValueError):
                continue
        else:
            try:
                event_tf = int(raw_timeframe)
            except (TypeError, ValueError):
                continue
        if event_tf != timeframe:
            continue
        source = str(
            payload.get("source") or payload.get("bot_name") or
            payload.get("bot") or payload.get("publisher") or
            payload.get("strategy") or payload.get("venue") or
            payload.get("name") or "unspecified"
        ).strip().lower()
        if source in latest_by_source:
            continue
        initial_call = payload.get("initial_call")
        if isinstance(initial_call, dict):
            initial_call = initial_call.get("side") or initial_call.get("direction")
        side = str(initial_call or payload.get("side") or payload.get("direction") or "").strip().upper()
        if side not in ("UP", "DOWN"):
            action = str(payload.get("action") or "").strip().upper()
            side = "UP" if action.startswith("BUY") else ("DOWN" if action.startswith("SELL") else "")
        confidence = payload.get(
            "strength", payload.get("confidence", payload.get("evidence_score", payload.get("score", 0)))
        )
        try:
            confidence = float(confidence)
            if 0 < confidence <= 1:
                confidence *= 100.0
        except (TypeError, ValueError):
            confidence = 0.0
        initial_brains = payload.get("initial_brains") or []
        if confidence < 60.0 and isinstance(initial_brains, list):
            brain_votes = []
            for brain in initial_brains:
                if not isinstance(brain, dict) or brain.get("available") is False or brain.get("fresh") is False:
                    continue
                brain_side = str(brain.get("side") or "").strip().upper()
                try:
                    brain_score = float(brain.get("confidence", 0) or 0)
                    if 0 < brain_score <= 1:
                        brain_score *= 100.0
                except (TypeError, ValueError):
                    continue
                if brain_side in ("UP", "DOWN") and brain_score >= 60.0:
                    brain_votes.append((brain_side, brain_score))
            up_votes = [score for brain_side, score in brain_votes if brain_side == "UP"]
            down_votes = [score for brain_side, score in brain_votes if brain_side == "DOWN"]
            if max(len(up_votes), len(down_votes)) >= 2 and len(up_votes) != len(down_votes):
                side = "UP" if len(up_votes) > len(down_votes) else "DOWN"
                winning_scores = up_votes if side == "UP" else down_votes
                confidence = sum(winning_scores) / len(winning_scores)
        if side not in ("UP", "DOWN") or confidence < 60.0:
            continue
        latest_by_source[source] = {
            "source": source, "side": side,
            "evidence_score": round(max(0.0, min(100.0, confidence)), 1),
        }
    votes = list(latest_by_source.values())
    if not votes:
        return {
            "available": False, "fresh": False, "side": None,
            "source_count": 0, "sources": [],
            "reason": "No fresh, directional external bot updates",
        }
    up = sum(vote["side"] == "UP" for vote in votes)
    down = sum(vote["side"] == "DOWN" for vote in votes)
    if up == down:
        return {
            "available": True, "fresh": True, "side": None,
            "source_count": len(votes), "sources": votes,
            "conflict": True, "reason": "Existing bot sources disagree",
        }
    side = "UP" if up > down else "DOWN"
    supporters = [vote for vote in votes if vote["side"] == side]
    return {
        "available": True, "fresh": True, "side": side,
        "source_count": len(votes), "support_count": len(supporters),
        "evidence_score": round(sum(v["evidence_score"] for v in supporters) / len(supporters), 1),
        "sources": votes, "conflict": False,
        "reason": "Distinct fresh bot sources support " + side,
    }


def _chart_majority(checks, context_direction):
    """Require a 3-of-5 indicator majority plus higher-timeframe agreement."""
    up = sum(value == "UP" for value in checks.values())
    down = sum(value == "DOWN" for value in checks.values())
    direction = "UP" if up >= 3 else ("DOWN" if down >= 3 else None)
    if direction and context_direction != direction:
        return None
    return direction


def chart_brain(asset, timeframe_minutes=15):
    """Horizon-specific chart confluence; incomplete/stale horizons abstain."""
    horizon_map = {
        5: ("5m", "15m"), 15: ("15m", "1h"),
        60: ("1h", "4h"), 240: ("4h", "12h"),
        720: ("12h", "1d"), 1440: ("1d", "1w"),
    }
    try:
        timeframe = int(timeframe_minutes)
    except (TypeError, ValueError):
        return {"decision": "VETO", "reason": "Unsupported timeframe", "source": "CHART"}
    if timeframe not in horizon_map:
        return {"decision": "VETO", "reason": "Unsupported timeframe", "source": "CHART"}
    primary_interval, context_interval = horizon_map[timeframe]
    try:
        primary_rows, primary_source = _fetch_chart_rows(asset, primary_interval, 100)
        context_rows, context_source = _fetch_chart_rows(asset, context_interval, 100)
        if len(primary_rows) < 60 or len(context_rows) < 55:
            return {"decision": "VETO", "reason": "Not enough horizon-specific candle history", "source": "CHART"}
        provider = (
            primary_source if primary_source == context_source
            else primary_source + "+" + context_source
        )
        # Exclude currently-forming candles on both horizons.
        primary, context = primary_rows[:-1], context_rows[:-1]
        closes = [float(x[4]) for x in primary]
        highs = [float(x[2]) for x in primary]
        lows = [float(x[3]) for x in primary]
        volumes = [float(x[5]) for x in primary]
        context_closes = [float(x[4]) for x in context]
        if min(closes[-55:]) <= 0 or min(context_closes[-55:]) <= 0:
            return {"decision": "VETO", "reason": "Invalid candle values", "source": "CHART"}
        e20, e50 = _ema(closes, 20), _ema(closes, 50)
        c20, c50 = _ema(context_closes, 20), _ema(context_closes, 50)
        macd, macd_signal = _macd(closes)
        rsi = _rsi(closes)
        if not e20 or not e50 or not c20 or not c50 or macd is None or rsi is None:
            return {"decision": "VETO", "reason": "Indicator warm-up incomplete", "source": "CHART"}
        typical = [(float(x[2]) + float(x[3]) + float(x[4])) / 3.0 for x in primary[-20:]]
        vwap_vol = volumes[-20:]
        vwap = sum(p * v for p, v in zip(typical, vwap_vol)) / max(sum(vwap_vol), 1e-12)
        last = closes[-1]
        vol_base = sum(volumes[-21:-1]) / 20.0
        vol_ratio = volumes[-1] / max(vol_base, 1e-12)
        context_direction = "UP" if c20[-1] > c50[-1] else "DOWN"
        # Five-candle pressure is an independent microstructure confirmation.
        # It is deliberately not a whale prediction: it measures completed-candle
        # bodies, net displacement and relative volume already visible in the feed.
        five_rows = primary[-5:]
        five_opens = [float(x[1]) for x in five_rows]
        five_closes = [float(x[4]) for x in five_rows]
        five_volumes = [float(x[5]) for x in five_rows]
        five_up = sum(close > op for op, close in zip(five_opens, five_closes))
        five_down = sum(close < op for op, close in zip(five_opens, five_closes))
        five_start = five_opens[0]
        five_move_pct = ((five_closes[-1] / five_start) - 1.0) * 100.0 if five_start > 0 else 0.0
        five_volume_ratio = (
            (sum(five_volumes) / 5.0) /
            max(sum(volumes[-25:-5]) / 20.0, 1e-12)
        )
        five_candle_direction = (
            "UP" if five_up >= 4 and five_move_pct > 0 and five_volume_ratio >= 1.10
            else "DOWN" if five_down >= 4 and five_move_pct < 0 and five_volume_ratio >= 1.10
            else None
        )
        five_candle = {
            "direction": five_candle_direction,
            "bullish_candles": five_up,
            "bearish_candles": five_down,
            "net_move_pct": round(five_move_pct, 4),
            "relative_volume": round(five_volume_ratio, 3),
            "completed_candles": 5,
            "status": "CONFIRMED_PRESSURE" if five_candle_direction else "MIXED_OR_LOW_VOLUME",
        }
        checks = {
            "macd": "UP" if macd > macd_signal else "DOWN",
            "rsi": "UP" if rsi >= 52 else ("DOWN" if rsi <= 48 else None),
            "ema_trend": "UP" if e20[-1] > e50[-1] else "DOWN",
            "vwap": "UP" if last > vwap else "DOWN",
            "higher_timeframe_trend": context_direction,
        }
        up = sum(v == "UP" for v in checks.values())
        down = sum(v == "DOWN" for v in checks.values())
        # Preserve the original fast directional forecast: a clear 2-of-5
        # indicator plurality can publish an EARLY/LEAN call. This is not
        # confirmation to enter; the full chart and paper-entry gates remain.
        early_direction = "UP" if up >= 2 and up > down else ("DOWN" if down >= 2 and down > up else None)
        early_votes = max(up, down) if early_direction else 0
        # The full chart confirmation remains stricter: 3-of-5 plus higher-timeframe agreement.
        direction = _chart_majority(checks, context_direction)
        prior_high, prior_low = max(highs[-13:-1]), min(lows[-13:-1])
        last_high, last_low = highs[-1], lows[-1]
        sweep = None
        if last_low < prior_low and last > prior_low and vol_ratio >= 1.5:
            sweep = "LOW_SWEEP_RECLAIM"
        elif last_high > prior_high and last < prior_high and vol_ratio >= 1.5:
            sweep = "HIGH_SWEEP_REJECT"
        five_alignment_bonus = 0.0  # Five-candle pressure is reserved for specialist entries, not initial direction or confidence
        quality = min(95.0, 70.0 + 5.0 * max(up, down) + min(7.0, max(0.0, vol_ratio - 1.0) * 4.0) + five_alignment_bonus)
        snipe_direction = (
            "UP" if sweep == "LOW_SWEEP_RECLAIM" else
            "DOWN" if sweep == "HIGH_SWEEP_REJECT" else None
        )
        snipe_candidate = bool(
            timeframe <= 15 and snipe_direction
            and checks["rsi"] == snipe_direction
            and checks["macd"] == snipe_direction
            and five_candle_direction == snipe_direction
        )
        if direction is None or quality < 85.0:
            return {
                "decision": "VETO", "reason": f"{timeframe}m general technical confluence below threshold",
                "source": "CHART", "provider": provider,
                "early_direction": early_direction, "early_votes": early_votes,
                "observed_at": time.time(),
                "price": round(last, 10), "timeframe_minutes": timeframe,
                "primary_source": primary_source, "context_source": context_source,
                "checks": checks, "rsi": round(rsi, 2),
                "macd": round(macd, 8), "macd_signal": round(macd_signal, 8),
                "vwap": round(vwap, 8), "volume_ratio": round(vol_ratio, 3),
                "sweep": sweep, "five_candle": five_candle,
                "five_candle_direction": five_candle_direction,
                "evidence_quality": round(quality, 1),
                "snipe_candidate": snipe_candidate,
                "snipe_direction": snipe_direction,
                "snipe_reason": "Sweep reclaim/rejection + RSI/MACD + five-candle pressure alignment" if snipe_candidate else "No independent sweep setup with five-candle confirmation",
            }
        return {
            "decision": direction, "direction": direction, "source": "CHART",
            "provider": provider, "price": round(last, 10),
            "early_direction": early_direction, "early_votes": early_votes,
            "primary_source": primary_source, "context_source": context_source,
            "timeframe_minutes": timeframe, "primary_interval": primary_interval,
            "context_interval": context_interval, "evidence_quality": round(quality, 1),
            "checks": checks, "rsi": round(rsi, 2), "macd": round(macd, 8),
            "macd_signal": round(macd_signal, 8), "vwap": round(vwap, 8),
            "volume_ratio": round(vol_ratio, 3), "sweep": sweep,
            "five_candle": five_candle,
            "five_candle_direction": five_candle_direction,
            "snipe_candidate": snipe_candidate,
            "snipe_direction": snipe_direction,
            "snipe_reason": "Sweep reclaim/rejection + RSI/MACD + five-candle pressure alignment" if snipe_candidate else "No independent sweep setup with five-candle confirmation",
            "observed_at": time.time(),
        }
    except Exception as exc:
        return {"decision": "VETO", "reason": "Chart feed error: " + type(exc).__name__,
                "source": "CHART", "timeframe_minutes": timeframe}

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


def legacy_bot_signal_report(event, history, *, min_samples=20, min_win_rate=65.0,
                             min_score=3.0, max_flip_risk=50.0):
    """Turn a legacy bot update into one cautious source vote, never a win probability.

    Historical WIN/LOSS outcomes determine whether that bot is trusted for this
    asset and horizon. FLIP outcomes remain separate and do not inflate the
    denominator. The source vote also needs a fresh, internally aligned signal.
    """
    bot = str(event.get("bot") or event.get("source") or "").strip().lower()
    side = str(event.get("side") or "").strip().upper()
    initial_side = str(event.get("initial_side") or "").strip().upper()
    try:
        wins = max(0, int(history.get("wins", 0) or 0))
        losses = max(0, int(history.get("losses", 0) or 0))
        flips = max(0, int(history.get("flips", 0) or 0))
        score = float(event.get("score") or 0)
        market_score = float(event.get("market_score") or 0)
        flip_risk = float(event.get("flip_risk") if event.get("flip_risk") is not None else 100)
    except (TypeError, ValueError):
        return None
    sample = wins + losses
    win_rate = (wins / sample * 100.0) if sample else 0.0
    if not bot or sample < int(min_samples) or win_rate < float(min_win_rate):
        return None
    if side not in ("UP", "DOWN") or initial_side != side:
        return None
    score_side = "UP" if score > 0 else ("DOWN" if score < 0 else None)
    if score_side != side or abs(score) < float(min_score):
        return None
    if flip_risk >= float(max_flip_risk):
        return None
    if abs(market_score) >= 0.35:
        market_side = "UP" if market_score > 0 else "DOWN"
        if market_side != side:
            return None
    # 65 is an evidence-quality admission threshold, not a 65% win forecast.
    return {
        "source": bot,
        "bot": bot,
        "side": side,
        "confidence": 65.0,
        "evidence_score": 65.0,
        "timeframe": event.get("timeframe"),
        "history_sample": sample,
        "history_wins": wins,
        "history_losses": losses,
        "history_flips": flips,
        "history_win_rate": round(win_rate, 1),
        "flip_risk": round(flip_risk, 1),
    }
