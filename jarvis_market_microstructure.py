"""Conservative public-market microstructure features for Jarvis.

Large prints are classified by size relative to the observed tape, not by
wallet identity. Book concentration is a spoof-risk warning, never a trade
direction by itself.
"""
from __future__ import annotations

from statistics import median


def analyze_large_trades(trades, *, min_samples=20):
    notionals = []
    for row in trades or []:
        try:
            price = float(row.get("p") or row.get("price") or 0)
            quantity = float(row.get("q") or row.get("qty") or 0)
            if price <= 0 or quantity <= 0:
                continue
            # Binance aggTrades: m=True means buyer was maker, so sell aggressor.
            seller_aggressor = bool(row.get("m", row.get("isBuyerMaker", False)))
            notionals.append((price * quantity, seller_aggressor))
        except (TypeError, ValueError, AttributeError):
            continue
    if len(notionals) < min_samples:
        return {"available": False, "reason": "Insufficient trade tape for large-print analysis",
                "large_print_count": 0, "direction": None}
    sizes = [value for value, _ in notionals]
    typical = median(sizes)
    threshold = max(typical * 8.0, sorted(sizes)[int((len(sizes)-1)*0.90)])
    large = [(value, seller) for value, seller in notionals if value >= threshold]
    buy_usd = sum(value for value, seller in large if not seller)
    sell_usd = sum(value for value, seller in large if seller)
    total = buy_usd + sell_usd
    direction = None
    if len(large) >= 3 and total > 0:
        imbalance = (buy_usd - sell_usd) / total
        if imbalance >= 0.25:
            direction = "UP"
        elif imbalance <= -0.25:
            direction = "DOWN"
    return {
        "available": True,
        "large_print_count": len(large),
        "large_print_threshold_usd": round(threshold, 2),
        "large_buy_notional_usd": round(buy_usd, 2),
        "large_sell_notional_usd": round(sell_usd, 2),
        "large_print_imbalance": round((buy_usd-sell_usd)/total, 4) if total else 0.0,
        "direction": direction,
        "identity_verified": False,
        "reason": "Large-print activity is contextual evidence, not proof of a whale identity",
    }


def analyze_book_concentration(levels, *, side):
    parsed = []
    for level in levels or []:
        try:
            price, quantity = float(level[0]), float(level[1])
            if price > 0 and quantity > 0:
                parsed.append((price, price * quantity))
        except (TypeError, ValueError, IndexError):
            continue
    total = sum(notional for _, notional in parsed)
    if len(parsed) < 3 or total <= 0:
        return {"available": False, "concentration": None, "potential_wall": False}
    largest = max(notional for _, notional in parsed)
    concentration = largest / total
    return {
        "available": True,
        "side": side,
        "concentration": round(concentration, 4),
        "potential_wall": concentration >= 0.35,
        "persistence_verified": False,
        "reason": "Single-snapshot concentration only; persistence is unverified",
    }


def combine_microstructure(large_prints, bid_book, ask_book):
    """Only confirm large-print direction when independent book pressure agrees."""
    buy_wall = bool(bid_book.get("potential_wall"))
    sell_wall = bool(ask_book.get("potential_wall"))
    direction = large_prints.get("direction")
    book_support = (
        direction == "UP" and buy_wall and not sell_wall
    ) or (
        direction == "DOWN" and sell_wall and not buy_wall
    )
    return {
        "large_prints": large_prints,
        "bid_concentration": bid_book,
        "ask_concentration": ask_book,
        "large_print_book_confirmed": bool(direction and book_support),
        "directional_signal": direction if book_support else None,
        "spoof_risk_warning": buy_wall and sell_wall,
    }
