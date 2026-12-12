"""King's 5 Candle Method: isolated BTC 15-minute paper-trading strategy.

This module is deliberately asset/timeframe scoped. It consumes five CLOSED
BTC 15m candles plus optional timestamped shared intelligence. Other brains
may contribute context, but cannot supply a direction or override the five
candle pattern. No exchange orders are ever submitted.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

ASSET = "BTC"
TIMEFRAME_MINUTES = 15
MIN_STAKE_USD = 10.0
MAX_STAKE_USD = 50.0
STANDARD_TARGET_ROI = (0.10, 0.30)
SNIPE_MAX_TARGET_ROI = 0.60
MAX_CANDLE_AGE_SECONDS = 15 * 60 * 2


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
                       float(value.get("closed_at", value.get("timestamp", 0))))
        # Binance kline shape: [open_time, open, high, low, close, volume, close_time]
        return cls(float(value[1]), float(value[2]), float(value[3]),
                   float(value[4]), float(value[5]), float(value[6]) / 1000.0)


def _valid_candles(raw: Iterable[Any], now: float) -> list[Candle]:
    candles = [Candle.from_value(x) for x in raw]
    if len(candles) != 5:
        raise ValueError("Exactly five completed BTC 15-minute candles are required")
    if any(min(c.open, c.high, c.low, c.close) <= 0 or c.high < max(c.open, c.close)
           or c.low > min(c.open, c.close) or c.volume < 0 for c in candles):
        raise ValueError("Invalid OHLCV candle")
    if any(c.closed_at <= 0 or c.closed_at > now or now-c.closed_at > MAX_CANDLE_AGE_SECONDS
           for c in candles):
        raise ValueError("Five-candle input is stale, incomplete, or future-dated")
    if any(candles[i].closed_at >= candles[i+1].closed_at for i in range(4)):
        raise ValueError("Candles must be in chronological order")
    return candles


def evaluate_five_candle_method(asset: str, timeframe_minutes: int,
                                candles: Iterable[Any],
                                shared_intelligence: Optional[Dict[str, Any]] = None,
                                now: Optional[float] = None) -> Dict[str, Any]:
    """Return a five-candle-only decision; abstain when evidence is incomplete.

    Shared intelligence is context/veto only (freshness, liquidity, event risk).
    It cannot create or reverse the direction selected by the five candles.
    """
    if str(asset).upper() != ASSET or int(timeframe_minutes) != TIMEFRAME_MINUTES:
        return {"status": "OUT_OF_SCOPE", "strategy": "KINGS_5_CANDLE"}
    now = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    try:
        cs = _valid_candles(candles, now)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        return {"status": "NO_CALL", "reason": str(exc), "strategy": "KINGS_5_CANDLE"}

    bodies = [c.close-c.open for c in cs]
    ranges = [max(c.high-c.low, 1e-12) for c in cs]
    directions = [1 if x > 0 else -1 if x < 0 else 0 for x in bodies]
    up = sum(x == 1 for x in directions)
    down = sum(x == -1 for x in directions)
    vol_avg = sum(c.volume for c in cs[:4]) / 4.0
    vol_ratio = cs[-1].volume / vol_avg if vol_avg > 0 else 0.0
    close_location = (cs[-1].close-cs[-1].low) / ranges[-1]
    body_strength = abs(bodies[-1]) / ranges[-1]
    higher_highs = all(cs[i+1].high >= cs[i].high for i in range(4))
    lower_lows = all(cs[i+1].low <= cs[i].low for i in range(4))
    bullish = up >= 4 and cs[-1].close > cs[0].close and close_location >= .70
    bearish = down >= 4 and cs[-1].close < cs[0].close and close_location <= .30
    if bullish and higher_highs:
        side = "BUY"
    elif bearish and lower_lows:
        side = "SELL"
    else:
        return {"status": "NO_CALL", "reason": "Five-candle structure lacks aligned direction",
                "strategy": "KINGS_5_CANDLE", "up_candles": up, "down_candles": down}

    context = shared_intelligence if isinstance(shared_intelligence, dict) else {}
    # Other brains can veto stale/dislocated conditions, never create a trade.
    if context.get("feed_fresh") is False or context.get("liquidity_ok") is False:
        return {"status": "NO_CALL", "reason": "Shared intelligence veto: stale feed or poor liquidity",
                "strategy": "KINGS_5_CANDLE", "candidate_side": side}
    if context.get("event_risk") == "high":
        return {"status": "NO_CALL", "reason": "High event risk; wait for a clean five-candle setup",
                "strategy": "KINGS_5_CANDLE", "candidate_side": side}

    # These are target returns on the paper position, not win probabilities.
    snipe = body_strength >= .78 and vol_ratio >= 1.5
    target_roi = min(SNIPE_MAX_TARGET_ROI, .60) if snipe else .20
    entry = cs[-1].close
    stop = cs[-1].low if side == "BUY" else cs[-1].high
    if (side == "BUY" and stop >= entry) or (side == "SELL" and stop <= entry):
        return {"status": "NO_CALL", "reason": "No valid protective stop distance",
                "strategy": "KINGS_5_CANDLE"}
    return {
        "status": "CALL", "strategy": "KINGS_5_CANDLE", "asset": ASSET,
        "timeframe_minutes": TIMEFRAME_MINUTES, "signal_type": "SNIPE" if snipe else "SCALP",
        "action": side, "entry_price": entry, "protective_stop": stop,
        "target_roi": target_roi, "target_roi_range": [0.10, 0.60 if snipe else 0.30],
        "position_size_usd_range": [MIN_STAKE_USD, MAX_STAKE_USD],
        "volume_ratio": round(vol_ratio, 3), "body_strength": round(body_strength, 3),
        "up_candles": up, "down_candles": down,
        "explanation": "Direction comes only from five closed BTC 15m candles; shared brains are context/veto only.",
        "paper_only": True,
    }


def simulate_paper_exit(action: str, entry_price: float, exit_price: float,
                        stake_usd: float) -> Dict[str, float]:
    """Calculate hypothetical P&L only. No broker or exchange execution."""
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
    """Create a paper-trade record; an open trade has no fabricated P&L."""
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
        record.update(simulate_paper_exit(call["action"], call["entry_price"],
                                          exit_price, stake))
        record["status"] = "CLOSED"
    return record
