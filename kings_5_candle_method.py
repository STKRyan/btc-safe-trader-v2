"""King's 5 Candle Method: independent BTC 15m paper strategy.

Five completed candles are the trigger window. A wider BTC 15m history window
is used to map support/resistance, swing structure, retests and liquidity
sweeps. Shared brains are context/veto only. No live orders are submitted.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

ASSET = "BTC"
TIMEFRAME_MINUTES = 15
MIN_STAKE_USD = 10.0
MAX_STAKE_USD = 50.0
STANDARD_TARGET_ROI = (0.10, 0.30)
SNIPE_MAX_TARGET_ROI = 0.60
MAX_CANDLE_AGE_SECONDS = 15 * 60 * 2
MIN_CONTEXT_CANDLES = 20


@dataclass(frozen=True)
class Candle:
    open: float
    high: float
    low: float
    close: float
    volume: float
    closed_at: float

    @classmethod
    def from_value(cls, value: Any) -> "Candle":
        if isinstance(value, dict):
            return cls(float(value["open"]), float(value["high"]),
                       float(value["low"]), float(value["close"]),
                       float(value.get("volume", 0) or 0),
                       float(value.get("closed_at", value.get("close_time", value.get("timestamp", 0)))))
        # Binance kline shape: [open_time, open, high, low, close, volume, close_time]
        return cls(float(value[1]), float(value[2]), float(value[3]),
                   float(value[4]), float(value[5]), float(value[6]) / 1000.0)


def _parse(raw: Iterable[Any]) -> list[Candle]:
    return [Candle.from_value(x) for x in raw]


def _validate(candles: list[Candle], now: float, exact: Optional[int] = None) -> None:
    if exact is not None and len(candles) != exact:
        raise ValueError(f"Exactly {exact} completed BTC 15-minute candles are required")
    if len(candles) < 5:
        raise ValueError("At least five completed BTC 15-minute candles are required")
    if any(min(c.open, c.high, c.low, c.close) <= 0 or c.high < max(c.open, c.close)
           or c.low > min(c.open, c.close) or c.volume < 0 for c in candles):
        raise ValueError("Invalid OHLCV candle")
    if any(c.closed_at <= 0 or c.closed_at > now or now-c.closed_at > MAX_CANDLE_AGE_SECONDS
           for c in candles[-5:]):
        raise ValueError("Latest five-candle trigger window is stale, incomplete, or future-dated")
    if any(candles[i].closed_at >= candles[i+1].closed_at for i in range(len(candles)-1)):
        raise ValueError("Candles must be in chronological order")


def _levels(history: list[Candle], current: float) -> tuple[list[float], list[float]]:
    """Cluster confirmed local swing lows/highs into practical S/R levels."""
    lows, highs = [], []
    window = history[-100:]
    for i in range(2, len(window)-2):
        c = window[i]
        if c.low <= min(x.low for x in window[i-2:i]) and c.low <= min(x.low for x in window[i+1:i+3]):
            lows.append(c.low)
        if c.high >= max(x.high for x in window[i-2:i]) and c.high >= max(x.high for x in window[i+1:i+3]):
            highs.append(c.high)

    # Include recent local extremes as provisional levels, but do not treat
    # a single unconfirmed wick as a strong multi-touch zone.
    lows.append(min(c.low for c in window[-12:]))
    highs.append(max(c.high for c in window[-12:]))

    atr = sum(max(c.high-c.low, abs(c.high-c.close), abs(c.low-c.close))
              for c in window[-14:]) / min(14, len(window))
    tolerance = max(current * 0.0012, atr * 0.22)
    def cluster(values: list[float]) -> list[float]:
        groups: list[list[float]] = []
        for value in sorted(values):
            if groups and abs(value - sum(groups[-1])/len(groups[-1])) <= tolerance:
                groups[-1].append(value)
            else:
                groups.append([value])
        return [sum(g)/len(g) for g in groups if len(g) >= 1]
    supports = sorted((x for x in cluster(lows) if x < current), reverse=True)
    resistances = sorted(x for x in cluster(highs) if x > current)
    return supports, resistances


def _market_map(history: list[Candle], trigger: list[Candle]) -> Dict[str, Any]:
    last = trigger[-1]
    price = last.close
    supports, resistances = _levels(history, price)
    nearest_support = supports[0] if supports else None
    nearest_resistance = resistances[0] if resistances else None
    avg_range = sum(c.high-c.low for c in history[-14:]) / min(14, len(history))
    atr_pct = avg_range / price if price else 0.0
    sr_tol = max(price * 0.0015, avg_range * 0.25)

    # Wick rejection: wick must be material relative to body/range and close
    # back away from the extreme. Confirmed rejection is stronger on a prior
    # candle followed by directional close.
    body = abs(last.close-last.open)
    rng = max(last.high-last.low, 1e-12)
    upper_wick = last.high-max(last.open,last.close)
    lower_wick = min(last.open,last.close)-last.low
    support_rejection = (nearest_support is not None and
                         last.low <= nearest_support+sr_tol and
                         lower_wick/rng >= 0.35 and
                         (last.close-last.low)/rng >= 0.60)
    resistance_rejection = (nearest_resistance is not None and
                            last.high >= nearest_resistance-sr_tol and
                            upper_wick/rng >= 0.35 and
                            (last.high-last.close)/rng >= 0.60)

    prev_high = max(c.high for c in history[-6:-1]) if len(history) >= 6 else max(c.high for c in trigger[:-1])
    prev_low = min(c.low for c in history[-6:-1]) if len(history) >= 6 else min(c.low for c in trigger[:-1])
    bullish_sweep = last.low < prev_low and last.close > prev_low
    bearish_sweep = last.high > prev_high and last.close < prev_high

    prior_high = max(c.high for c in history[-21:-5]) if len(history) >= 21 else max(c.high for c in history[:-5] or trigger[:-1])
    prior_low = min(c.low for c in history[-21:-5]) if len(history) >= 21 else min(c.low for c in history[:-5] or trigger[:-1])
    volume_base = sum(c.volume for c in history[-10:-1]) / max(1, len(history[-10:-1]))
    volume_ratio = last.volume / volume_base if volume_base > 0 else 0.0
    breakout_up = last.close > prior_high and volume_ratio >= 1.15
    breakout_down = last.close < prior_low and volume_ratio >= 1.15
    # Failed breakout / reclaim: wick through old boundary, close back within.
    failed_break_up = last.high > prior_high and last.close <= prior_high
    failed_break_down = last.low < prior_low and last.close >= prior_low

    closes = [c.close for c in history[-6:]]
    higher_highs = all(history[-5+i+1].high >= history[-5+i].high for i in range(4))
    lower_lows = all(history[-5+i+1].low <= history[-5+i].low for i in range(4))
    higher_lows = all(history[-5+i+1].low >= history[-5+i].low for i in range(4))
    lower_highs = all(history[-5+i+1].high <= history[-5+i].high for i in range(4))

    return {
        "support": nearest_support, "resistance": nearest_resistance,
        "support_levels": supports[:5], "resistance_levels": resistances[:5],
        "support_rejection": support_rejection,
        "resistance_rejection": resistance_rejection,
        "bullish_liquidity_sweep": bullish_sweep,
        "bearish_liquidity_sweep": bearish_sweep,
        "breakout_up": breakout_up, "breakout_down": breakout_down,
        "failed_breakout_up": failed_break_up,
        "failed_breakout_down": failed_break_down,
        "higher_highs": higher_highs, "lower_lows": lower_lows,
        "higher_lows": higher_lows, "lower_highs": lower_highs,
        "volume_ratio": round(volume_ratio, 3),
        "atr_percent": round(atr_pct*100, 3),
        "distance_to_support_percent": round((price-nearest_support)/price*100, 3) if nearest_support else None,
        "distance_to_resistance_percent": round((nearest_resistance-price)/price*100, 3) if nearest_resistance else None,
        "average_range": avg_range,
    }


def evaluate_five_candle_method(asset: str, timeframe_minutes: int,
                                candles: Iterable[Any],
                                shared_intelligence: Optional[Dict[str, Any]] = None,
                                now: Optional[float] = None,
                                context_candles: Optional[Iterable[Any]] = None) -> Dict[str, Any]:
    """Five closed candles trigger; up to 100 historical candles map market structure.

    The five-candle window is always the last five closed BTC 15m candles.
    Shared brains can veto stale/unsafe conditions but cannot create or reverse
    this method's directional signal.
    """
    if str(asset).upper() != ASSET or int(timeframe_minutes) != TIMEFRAME_MINUTES:
        return {"status": "OUT_OF_SCOPE", "strategy": "KINGS_5_CANDLE"}
    now = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    try:
        trigger = _parse(candles)
        history = _parse(context_candles) if context_candles is not None else trigger
        if len(trigger) < 5:
            raise ValueError("At least five completed trigger candles are required")
        trigger = trigger[-5:]
        if context_candles is not None:
            history = history[-100:]
            if len(history) < MIN_CONTEXT_CANDLES:
                raise ValueError("At least 20 completed BTC 15m context candles are required to map support and resistance")
            if history[-5:] != trigger:
                # caller may supply the complete sequence only once; keep trigger
                # authoritative and replace any mismatched tail.
                history = history[:-5] + trigger
        else:
            history = trigger
        _validate(history, now)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        return {"status": "NO_CALL", "reason": str(exc), "strategy": "KINGS_5_CANDLE"}

    cs = trigger
    bodies = [c.close-c.open for c in cs]
    ranges = [max(c.high-c.low, 1e-12) for c in cs]
    directions = [1 if x > 0 else -1 if x < 0 else 0 for x in bodies]
    up = sum(x == 1 for x in directions)
    down = sum(x == -1 for x in directions)
    vol_avg = sum(c.volume for c in cs[:4]) / 4.0
    trigger_vol_ratio = cs[-1].volume / vol_avg if vol_avg > 0 else 0.0
    close_location = (cs[-1].close-cs[-1].low) / ranges[-1]
    body_strength = abs(bodies[-1]) / ranges[-1]
    market = _market_map(history, cs)

    bull_score = 0
    bear_score = 0
    reasons: list[str] = []
    if up >= 3 and cs[-1].close > cs[0].close: bull_score += 1; reasons.append("bullish five-candle pressure")
    if down >= 3 and cs[-1].close < cs[0].close: bear_score += 1; reasons.append("bearish five-candle pressure")
    if market["higher_highs"] and market["higher_lows"]: bull_score += 2; reasons.append("higher-high/higher-low structure")
    if market["lower_lows"] and market["lower_highs"]: bear_score += 2; reasons.append("lower-low/lower-high structure")
    if market["support_rejection"]: bull_score += 2; reasons.append("support rejection")
    if market["resistance_rejection"]: bear_score += 2; reasons.append("resistance rejection")
    if market["bullish_liquidity_sweep"]: bull_score += 2; reasons.append("bullish liquidity sweep and reclaim")
    if market["bearish_liquidity_sweep"]: bear_score += 2; reasons.append("bearish liquidity sweep and rejection")
    if market["breakout_up"]: bull_score += 2; reasons.append("volume-backed resistance breakout")
    if market["breakout_down"]: bear_score += 2; reasons.append("volume-backed support breakdown")
    if market["failed_breakout_up"]: bear_score += 1; reasons.append("failed upside breakout")
    if market["failed_breakout_down"]: bull_score += 1; reasons.append("failed downside breakdown")
    if trigger_vol_ratio >= 1.2: 
        if cs[-1].close > cs[-1].open: bull_score += 1
        elif cs[-1].close < cs[-1].open: bear_score += 1

    # A close into nearby opposing S/R is a hard WAIT unless a confirmed
    # breakout is already established; do not buy directly into resistance.
    near_resistance = market["distance_to_resistance_percent"] is not None and market["distance_to_resistance_percent"] < max(0.18, market["atr_percent"]*0.45)
    near_support = market["distance_to_support_percent"] is not None and market["distance_to_support_percent"] < max(0.18, market["atr_percent"]*0.45)

    if bull_score >= 3 and bull_score > bear_score and not (near_resistance and not market["breakout_up"]):
        side = "BUY"
    elif bear_score >= 3 and bear_score > bull_score and not (near_support and not market["breakout_down"]):
        side = "SELL"
    else:
        why = "Price is boxed near opposing support/resistance" if (near_resistance or near_support) else "Five-candle trigger and market-structure evidence are not aligned"
        return {"status": "NO_CALL", "reason": why, "strategy": "KINGS_5_CANDLE",
                "bull_score": bull_score, "bear_score": bear_score,
                "market_structure": market, "evidence": reasons}

    context = shared_intelligence if isinstance(shared_intelligence, dict) else {}
    # The other brains are consulted as independent risk reviewers, not voters.
    # A different directional opinion is recorded as dissent, never as an
    # automatic veto. Only an explicit, reasoned hard-veto blocks this strategy.
    reports = context.get("other_brain_reviews") or context.get("brain_reviews") or []
    if isinstance(reports, dict):
        reports = list(reports.values())
    consulted, dissent, vetoes = [], [], []
    for report in reports if isinstance(reports, list) else []:
        if not isinstance(report, dict):
            continue
        name = str(report.get("name") or report.get("brain") or "OTHER_BRAIN")
        review_side = str(report.get("side") or report.get("direction") or "").upper()
        consulted.append(name)
        if review_side in {"BUY", "SELL", "UP", "DOWN"}:
            normalized = "BUY" if review_side in {"BUY", "UP"} else "SELL"
            if normalized != side:
                dissent.append({"brain": name, "side": normalized,
                                "reason": str(report.get("reason") or "")[:240]})
        if report.get("hard_veto") is True or report.get("veto") is True:
            reason = str(report.get("veto_reason") or report.get("reason") or "").strip()
            if reason:
                vetoes.append({"brain": name, "reason": reason[:240]})
    review = {"consulted_brains": consulted, "dissent": dissent,
              "vetoes": vetoes, "decision_owner": "KINGS_5_CANDLE"}
    if context.get("feed_fresh") is False or context.get("liquidity_ok") is False:
        return {"status": "NO_CALL", "reason": "Safety veto: stale feed or poor liquidity",
                "strategy": "KINGS_5_CANDLE", "candidate_side": side,
                "brain_review": review, "market_structure": market}
    if context.get("event_risk") == "high":
        return {"status": "NO_CALL", "reason": "High event risk; wait for a cleaner setup",
                "strategy": "KINGS_5_CANDLE", "candidate_side": side,
                "brain_review": review, "market_structure": market}
    if vetoes:
        return {"status": "NO_CALL", "reason": "Explicit safety veto from consulted brain(s)",
                "strategy": "KINGS_5_CANDLE", "candidate_side": side,
                "brain_review": review, "market_structure": market}

    # Snipe needs a strong close and volume expansion plus a structural trigger.
    structural_trigger = market["support_rejection"] or market["resistance_rejection"] or market["bullish_liquidity_sweep"] or market["bearish_liquidity_sweep"] or market["breakout_up"] or market["breakout_down"]
    snipe = body_strength >= .72 and trigger_vol_ratio >= 1.5 and structural_trigger
    target_roi = .20
    entry = cs[-1].close
    stop = market["support"] if side == "BUY" else market["resistance"]
    if stop is None:
        stop = cs[-1].low if side == "BUY" else cs[-1].high
    if (side == "BUY" and stop >= entry) or (side == "SELL" and stop <= entry):
        return {"status": "NO_CALL", "reason": "No valid structural protective stop", "strategy": "KINGS_5_CANDLE", "market_structure": market}
    risk_pct = abs(entry-stop)/entry
    reward_multiple = target_roi/risk_pct if risk_pct else 0
    if reward_multiple < 1.5:
        return {"status": "NO_CALL", "reason": "Insufficient reward-to-risk after nearby support/resistance and stop placement", "strategy": "KINGS_5_CANDLE", "market_structure": market}
    return {
        "status": "CALL", "strategy": "KINGS_5_CANDLE", "asset": ASSET,
        "timeframe_minutes": TIMEFRAME_MINUTES, "signal_type": "SNIPE" if snipe else "SCALP",
        "action": side, "entry_price": entry, "protective_stop": stop,
        "target_roi": target_roi, "target_roi_range": [0.10, 0.60 if snipe else 0.30],
        "position_size_usd_range": [MIN_STAKE_USD, MAX_STAKE_USD],
        "volume_ratio": round(trigger_vol_ratio, 3), "body_strength": round(body_strength, 3),
        "bull_score": bull_score, "bear_score": bear_score,
        "market_structure": market, "evidence": reasons,
        "brain_review": review,
        "reward_to_risk": round(reward_multiple, 2),
        "explanation": "Five closed BTC 15m candles trigger the setup; swing support/resistance, rejections, sweeps, breakouts, retests and risk filters confirm or veto it.",
        "paper_only": True,
    }


def simulate_paper_exit(action: str, entry_price: float, exit_price: float,
                        stake_usd: float) -> Dict[str, float]:
    action = str(action).upper()
    entry, exit_, stake = float(entry_price), float(exit_price), float(stake_usd)
    if action not in {"BUY", "SELL"} or entry <= 0 or exit_ <= 0:
        raise ValueError("Invalid action or price")
    if not MIN_STAKE_USD <= stake <= MAX_STAKE_USD:
        raise ValueError("Paper stake must be between $10 and $50")
    roi = (exit_/entry-1.0) if action == "BUY" else (entry/exit_-1.0)
    pnl = stake * roi
    return {"stake_usd": stake, "entry_price": entry, "exit_price": exit_,
            "roi_percent": roi*100.0, "pnl_usd": pnl,
            "result": "WIN" if pnl > 0 else "LOSS" if pnl < 0 else "BREAKEVEN"}


def paper_trade_record(call: Dict[str, Any], stake_usd: float,
                       exit_price: Optional[float] = None) -> Dict[str, Any]:
    if call.get("status") != "CALL" or call.get("strategy") != "KINGS_5_CANDLE":
        raise ValueError("Only a valid King's 5 Candle call can be paper-traded")
    stake = float(stake_usd)
    if not MIN_STAKE_USD <= stake <= MAX_STAKE_USD:
        raise ValueError("Paper stake must be between $10 and $50")
    record = {"strategy": "KINGS_5_CANDLE", "asset": "BTC",
              "timeframe_minutes": 15, "action": call["action"],
              "stake_usd": stake, "entry_price": float(call["entry_price"]),
              "status": "OPEN", "opened_at": datetime.now(timezone.utc).isoformat(),
              "paper_only": True}
    if exit_price is not None:
        record.update(simulate_paper_exit(call["action"], call["entry_price"], exit_price, stake))
        record["status"] = "CLOSED"
    return record
