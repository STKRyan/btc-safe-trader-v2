"""Validated primitives for the isolated Kalshi paper-only scanner.

All prices are Decimal dollars as returned by Kalshi's *_dollars fields.
This module never sends order requests.
"""
from __future__ import annotations

import re
import sqlite3
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ASSET_PATTERNS = {
    "BTC": re.compile(r"\b(bitcoin|btc)\b", re.I),
    "ETH": re.compile(r"\b(ethereum|ether|eth)\b", re.I),
    "GOLD": re.compile(r"\b(gold|xau)\b", re.I),
}
DIRECTIONAL_PATTERNS = (
    re.compile(r"\b(above|higher than|greater than|at least|over|exceed)\b", re.I),
    re.compile(r"\b(below|lower than|less than|at most|under)\b", re.I),
)
PRICE_FIELDS = ("yes_bid_dollars", "yes_ask_dollars", "no_bid_dollars", "no_ask_dollars")


def decimal(value: Any, default: Decimal | None = None) -> Decimal | None:
    try:
        if value is None or value == "":
            return default
        result = Decimal(str(value))
        return result if result.is_finite() else default
    except (InvalidOperation, ValueError, TypeError):
        return default


def classify_asset(market: dict[str, Any]) -> str | None:
    """Classify only explicit asset mentions in title/subtitle, never rules alone."""
    title = " ".join(str(market.get(k) or "") for k in
                     ("title", "subtitle", "yes_sub_title", "no_sub_title"))
    matches = [asset for asset, pattern in ASSET_PATTERNS.items() if pattern.search(title)]
    return matches[0] if len(matches) == 1 else None


def yes_outcome_direction(market: dict[str, Any]) -> str | None:
    """Map YES to the underlying asset's threshold direction only when explicit."""
    title = " ".join(str(market.get(k) or "") for k in
                     ("title", "subtitle", "yes_sub_title"))
    if DIRECTIONAL_PATTERNS[0].search(title):
        return "UP"
    if DIRECTIONAL_PATTERNS[1].search(title):
        return "DOWN"
    return None


def contract_is_eligible(market: dict[str, Any]) -> tuple[bool, str]:
    """Fail closed: title must identify one asset and an explicit threshold direction."""
    if str(market.get("status") or "").lower() not in ("open", "active"):
        return False, "market is not active/open"
    asset = classify_asset(market)
    if asset is None:
        return False, "asset is ambiguous or absent"
    direction = yes_outcome_direction(market)
    if direction is None:
        return False, "YES settlement direction is ambiguous"
    rules = str(market.get("rules_primary") or "").strip()
    if len(rules) < 30:
        return False, "primary settlement rules are missing/too short"
    close = market.get("close_time") or market.get("expected_expiration_time")
    if not close:
        return False, "market close/expiration metadata missing"
    if not market.get("ticker"):
        return False, "market ticker missing"
    return True, "verified explicit threshold contract"


def make_quote(market: dict[str, Any]) -> dict[str, Decimal] | None:
    yes_bid = decimal(market.get("yes_bid_dollars"))
    yes_ask = decimal(market.get("yes_ask_dollars"))
    no_bid = decimal(market.get("no_bid_dollars"))
    no_ask = decimal(market.get("no_ask_dollars"))
    # In binary contracts, NO bid implies YES ask = 1 - NO bid, and vice versa.
    if yes_ask is None and no_bid is not None:
        yes_ask = Decimal(1) - no_bid
    if no_ask is None and yes_bid is not None:
        no_ask = Decimal(1) - yes_bid
    if yes_bid is None or yes_ask is None or no_bid is None or no_ask is None:
        return None
    if not (Decimal(0) <= yes_bid <= yes_ask <= Decimal(1)):
        return None
    if not (Decimal(0) <= no_bid <= no_ask <= Decimal(1)):
        return None
    return {
        "yes_bid": yes_bid, "yes_ask": yes_ask,
        "no_bid": no_bid, "no_ask": no_ask,
        "yes_mid": (yes_bid + yes_ask) / 2,
        "yes_spread": yes_ask - yes_bid,
        "no_spread": no_ask - no_bid,
    }


def choose_contract_side(yes_momentum_pct: float) -> str:
    """Direction of the Kalshi YES contract price, not a guaranteed asset forecast."""
    return "YES" if yes_momentum_pct > 0 else "NO"


def entry_exit_prices(quote: dict[str, Decimal], side: str) -> tuple[Decimal, Decimal]:
    if side == "YES":
        return quote["yes_ask"], quote["yes_bid"]
    if side == "NO":
        return quote["no_ask"], quote["no_bid"]
    raise ValueError("side must be YES or NO")


def signal_gate(*, quote: dict[str, Decimal] | None, momentum_pct: float | None,
                sample_age: float, minimum_momentum: float = 0.45,
                max_spread: Decimal = Decimal("0.04"),
                min_entry: Decimal = Decimal("0.08"),
                max_entry: Decimal = Decimal("0.92")) -> dict[str, Any]:
    """Conservative two-check gate; strength is heuristic, never a win probability."""
    if quote is None:
        return {"action": "WAIT", "reason": "incomplete or invalid quote"}
    if sample_age > 90:
        return {"action": "WAIT", "reason": "market sample stale"}
    if momentum_pct is None:
        return {"action": "WAIT", "reason": "building independent price history"}
    if abs(momentum_pct) < minimum_momentum:
        return {"action": "WAIT", "reason": "contract-price momentum below threshold"}
    side = choose_contract_side(momentum_pct)
    entry, exit_quote = entry_exit_prices(quote, side)
    spread = quote["yes_spread"] if side == "YES" else quote["no_spread"]
    if spread > max_spread:
        return {"action": "WAIT", "reason": "spread exceeds safety limit"}
    if not min_entry <= entry <= max_entry:
        return {"action": "WAIT", "reason": "entry contract price outside safety band"}
    if exit_quote <= 0 or entry <= exit_quote:
        # An ask must exceed bid; crossed/zero quotes fail closed.
        return {"action": "WAIT", "reason": "invalid executable bid/ask"}
    # Independent second check uses quote quality and momentum stability proxy.
    brain_agrees = abs(momentum_pct) >= minimum_momentum * 1.25 and spread <= max_spread * Decimal("0.75")
    if not brain_agrees:
        return {"action": "WAIT", "reason": "Second Brain veto: independent quote confirmation failed"}
    flip_risk = min(95.0, max(5.0, 52.0 - abs(momentum_pct) * 9 + float(spread) * 500))
    strength = min(90.0, 50.0 + abs(momentum_pct) * 10 - float(spread) * 200)
    kind = "SCALP" if abs(momentum_pct) < 1.0 else "SNIPE"
    return {
        "action": f"{kind} {'UP' if side == 'YES' else 'DOWN'} · BUY {side}", "side": side, "entry": entry,
        "exit_quote": exit_quote, "momentum_pct": momentum_pct,
        "signal_strength": round(strength, 1), "hold_strength": round(100-flip_risk, 1),
        "flip_risk": round(flip_risk, 1),
        "target_pct": 0.03 if kind == "SCALP" else 0.06,
        "stop_pct": 0.025, "max_hold_seconds": 90 if kind == "SCALP" else 240,
        "reason": "momentum + spread + independent confirmation passed",
    }


def init_ledger(db_path: str | Path) -> None:
    with sqlite3.connect(db_path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS price_samples(
          ticker TEXT NOT NULL, ts REAL NOT NULL, yes_mid TEXT NOT NULL,
          PRIMARY KEY(ticker,ts));
        CREATE INDEX IF NOT EXISTS idx_price_samples_recent ON price_samples(ticker,ts);
        CREATE TABLE IF NOT EXISTS initial_calls(
          ticker TEXT PRIMARY KEY, asset TEXT NOT NULL, side TEXT NOT NULL,
          entry TEXT NOT NULL, created_at REAL NOT NULL, settlement_result TEXT);
        CREATE TABLE IF NOT EXISTS paper_positions(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL, asset TEXT NOT NULL, side TEXT NOT NULL,
          entry TEXT NOT NULL, opened_at REAL NOT NULL, qty INTEGER NOT NULL DEFAULT 1,
          status TEXT NOT NULL DEFAULT 'OPEN', exit_price TEXT, closed_at REAL,
          pnl_pct REAL, exit_reason TEXT, strategy TEXT, target_pct REAL, stop_pct REAL, max_hold_seconds INTEGER);
        CREATE TABLE IF NOT EXISTS paper_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL, asset TEXT NOT NULL,
          event_type TEXT NOT NULL, side TEXT, price TEXT, pnl_pct REAL,
          ts REAL NOT NULL, detail TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS card_state(
          ticker TEXT PRIMARY KEY, message_id TEXT, payload_hash TEXT,
          updated_at REAL NOT NULL, last_action TEXT);
        CREATE TABLE IF NOT EXISTS snipe_observations(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL, asset TEXT NOT NULL,
          side TEXT NOT NULL, momentum_pct REAL, price TEXT, primary_side TEXT,
          agrees INTEGER NOT NULL DEFAULT 0, is_flip INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL, qualified INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_snipe_asset_ts ON snipe_observations(asset,ts);
        CREATE TABLE IF NOT EXISTS snipe_asset_stats(
          asset TEXT PRIMARY KEY, yes_reads INTEGER NOT NULL DEFAULT 0,
          no_reads INTEGER NOT NULL DEFAULT 0, flips INTEGER NOT NULL DEFAULT 0);
        """)
        # Upgrade prior isolated versions without deleting paper history.
        snipe_columns = {row[1] for row in db.execute("PRAGMA table_info(snipe_observations)")}
        if "is_flip" not in snipe_columns:
            db.execute("ALTER TABLE snipe_observations ADD COLUMN is_flip INTEGER NOT NULL DEFAULT 0")
        if "outcome" not in snipe_columns:
            db.execute("ALTER TABLE snipe_observations ADD COLUMN outcome TEXT")
        if "resolved_at" not in snipe_columns:
            db.execute("ALTER TABLE snipe_observations ADD COLUMN resolved_at REAL")
        if "qualified" not in snipe_columns:
            db.execute("ALTER TABLE snipe_observations ADD COLUMN qualified INTEGER NOT NULL DEFAULT 0")
        db.execute(
            "INSERT OR IGNORE INTO snipe_asset_stats(asset,yes_reads,no_reads,flips) "
            "SELECT asset, SUM(CASE WHEN side='YES' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN side='NO' THEN 1 ELSE 0 END), SUM(is_flip) "
            "FROM snipe_observations GROUP BY asset"
        )
        existing = {row[1] for row in db.execute("PRAGMA table_info(paper_positions)")}
        if "id" not in existing:
            db.execute("ALTER TABLE paper_positions RENAME TO paper_positions_legacy")
            db.execute("""CREATE TABLE paper_positions(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT NOT NULL, asset TEXT NOT NULL,
                side TEXT NOT NULL, entry TEXT NOT NULL, opened_at REAL NOT NULL,
                qty INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'OPEN',
                exit_price TEXT, closed_at REAL, pnl_pct REAL, exit_reason TEXT,
                strategy TEXT, target_pct REAL, stop_pct REAL, max_hold_seconds INTEGER)""")
            oldcols = {row[1] for row in db.execute("PRAGMA table_info(paper_positions_legacy)")}
            cols = ["ticker","asset","side","entry","opened_at","qty","status","exit_price","closed_at","pnl_pct","exit_reason"]
            copycols = [col for col in cols if col in oldcols]
            if copycols:
                names = ",".join(copycols)
                db.execute(f"INSERT INTO paper_positions({names}) SELECT {names} FROM paper_positions_legacy")
            db.execute("DROP TABLE paper_positions_legacy")
            existing = {row[1] for row in db.execute("PRAGMA table_info(paper_positions)")}
        for name, declaration in (("strategy", "TEXT"), ("target_pct", "REAL"),
                                  ("stop_pct", "REAL"), ("max_hold_seconds", "INTEGER")):
            if name not in existing:
                db.execute(f"ALTER TABLE paper_positions ADD COLUMN {name} {declaration}")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_paper_position_per_ticker ON paper_positions(ticker) WHERE status='OPEN'")
        db.commit()


def record_sample(db_path: str | Path, ticker: str, yes_mid: Decimal,
                  now: float | None = None, lookback: int = 30) -> tuple[float | None, float]:
    now = now or time.time()
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT OR REPLACE INTO price_samples VALUES(?,?,?)",
                   (ticker, now, str(yes_mid)))
        db.execute("DELETE FROM price_samples WHERE ticker=? AND ts<?", (ticker, now-3600))
        row = db.execute("SELECT yes_mid,ts FROM price_samples WHERE ticker=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                         (ticker, now-lookback)).fetchone()
        db.commit()
    if not row or decimal(row[0]) in (None, Decimal(0)):
        return None, 0.0
    age = now - row[1]
    return float((yes_mid-decimal(row[0]))/decimal(row[0])*100), age


def gold_snipe_decision(momentum: dict[str, float | None],
                         quote: dict[str, Decimal],
                         primary_side: str | None = None,
                         threshold_pct: float = 0.10) -> dict[str, Any]:
    """Selective BTC-Live-inspired Gold Snipe gate using Kalshi contract history only.

    Three independent horizons must agree. This is a setup score, not a win probability.
    """
    thresholds = {"5s": threshold_pct * 0.5, "15s": threshold_pct, "30s": threshold_pct * 1.5}
    votes = {}
    for horizon, threshold in thresholds.items():
        value = momentum.get(horizon)
        votes[horizon] = ("YES" if value is not None and value >= threshold else
                          "NO" if value is not None and value <= -threshold else None)
    yes_votes = sum(side == "YES" for side in votes.values())
    no_votes = sum(side == "NO" for side in votes.values())
    side = "YES" if yes_votes > no_votes else ("NO" if no_votes > yes_votes else None)
    vote_count = max(yes_votes, no_votes)
    reasons = []
    if any(momentum.get(h) is None for h in ("5s", "15s", "30s")):
        reasons.append("building fresh 5s/15s/30s contract history")
    if side is None or vote_count < 2:
        reasons.append("timeframes do not agree")
    elif vote_count < 3:
        reasons.append("needs all 3 timeframes to confirm")
    short_side = votes.get("5s")
    if side and short_side and short_side != side:
        reasons.append("fast momentum is reversing")
    if side and primary_side in ("YES", "NO") and primary_side != side:
        reasons.append("primary call disagrees")
    if side:
        bid = quote.get("yes_bid" if side == "YES" else "no_bid")
        ask = quote.get("yes_ask" if side == "YES" else "no_ask")
        spread = quote.get("yes_spread" if side == "YES" else "no_spread")
    else:
        bid = ask = spread = None
    if bid is None or ask is None or spread is None:
        reasons.append("executable Kalshi bid/ask unavailable")
    elif not (Decimal("0.08") <= ask <= Decimal("0.92") and Decimal("0") < bid <= ask <= Decimal("1")):
        reasons.append("contract price outside safe entry band")
    elif spread > Decimal("0.03"):
        reasons.append("Kalshi spread too wide")
    long_move = momentum.get("30s")
    spread_penalty = min(15.0, float(spread or Decimal("0")) * 150.0)
    confidence = 0.0
    if side:
        # A live setup-strength meter, not a probability of winning.
        # 60+ means a directional setup is visible; a paper entry still
        # requires all three horizons and every execution/safety check.
        confidence = min(95.0, max(0.0, 36.0 + 8.0 * vote_count
            + min(18.0, abs(long_move or 0.0) * 18.0)
            + (5.0 if primary_side == side else 0.0) - spread_penalty))
    eligible = bool(side and confidence >= 60.0 and vote_count == 3 and short_side == side
        and not (primary_side in ("YES", "NO") and primary_side != side)
        and bid is not None and ask is not None and spread is not None
        and Decimal("0.08") <= ask <= Decimal("0.92")
        and Decimal("0") < bid <= ask <= Decimal("1")
        and spread <= Decimal("0.03")
        and all(momentum.get(h) is not None for h in ("5s", "15s", "30s")))
    if confidence < 60.0:
        status = "NOT THERE YET · below 60 setup score"
    elif eligible:
        status = "🔥 NASTY SNIPE · 3/3 CONFIRMED"
    elif side:
        status = "👀 WATCH " + ("UP" if side == "YES" else "DOWN") + " · " + (reasons[0] if reasons else "needs full confirmation")
    else:
        status = "WAIT · " + (reasons[0] if reasons else "no confirmed direction")
    return {
        "side": side or "WAIT", "strength": round(confidence, 1),
        "confidence": round(confidence, 1), "momentum_pct": long_move,
        "horizons": momentum, "votes": vote_count, "vote_sides": votes,
        "agrees": bool(side and primary_side == side),
        "entry_eligible": eligible, "status": status, "reasons": reasons,
    }


def _legacy_snipe_read(db_path: str | Path, ticker: str, asset: str,
               quote: dict[str, Decimal], primary_side: str | None,
               now: float | None = None, lookback_seconds: int = 5,
               threshold_pct: float = 0.10) -> dict[str, Any]:
    """Original secondary Snipe retained unchanged for BTC and ETH."""
    now = time.time() if now is None else now
    with sqlite3.connect(db_path) as db:
        row = db.execute(
            "SELECT yes_mid,ts FROM price_samples WHERE ticker=? AND ts<=? ORDER BY ts DESC LIMIT 1",
            (ticker, now-lookback_seconds),
        ).fetchone()
    if not row or now-row[1] > 25:
        result = {"side": "WAIT", "strength": 0.0, "momentum_pct": None,
                  "agrees": False, "status": "BUILDING SHORT-TERM HISTORY"}
    else:
        previous = decimal(row[0])
        current = quote.get("yes_mid")
        momentum = float((current-previous)/previous*100) if previous and previous > 0 and current is not None else 0.0
        side = "YES" if momentum >= threshold_pct else ("NO" if momentum <= -threshold_pct else "WAIT")
        spread = quote.get("yes_spread", Decimal("1"))
        strength = min(90.0, round(50.0 + abs(momentum)*18.0 - float(spread)*100.0, 1))
        agrees = bool(side in ("YES", "NO") and primary_side == side)
        status = "AGREES WITH PRIMARY" if agrees else ("DISAGREES · SECONDARY ONLY" if side in ("YES","NO") else "NO FAST EDGE")
        result = {"side": side, "strength": strength, "momentum_pct": momentum,
                  "agrees": agrees, "status": status}
    with sqlite3.connect(db_path) as db:
        pending = db.execute(
            "SELECT id,side,price,(SELECT yes_mid FROM price_samples p "
            " WHERE p.ticker=s.ticker AND p.ts>=s.ts+30 ORDER BY p.ts ASC LIMIT 1) "
            "FROM snipe_observations s WHERE s.ticker=? AND s.outcome IS NULL "
            "AND s.side IN ('YES','NO') AND s.ts<=?",
            (ticker, now-30),
        ).fetchall()
        for obs_id, predicted_side, start_price, future_price in pending:
            start_value, future_value = decimal(start_price), decimal(future_price)
            if start_value is None or future_value is None:
                continue
            outcome = "WIN" if ((predicted_side == "YES" and future_value > start_value) or
                                (predicted_side == "NO" and future_value < start_value)) else (
                      "LOSS" if future_value != start_value else "BE")
            db.execute("UPDATE snipe_observations SET outcome=?,resolved_at=? WHERE id=? AND outcome IS NULL",
                       (outcome, now, obs_id))
        last = db.execute(
            "SELECT side,ts FROM snipe_observations WHERE ticker=? ORDER BY ts DESC LIMIT 1",
            (ticker,),
        ).fetchone()
        is_flip = bool(last and last[0] in ("YES", "NO") and result["side"] in ("YES", "NO") and last[0] != result["side"])
        if result["side"] in ("YES","NO") and (not last or last[0] != result["side"] or now-last[1] >= 30):
            db.execute(
                "INSERT INTO snipe_observations(ticker,asset,side,momentum_pct,price,primary_side,agrees,is_flip,ts) VALUES(?,?,?,?,?,?,?,?,?)",
                (ticker, asset, result["side"], result["momentum_pct"],
                 str(quote.get("yes_mid")) if quote.get("yes_mid") is not None else None,
                 primary_side, int(result["agrees"]), int(is_flip), now),
            )
            db.execute(
                "INSERT INTO snipe_asset_stats(asset,yes_reads,no_reads,flips) VALUES(?,?,?,?) "
                "ON CONFLICT(asset) DO UPDATE SET yes_reads=yes_reads+excluded.yes_reads, "
                "no_reads=no_reads+excluded.no_reads, flips=flips+excluded.flips",
                (asset, int(result["side"] == "YES"), int(result["side"] == "NO"), int(is_flip)),
            )
        db.commit()
    return result


def gold_snipe_read(db_path: str | Path, ticker: str, quote: dict[str, Decimal],
                    primary_side: str | None, now: float | None = None,
                    threshold_pct: float = 0.10) -> dict[str, Any]:
    """Gold-only selective Snipe, based on Kalshi YES/NO contract prices."""
    now = time.time() if now is None else now
    momentum = {}
    max_ages = {"5s": 14.0, "15s": 28.0, "30s": 48.0}
    with sqlite3.connect(db_path) as db:
        for horizon in (5, 15, 30):
            row = db.execute(
                "SELECT yes_mid,ts FROM price_samples WHERE ticker=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                (ticker, now-horizon),
            ).fetchone()
            key = f"{horizon}s"
            if not row or now-float(row[1]) > max_ages[key]:
                momentum[key] = None
            else:
                previous = decimal(row[0])
                current = quote.get("yes_mid")
                momentum[key] = (float((current-previous)/previous*100)
                                 if previous and previous > 0 and current is not None else None)
    result = gold_snipe_decision(momentum, quote, primary_side, threshold_pct)
    result["asset"] = "GOLD"
    with sqlite3.connect(db_path) as db:
        pending = db.execute(
            "SELECT id,side,price,(SELECT yes_mid FROM price_samples p "
            " WHERE p.ticker=s.ticker AND p.ts>=s.ts+30 ORDER BY p.ts ASC LIMIT 1) "
            "FROM snipe_observations s WHERE s.ticker=? AND s.asset='GOLD' "
            "AND s.qualified=1 AND s.outcome IS NULL AND s.ts<=?",
            (ticker, now-30),
        ).fetchall()
        for obs_id, predicted_side, start_price, future_price in pending:
            start_value, future_value = decimal(start_price), decimal(future_price)
            if start_value is None or future_value is None:
                continue
            outcome = "WIN" if ((predicted_side == "YES" and future_value > start_value) or
                                (predicted_side == "NO" and future_value < start_value)) else (
                      "LOSS" if future_value != start_value else "BE")
            db.execute("UPDATE snipe_observations SET outcome=?,resolved_at=? WHERE id=? AND outcome IS NULL",
                       (outcome, now, obs_id))
        last = db.execute(
            "SELECT side,ts FROM snipe_observations WHERE ticker=? AND asset='GOLD' ORDER BY ts DESC LIMIT 1",
            (ticker,),
        ).fetchone()
        side = result.get("side")
        is_flip = bool(last and last[0] in ("YES", "NO") and side in ("YES", "NO") and last[0] != side)
        if result["entry_eligible"] and (not last or last[0] != side or now-float(last[1]) >= 30):
            db.execute(
                "INSERT INTO snipe_observations(ticker,asset,side,momentum_pct,price,primary_side,agrees,is_flip,ts,qualified) "
                "VALUES(?,?,?,?,?,?,?,?,?,1)",
                (ticker, "GOLD", side, result["momentum_pct"], str(quote.get("yes_mid")),
                 primary_side, int(result["agrees"]), int(is_flip), now),
            )
            db.execute(
                "INSERT INTO snipe_asset_stats(asset,yes_reads,no_reads,flips) VALUES('GOLD',?,?,?) "
                "ON CONFLICT(asset) DO UPDATE SET yes_reads=yes_reads+excluded.yes_reads, "
                "no_reads=no_reads+excluded.no_reads, flips=flips+excluded.flips",
                (int(side == "YES"), int(side == "NO"), int(is_flip)),
            )
        db.commit()
    return result


def snipe_read(db_path: str | Path, ticker: str, asset: str,
               quote: dict[str, Decimal], primary_side: str | None,
               now: float | None = None, lookback_seconds: int = 5,
               threshold_pct: float = 0.10) -> dict[str, Any]:
    if asset == "GOLD":
        return gold_snipe_read(db_path, ticker, quote, primary_side, now, threshold_pct)
    return _legacy_snipe_read(db_path, ticker, asset, quote, primary_side,
                              now, lookback_seconds, threshold_pct)


def open_paper_trade(db_path: str | Path, ticker: str, asset: str,
                     signal: dict[str, Any], now: float | None = None) -> bool:
    if signal.get("side") not in ("YES", "NO") or signal.get("entry") is None:
        return False
    now = now or time.time()
    entry = decimal(signal["entry"])
    with sqlite3.connect(db_path) as db:
        existing = db.execute("SELECT status FROM paper_positions WHERE ticker=? ORDER BY opened_at DESC LIMIT 1", (ticker,)).fetchone()
        if existing and existing[0] == "OPEN":
            return False
        db.execute("""INSERT INTO paper_positions
                   (ticker,asset,side,entry,opened_at,qty,status,strategy,target_pct,stop_pct,max_hold_seconds)
                   VALUES(?,?,?,?,?,1,'OPEN',?,?,?,?)""",
                   (ticker, asset, signal["side"], str(entry), now,
                    signal.get("action", "SCALP").split()[0],
                    float(signal.get("target_pct", 0.03))*100,
                    float(signal.get("stop_pct", 0.025))*100,
                    int(signal.get("max_hold_seconds", 90))))
        db.execute("INSERT OR IGNORE INTO initial_calls(ticker,asset,side,entry,created_at) VALUES(?,?,?,?,?)",
                   (ticker, asset, signal["side"], str(entry), now))
        db.execute("INSERT INTO paper_events(ticker,asset,event_type,side,price,ts,detail) VALUES(?,?,?,?,?,?,?)",
                   (ticker, asset, "ENTRY", signal["side"], str(entry), now, signal.get("action","")))
        db.commit()
    return True


def close_paper_trade(db_path: str | Path, ticker: str, exit_price: Decimal,
                      reason: str, now: float | None = None) -> dict[str, Any] | None:
    now = now or time.time()
    with sqlite3.connect(db_path) as db:
        row = db.execute("SELECT asset,side,entry,opened_at,status FROM paper_positions WHERE ticker=? AND status='OPEN' ORDER BY opened_at DESC LIMIT 1",
                         (ticker,)).fetchone()
        if not row or row[4] != "OPEN":
            return None
        entry = decimal(row[2])
        # One contract: percentage return on paid premium, sell at executable bid.
        pnl = float((exit_price-entry)/entry*100) if entry and entry > 0 else 0.0
        db.execute("UPDATE paper_positions SET status='CLOSED',exit_price=?,closed_at=?,pnl_pct=?,exit_reason=? WHERE ticker=? AND status='OPEN'",
                   (str(exit_price), now, pnl, reason, ticker))
        db.execute("INSERT INTO paper_events(ticker,asset,event_type,side,price,pnl_pct,ts,detail) VALUES(?,?,?,?,?,?,?,?)",
                   (ticker,row[0],"EXIT",row[1],str(exit_price),pnl,now,reason))
        db.commit()
    return {"ticker": ticker, "asset": row[0], "side": row[1], "entry": entry,
            "exit": exit_price, "pnl_pct": pnl, "reason": reason}


def record_settlement(db_path: str | Path, ticker: str, result: str) -> bool:
    """Record official market result once; never overwrite an existing result."""
    result = result.upper()
    if result not in ("YES", "NO", "VOID"):
        return False
    with sqlite3.connect(db_path) as db:
        row = db.execute("SELECT side,settlement_result FROM initial_calls WHERE ticker=?", (ticker,)).fetchone()
        if not row or row[1] is not None:
            return False
        outcome = "VOID" if result == "VOID" else ("WIN" if row[0] == result else "LOSS")
        db.execute("UPDATE initial_calls SET settlement_result=? WHERE ticker=?", (outcome,ticker))
        db.execute("INSERT INTO paper_events(ticker,asset,event_type,side,ts,detail) SELECT ticker,asset,'SETTLEMENT',side,?,? FROM initial_calls WHERE ticker=?",
                   (time.time(), outcome, ticker))
        db.commit()
    return True


def _streaks(results: list[str]) -> tuple[int, int]:
    current = 0
    for result in reversed(results):
        if result not in ("WIN", "LOSS"):
            continue
        if current == 0:
            current = 1 if result == "WIN" else -1
        elif (current > 0 and result == "WIN") or (current < 0 and result == "LOSS"):
            current += 1 if current > 0 else -1
        else:
            break
    best = run = 0
    for result in results:
        run = run + 1 if result == "WIN" else 0
        best = max(best, run)
    return current, best


def stats(db_path: str | Path, include_snipe: bool = False) -> dict[str, Any]:
    with sqlite3.connect(db_path) as db:
        calls = db.execute("SELECT asset,settlement_result,created_at,ticker FROM initial_calls WHERE settlement_result IN ('WIN','LOSS') ORDER BY created_at,ticker").fetchall()
        trades = db.execute("SELECT asset,pnl_pct,closed_at,ticker,strategy FROM paper_positions WHERE status='CLOSED' AND pnl_pct IS NOT NULL ORDER BY closed_at,id").fetchall()
        flips = db.execute("SELECT COUNT(*) FROM paper_events WHERE event_type='FLIP'").fetchone()[0]
        snipe_summary = {}
        snipe_results = []
        if include_snipe:
            for asset_name, yes_count, no_count, flip_count in db.execute(
                "SELECT asset,yes_reads,no_reads,flips FROM snipe_asset_stats"
            ).fetchall():
                snipe_summary[asset_name] = (int(yes_count or 0), int(no_count or 0), int(flip_count or 0))
            snipe_results = db.execute(
                "SELECT asset,outcome,ts,ticker FROM snipe_observations "
                "WHERE outcome IN ('WIN','LOSS') AND (asset!='GOLD' OR qualified=1) ORDER BY ts,ticker,id"
            ).fetchall()
    call_results = [r[1] for r in calls]
    wins = call_results.count("WIN")
    losses = call_results.count("LOSS")
    current, best = _streaks(call_results)
    managed_results = ["WIN" if r[1] > 0 else ("LOSS" if r[1] < 0 else "BE") for r in trades]
    managed_current, managed_best = _streaks(managed_results)
    snipe_outcomes = [r[1] for r in snipe_results]
    snipe_current, snipe_best = _streaks(snipe_outcomes)
    snipe_wins, snipe_losses = snipe_outcomes.count("WIN"), snipe_outcomes.count("LOSS")
    pnl = [r[1] for r in trades]
    by_contract = {}
    for ticker in sorted({r[3] for r in calls}):
        contract_results = [r[1] for r in calls if r[3] == ticker]
        contract_wins = contract_results.count("WIN")
        by_contract[ticker] = {"settled_calls": len(contract_results),
                               "wins": contract_wins, "losses": contract_results.count("LOSS"),
                               "win_rate_pct": round(100*contract_wins/len(contract_results),1) if contract_results else None}
    by_strategy = {}
    for strategy in sorted({r[4] or "UNKNOWN" for r in trades}):
        strategy_pnl = [r[1] for r in trades if (r[4] or "UNKNOWN") == strategy]
        strategy_wins = sum(1 for value in strategy_pnl if value > 0)
        strategy_losses = sum(1 for value in strategy_pnl if value < 0)
        by_strategy[strategy] = {"closed_trades": len(strategy_pnl), "wins": strategy_wins,
                                 "losses": strategy_losses,
                                 "avg_pnl_pct": round(sum(strategy_pnl)/len(strategy_pnl),2) if strategy_pnl else None}
    by_asset = {}
    for asset in ("BTC", "ETH", "GOLD"):
        asset_calls = [r[1] for r in calls if r[0] == asset]
        asset_trades = [r[1] for r in trades if r[0] == asset]
        asset_current, asset_best = _streaks(asset_calls)
        snipe_yes, snipe_no, snipe_flips = snipe_summary.get(asset, (0, 0, 0))
        asset_managed_results = ["WIN" if r[1] > 0 else ("LOSS" if r[1] < 0 else "BE")
                                 for r in trades if r[0] == asset]
        asset_managed_wins = asset_managed_results.count("WIN")
        asset_managed_losses = asset_managed_results.count("LOSS")
        asset_managed_current, asset_managed_best = _streaks(asset_managed_results)
        asset_snipe_results = [r[1] for r in snipe_results if r[0] == asset]
        asset_snipe_current, asset_snipe_best = _streaks(asset_snipe_results)
        by_asset[asset] = {
            "settled_calls": len(asset_calls), "wins": asset_calls.count("WIN"),
            "losses": asset_calls.count("LOSS"),
            "win_rate_pct": round(100*asset_calls.count("WIN")/len(asset_calls),1) if asset_calls else None,
            "current_initial_streak": asset_current, "best_initial_win_streak": asset_best,
            "managed_closed_trades": len(asset_trades),
            "managed_wins": asset_managed_wins, "managed_losses": asset_managed_losses,
            "managed_win_rate_pct": round(100*asset_managed_wins/(asset_managed_wins+asset_managed_losses),1) if asset_managed_wins+asset_managed_losses else None,
            "managed_current_streak": asset_managed_current, "managed_best_win_streak": asset_managed_best,
            "managed_avg_pnl_pct": round(sum(asset_trades)/len(asset_trades),2) if asset_trades else None,
            "snipe_yes_reads": snipe_yes, "snipe_no_reads": snipe_no,
            "snipe_flips": snipe_flips,
            "snipe_wins": asset_snipe_results.count("WIN"), "snipe_losses": asset_snipe_results.count("LOSS"),
            "snipe_win_rate_pct": round(100*asset_snipe_results.count("WIN")/len(asset_snipe_results),1) if asset_snipe_results else None,
            "snipe_current_streak": asset_snipe_current, "snipe_best_win_streak": asset_snipe_best,
        }
    return {
        "settled_calls": len(calls), "wins": wins, "losses": losses,
        "win_rate_pct": round(100*wins/len(calls),1) if calls else None,
        "current_initial_streak": current, "best_initial_win_streak": best,
        "managed_closed_trades": len(pnl),
        "managed_avg_pnl_pct": round(sum(pnl)/len(pnl),2) if pnl else None,
        "managed_wins": sum(1 for value in pnl if value > 0),
        "managed_losses": sum(1 for value in pnl if value < 0),
        "managed_break_even": sum(1 for value in pnl if value == 0),
        "managed_win_rate_pct": round(100*sum(1 for value in pnl if value > 0)/sum(1 for value in pnl if value != 0),1) if any(value != 0 for value in pnl) else None,
        "current_managed_streak": managed_current, "best_managed_win_streak": managed_best,
        "snipe_scored": len(snipe_outcomes), "snipe_wins": snipe_wins, "snipe_losses": snipe_losses,
        "snipe_win_rate_pct": round(100*snipe_wins/len(snipe_outcomes),1) if snipe_outcomes else None,
        "current_snipe_streak": snipe_current, "best_snipe_win_streak": snipe_best,
        "win_rate_goal_pct": 79, "flip_events": flips, "by_asset": by_asset, "by_contract": by_contract, "by_strategy": by_strategy,
    }


def record_flip(db_path: str | Path, ticker: str, asset: str, old_side: str,
                new_side: str, price: Decimal, detail: str = "") -> None:
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO paper_events(ticker,asset,event_type,side,price,ts,detail) VALUES(?,?,?,?,?,?,?)",
                   (ticker, asset, "FLIP", new_side, str(price), time.time(),
                    f"{old_side}->{new_side} {detail}".strip()))
        db.commit()
