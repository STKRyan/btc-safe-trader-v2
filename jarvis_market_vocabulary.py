"""Explainable crypto-market vocabulary for Jarvis.

This is a deterministic, versioned glossary and evidence annotator. It does not
turn trader slang into a directional signal and never treats a vocabulary match
as proof that an event occurred. Structured live evidence is preferred.
"""
from __future__ import annotations

import re

VOCABULARY_VERSION = "2026-12-12.1"

_TERMS = {
    "liquidity_sweep": (("liquidity sweep", "sweep of liquidity", "stop hunt"), "Price trades beyond a visible liquidity area, then may reclaim or reject it. Confirm with actual high/low and close data; the phrase alone is not proof.", "CONTEXT"),
    "liquidity_grab": (("liquidity grab",), "A trader label for a move into resting orders; verify the level breach and response.", "CONTEXT"),
    "stop_run": (("stop run", "stops run"), "A move through likely stop locations; distinguish a true break from a reclaim.", "CONTEXT"),
    "sweep_reclaim": (("sweep reclaim", "swept and reclaimed"), "Price crosses a prior extreme and closes back through it; requires candle-level confirmation.", "POTENTIAL_REVERSAL"),
    "sweep_rejection": (("sweep rejection", "swept and rejected"), "Price crosses a prior extreme but closes back inside; requires candle-level confirmation.", "POTENTIAL_REVERSAL"),
    "bull_trap": (("bull trap", "bullish trap"), "An apparent upside breakout that fails and returns below the breakout area.", "RISK"),
    "bear_trap": (("bear trap", "bearish trap"), "An apparent downside breakdown that fails and reclaims the breakdown area.", "RISK"),
    "breakout": (("breakout", "break out"), "Price moves above a defined resistance or range boundary; look for close, volume, and retest.", "STRUCTURE"),
    "breakdown": (("breakdown", "break down"), "Price moves below defined support or range boundary; look for close, volume, and retest.", "STRUCTURE"),
    "retest": (("retest", "backtest"), "Price revisits a broken level; acceptance or rejection helps assess whether the break holds.", "STRUCTURE"),
    "support": (("support", "demand zone"), "An area where buying previously appeared; it is a zone, not a guaranteed floor.", "LEVEL"),
    "resistance": (("resistance", "supply zone"), "An area where selling previously appeared; it is a zone, not a guaranteed ceiling.", "LEVEL"),
    "higher_high": (("higher high", "hh"), "A swing high above the prior swing high; pair with higher lows to assess an uptrend.", "STRUCTURE"),
    "higher_low": (("higher low", "hl"), "A swing low above the prior swing low; can indicate buyers defending higher prices.", "STRUCTURE"),
    "lower_high": (("lower high", "lh"), "A swing high below the prior swing high; can indicate weakening upside.", "STRUCTURE"),
    "lower_low": (("lower low", "ll"), "A swing low below the prior swing low; can indicate a downtrend.", "STRUCTURE"),
    "market_structure_shift": (("market structure shift", "mss"), "A break in recent swing structure; confirm with completed candles and timeframe context.", "STRUCTURE"),
    "change_of_character": (("change of character", "choch"), "A possible early shift in swing behavior; not confirmation by itself.", "STRUCTURE"),
    "order_block": (("order block", "ob"), "A chart-defined candle/zone traders watch for a reaction; definitions vary, so record the exact rule used.", "LEVEL"),
    "fair_value_gap": (("fair value gap", "fvg", "imbalance gap"), "A three-candle price inefficiency; price may revisit it, but revisit is not guaranteed.", "LEVEL"),
    "mitigation": (("mitigation",), "A return into a previously marked zone; specify which zone and whether it held.", "STRUCTURE"),
    "breaker_block": (("breaker block", "breaker"), "A failed prior order-block zone that may act in the opposite role; context-dependent.", "LEVEL"),
    "whale_flow": (("whale", "whale activity", "large holder"), "Large participant activity; require observable trade-size or flow evidence, never infer a whale from candle shape alone.", "FLOW"),
    "absorption": (("absorption", "absorbed"), "Aggressive buying or selling meets passive liquidity without much price progress; needs trade and book evidence.", "FLOW"),
    "iceberg_order": (("iceberg", "iceberg order"), "A large hidden order inferred from repeated replenishment; inference only unless venue exposes it.", "FLOW"),
    "bid_wall": (("bid wall", "buy wall"), "Concentrated displayed bids; can be cancelled or spoofed, so monitor persistence and executions.", "FLOW"),
    "ask_wall": (("ask wall", "sell wall"), "Concentrated displayed asks; can be cancelled or spoofed, so monitor persistence and executions.", "FLOW"),
    "spoofing": (("spoof", "spoofing"), "Displayed liquidity that may be cancelled before execution; do not label manipulation without evidence.", "RISK"),
    "order_book_imbalance": (("order book imbalance", "book imbalance", "bid ask imbalance"), "Difference between bid and ask depth under a stated depth window; compare venues and freshness.", "FLOW"),
    "delta": (("delta", "buy sell delta", "net taker flow"), "Aggressive buy volume minus aggressive sell volume over a defined interval.", "FLOW"),
    "cvd": (("cvd", "cumulative volume delta"), "Running cumulative buy/sell volume delta; divergences need consistent venue and interval data.", "FLOW"),
    "open_interest": (("open interest", "oi"), "Outstanding derivatives contracts; rising or falling OI must be interpreted with price and funding.", "DERIVATIVES"),
    "funding_rate": (("funding rate", "funding"), "Periodic derivatives payment between long and short sides; extreme values can signal crowded positioning.", "DERIVATIVES"),
    "basis": (("basis", "basis trade"), "Difference between spot and derivatives price; compare like-for-like instruments and expiry.", "DERIVATIVES"),
    "liquidation_cascade": (("liquidation cascade", "liquidation cluster"), "Forced position closures can accelerate movement; verify with liquidation data, not price alone.", "RISK"),
    "long_squeeze": (("long squeeze",), "Rapid downside move that forces leveraged longs to close; requires liquidation/positioning evidence.", "RISK"),
    "short_squeeze": (("short squeeze",), "Rapid upside move that forces leveraged shorts to close; requires liquidation/positioning evidence.", "RISK"),
    "funding_flip": (("funding flip",), "Funding changes sign; check exchange, instrument, and sampling time.", "DERIVATIVES"),
    "rsi_divergence": (("rsi divergence", "relative strength divergence"), "Price and RSI swing direction disagree; divergence can persist and is not an entry trigger alone.", "INDICATOR"),
    "macd_cross": (("macd cross", "macd crossover"), "MACD line crosses its signal line; lagging momentum evidence, best paired with structure.", "INDICATOR"),
    "ema_cross": (("ema cross", "moving average cross"), "Exponential moving averages cross; specify periods and candle timeframe.", "INDICATOR"),
    "vwap_reclaim": (("vwap reclaim", "reclaim vwap"), "Price moves back above VWAP after trading below; confirm sustained acceptance.", "INDICATOR"),
    "volatility_expansion": (("volatility expansion", "vol expansion"), "Range or realized volatility increases; can raise opportunity and stop risk together.", "VOLATILITY"),
    "atr": (("atr", "average true range"), "Average true range estimates movement size, not direction.", "INDICATOR"),
    "compression": (("compression", "volatility squeeze", "range squeeze"), "A narrowing range/volatility phase; breakout direction is unknown until confirmed.", "VOLATILITY"),
    "wick_rejection": (("wick rejection", "long upper wick", "long lower wick"), "A wick shows rejected prices within a candle; identify which side and wait for close confirmation.", "CANDLE"),
    "engulfing": (("engulfing", "bullish engulfing", "bearish engulfing"), "A candle body engulfs a prior body under a chosen definition; context and close matter.", "CANDLE"),
    "doji": (("doji",), "Open and close are near each other; indicates indecision, not automatic reversal.", "CANDLE"),
    "three_black_crows": (("three black crows", "black crows"), "Three consecutive bearish candles under common pattern rules; verify body and placement.", "CANDLE"),
    "three_white_soldiers": (("three white soldiers", "white soldiers"), "Three consecutive bullish candles under common pattern rules; verify body and placement.", "CANDLE"),
    "inside_bar": (("inside bar", "inside candle"), "A candle stays within the prior candle range; often signals compression.", "CANDLE"),
    "outside_bar": (("outside bar", "outside candle"), "A candle exceeds both prior high and low; can signal expansion or volatility.", "CANDLE"),
    "fakeout": (("fakeout", "false breakout", "failed breakout"), "A breakout that fails to hold; define the invalidation level and close rule.", "RISK"),
    "rug_pull": (("rug pull", "rug"), "A severe liquidity/market integrity risk label; verify venue, token, liquidity removal, and source reliability.", "RISK"),
    "slippage": (("slippage",), "Difference between expected and executable price; include it in paper/live result estimates.", "EXECUTION"),
    "spread": (("spread", "bid ask spread"), "Difference between best ask and best bid; wide spreads can erase small-target setups.", "EXECUTION"),
    "liquidity": (("liquidity", "thin book", "thin liquidity"), "Available executable depth; visible depth may change and is not guaranteed.", "EXECUTION"),
    "risk_reward": (("risk reward", "r:r", "rr ratio"), "Potential reward divided by defined risk; use realistic fees, spread, and slippage.", "RISK"),
    "stop_loss": (("stop loss", "stop-loss", "invalidation"), "Predefined exit/invalidation level; do not widen it just to avoid recording a loss.", "RISK"),
    "take_profit": (("take profit", "take-profit", "target"), "Predefined profit exit; evaluate whether target is reachable before nearby opposing liquidity.", "EXECUTION"),
    "flip": (("flip", "reversal call"), "A directional change; require new evidence and record the original call separately.", "DECISION"),
    "chop": (("chop", "choppy market", "whipsaw"), "Back-and-forth movement with weak directional follow-through; often favors waiting.", "REGIME"),
    "range_bound": (("range bound", "sideways market", "consolidation"), "Price oscillates between boundaries; avoid assuming a breakout before confirmation.", "REGIME"),
    "trend": (("trend", "trending market"), "Directional sequence of swings; identify timeframe and swing rules.", "REGIME"),
    "mean_reversion": (("mean reversion", "revert to mean"), "Move back toward a reference average; works differently in trends and ranges.", "REGIME"),
    "break_even": (("break even", "breakeven"), "Exit around entry after costs; gross flat is not necessarily net flat.", "EXECUTION"),
}

def _contains(text: str, phrase: str) -> bool:
    pattern = r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])"
    return re.search(pattern, text) is not None

def annotate_market_language(evidence: dict) -> dict:
    """Return terms actually present or confirmed by structured evidence.

    Text mentions are marked as mentions only. Numeric/chart-derived facts are
    separately represented as observed concepts, avoiding hallucinated events.
    """
    evidence = evidence if isinstance(evidence, dict) else {}
    text_parts = []
    research = evidence.get("web_research") or {}
    for article in (research.get("articles") or [])[:12]:
        if isinstance(article, dict):
            text_parts.append(str(article.get("title") or "")[:300])
            text_parts.append(str(article.get("summary") or "")[:500])
    discord = evidence.get("discord_intelligence") or {}
    for item in (discord.get("items") or [])[:12]:
        if isinstance(item, dict):
            text_parts.append(str(item.get("content") or item.get("text") or item.get("title") or "")[:500])
        elif isinstance(item, str):
            text_parts.append(item[:500])
    text_blob = " ".join(text_parts).lower()

    mentioned = []
    for key, (phrases, explanation, category) in _TERMS.items():
        if any(_contains(text_blob, phrase) for phrase in phrases):
            mentioned.append({
                "term": key, "category": category, "status": "MENTIONED_NOT_VERIFIED",
                "explanation": explanation,
            })

    observed = []
    flow = evidence.get("binance_flow") or {}
    chart = evidence.get("chart") or {}
    structure = str(flow.get("market_structure") or "").upper()
    structure_map = {"HH_HL": "higher_high_higher_low", "LH_LL": "lower_high_lower_low"}
    if structure in structure_map:
        observed.append({"term": structure_map[structure], "status": "OBSERVED_IN_STRUCTURED_FEED",
                         "detail": "Market swing structure classification from completed candles."})
    sweep = str(chart.get("sweep") or "").upper()
    if sweep in ("LOW_SWEEP_RECLAIM", "HIGH_SWEEP_REJECT"):
        observed.append({"term": "liquidity_sweep", "status": "OBSERVED_IN_STRUCTURED_FEED",
                         "detail": sweep})
    checks = chart.get("checks") or {}
    for field, label in (("rsi", "rsi_momentum"), ("macd", "macd_momentum"),
                         ("vwap", "vwap_position")):
        value = checks.get(field)
        if value in ("UP", "DOWN"):
            observed.append({"term": label, "status": "OBSERVED_IN_STRUCTURED_FEED",
                             "detail": str(value)})
    return {
        "version": VOCABULARY_VERSION,
        "glossary_size": len(_TERMS),
        "mentioned_terms": mentioned[:40],
        "observed_concepts": observed,
        "guardrail": "Mentions are unverified context; only fresh structured feed evidence may affect a trading decision.",
    }
