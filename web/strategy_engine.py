"""Independent, evidence-gated market strategies and persistent outcome tracking.

Signals are informational paper plans only. The engine never places orders.
"""
from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

ASSETS = {"BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE"}
SYMBOL_TO_ASSET = {f"{asset}USDT": asset for asset in ASSETS}
STRATEGIES = {
    "SCALP": {"horizon": "1–5 min", "target_pct": 0.45, "stop_pct": 0.25, "threshold": 68, "window": 5, "max_hold_seconds": 300},
    "SNIPE": {"horizon": "1–3 min", "target_pct": 0.75, "stop_pct": 0.40, "threshold": 72, "window": 8, "max_hold_seconds": 180},
    "FLIP": {"horizon": "3–15 min", "target_pct": 0.90, "stop_pct": 0.50, "threshold": 72, "window": 12, "max_hold_seconds": 900},
}


def _num(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _pct(value):
    return round(float(value), 3)


class IndependentStrategyEngine:
    def __init__(self, timeframe=5, profile="QUICK"):
        self.timeframe = 15 if int(timeframe) == 15 else 5
        self.profile = "RISK_HOLD" if str(profile).upper() in ("RISK_HOLD", "HOLD", "RISK") else "QUICK"
        self.table = f"jarvis_strategy_trades_{self.timeframe}m" if self.profile == "QUICK" else f"jarvis_strategy_trades_{self.timeframe}m_risk_hold"
        self.specs = {name: dict(spec) for name, spec in STRATEGIES.items()}
        if self.profile == "RISK_HOLD":
            for spec in self.specs.values():
                spec["target_pct"] *= 1.9
                spec["stop_pct"] *= 1.35
                spec["threshold"] += 3
                spec["max_hold_seconds"] *= 3
        if self.timeframe == 15:
            for spec in self.specs.values():
                spec["target_pct"] *= 1.5
                spec["stop_pct"] *= 1.5
                spec["max_hold_seconds"] *= 3
        self.prices = defaultdict(lambda: deque(maxlen=600))
        self.books = {}
        self.active = {}
        self.last_emit = {}
        self.stats_cache = {}
        self.cooldowns = {}
        self.last_exits = {}
        self.lock = threading.RLock()
        self.loaded = False
        self.db_url = os.getenv("DATABASE_URL", "").strip()
        self.schema_ready = False

    def _connect(self):
        import psycopg
        return psycopg.connect(self.db_url, connect_timeout=3)

    def _ensure_db(self):
        if not self.db_url:
            return False
        if self.schema_ready:
            return True
        with self._connect() as conn:
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {self.table} (
                  id BIGSERIAL PRIMARY KEY,
                  asset TEXT NOT NULL,
                  strategy TEXT NOT NULL,
                  direction TEXT NOT NULL,
                  entry_price DOUBLE PRECISION NOT NULL,
                  target_price DOUBLE PRECISION NOT NULL,
                  stop_price DOUBLE PRECISION NOT NULL,
                  entry_score INTEGER NOT NULL,
                  status TEXT NOT NULL DEFAULT 'OPEN',
                  outcome TEXT,
                  realized_pct DOUBLE PRECISION,
                  opened_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                  closed_at TIMESTAMPTZ
                )
            """)
            conn.execute(f"""
                CREATE INDEX IF NOT EXISTS {self.table}_lookup_idx
                ON {self.table}(asset,strategy,closed_at DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS jarvis_strategy_engine_scoreboard_resets (
                    strategy TEXT PRIMARY KEY,
                    reset_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                INSERT INTO jarvis_strategy_engine_scoreboard_resets(strategy)
                VALUES ('SCALP'),('SNIPE'),('FLIP')
                ON CONFLICT(strategy) DO NOTHING
            """)
            conn.commit()
        self.schema_ready = True
        return True

    def _load_open(self):
        if self.loaded:
            return
        self.loaded = True
        if not self.db_url:
            return
        try:
            self._ensure_db()
            with self._connect() as conn:
                rows = conn.execute(f"""
                    SELECT id,asset,strategy,direction,entry_price,target_price,stop_price,entry_score,extract(epoch from opened_at)
                    FROM {self.table} WHERE status='OPEN'
                """).fetchall()
            for row in rows:
                self.active[(row[1], row[2])] = {
                    "id": row[0], "asset": row[1], "strategy": row[2], "direction": row[3],
                    "entry": float(row[4]), "target": float(row[5]), "stop": float(row[6]),
                    "score": int(row[7]), "opened_at": float(row[8])
                }
        except Exception:
            self.loaded = False

    def _stats(self, asset, strategy):
        cache_key = (asset, strategy)
        cached = self.stats_cache.get(cache_key)
        if cached and time.time() - cached[0] < 20:
            return dict(cached[1])
        empty = {"wins": 0, "losses": 0, "win_rate": 0.0, "current_streak": 0,
                 "best_streak": 0, "completed": 0, "flips": 0}
        if not self.db_url:
            return empty
        try:
            self._ensure_db()
            with self._connect() as conn:
                rows = conn.execute(f"""
                    SELECT t.outcome FROM {self.table} t
                    LEFT JOIN jarvis_strategy_engine_scoreboard_resets r
                      ON r.strategy=t.strategy
                    WHERE t.asset=%s AND t.strategy=%s AND t.status='CLOSED'
                      AND (r.reset_at IS NULL OR t.closed_at >= r.reset_at)
                    ORDER BY t.closed_at DESC LIMIT 500
                """, (asset, strategy)).fetchall()
            outcomes = [r[0] for r in rows if r[0] in ("WIN", "LOSS", "FLIP")]
            wins = sum(x == "WIN" for x in outcomes)
            losses = sum(x == "LOSS" for x in outcomes)
            decisive = wins + losses
            current = 0
            if outcomes and outcomes[0] == "WIN":
                for result in outcomes:
                    if result != "WIN":
                        break
                    current += 1
            best = run = 0
            for result in reversed(outcomes):
                run = run + 1 if result == "WIN" else 0
                best = max(best, run)
            result = {"wins": wins, "losses": losses,
                      "win_rate": round(wins / decisive * 100, 1) if decisive else 0.0,
                      "current_streak": current, "best_streak": best,
                      "completed": len(outcomes), "flips": sum(x == "FLIP" for x in outcomes)}
            self.stats_cache[cache_key] = (time.time(), result)
            return dict(result)
        except Exception:
            return empty

    def _open_trade(self, asset, strategy, direction, entry, target, stop, score):
        key = (asset, strategy)
        if key in self.active:
            return True
        # Keep qualified paper signals running even if persistent storage is unavailable.
        # In that case, clearly mark the lifecycle as session-only; never claim it is saved.
        row_id = None
        persisted = False
        if self.db_url:
            try:
                self._ensure_db()
                with self._connect() as conn:
                    row = conn.execute(f"""
                        INSERT INTO {self.table}
                        (asset,strategy,direction,entry_price,target_price,stop_price,entry_score)
                        VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id
                    """, (asset, strategy, direction, entry, target, stop, score)).fetchone()
                    row_id = row[0]
                    conn.commit()
                persisted = True
            except Exception:
                persisted = False
        self.active[key] = {"id": row_id, "asset": asset, "strategy": strategy,
                            "direction": direction, "entry": entry, "target": target,
                            "stop": stop, "score": score, "opened_at": time.time(),
                            "persisted": persisted}
        return True

    def _close_trade(self, key, price, outcome):
        trade = self.active.pop(key, None)
        self.stats_cache.pop(key, None)
        if not trade:
            return
        sign = 1 if trade["direction"] == "UP" else -1
        realized = (price / trade["entry"] - 1) * 100 * sign
        self.cooldowns[key] = time.time() + 20
        self.last_exits[key] = {"outcome": outcome, "exit_price": price, "realized_pct": round(realized, 3), "closed_at": time.time()}
        if trade["id"] is not None and self.db_url:
            try:
                with self._connect() as conn:
                    conn.execute(f"""
                        UPDATE {self.table}
                        SET status='CLOSED',outcome=%s,realized_pct=%s,closed_at=now()
                        WHERE id=%s AND status='OPEN'
                    """, (outcome, realized, trade["id"]))
                    conn.commit()
            except Exception:
                # Keep the in-memory close; database failures never fabricate a recorded win.
                pass

    def update(self, event):
        kind = str(event.get("type") or "")
        symbol = str(event.get("symbol") or "").upper()
        asset = SYMBOL_TO_ASSET.get(symbol)
        if not asset or kind not in ("spot_trade", "spot_book"):
            return None
        # Specialist columns are BTC-only by product design. Initial market
        # intelligence remains multi-asset; SCALP/SNIPE/FLIP run only on the
        # dedicated BTC 5m and 15m engines.
        if asset != "BTC":
            return None
        now = _num(event.get("received_ts"), time.time())
        price = _num(event.get("price"))
        with self.lock:
            self._load_open()
            if kind == "spot_book":
                bids, asks = event.get("bids") or [], event.get("asks") or []
                def depth(levels):
                    total = 0.0
                    for level in levels[:5]:
                        try:
                            p, q = (_num(level[0]), _num(level[1])) if isinstance(level, (list, tuple)) else (_num(level.get("price")), _num(level.get("size")))
                            if p and q and p > 0 and q > 0:
                                total += p * q
                        except Exception:
                            continue
                    return total
                bid_usd, ask_usd = depth(bids), depth(asks)
                best_bid = _num(bids[0][0] if bids and isinstance(bids[0], (list, tuple)) else (bids[0].get("price") if bids else None))
                best_ask = _num(asks[0][0] if asks and isinstance(asks[0], (list, tuple)) else (asks[0].get("price") if asks else None))
                spread_bps = ((best_ask - best_bid) / ((best_ask + best_bid) / 2) * 10000) if best_bid and best_ask and best_ask >= best_bid else None
                self.books[asset] = {"at": now, "imbalance": (bid_usd - ask_usd) / max(1.0, bid_usd + ask_usd),
                                     "bid_usd": bid_usd, "ask_usd": ask_usd, "spread_bps": spread_bps}
                price = price or ((_num(event.get("bid")) or 0) + (_num(event.get("ask")) or 0)) / 2 or None
            if not price or price <= 0:
                return None
            history = self.prices[asset]
            if not history or now > history[-1][0]:
                history.append((now, price))
            else:
                history.append((now + 0.000001, price))
            # Resolve previously opened paper plans before evaluating a new one.
            for key, trade in list(self.active.items()):
                if key[0] != asset:
                    continue
                direction = trade["direction"]
                target_hit = price >= trade["target"] if direction == "UP" else price <= trade["target"]
                stop_hit = price <= trade["stop"] if direction == "UP" else price >= trade["stop"]
                if target_hit:
                    self._close_trade(key, trade["target"], "WIN")
                elif stop_hit:
                    self._close_trade(key, trade["stop"], "LOSS")
                elif now - trade.get("opened_at", now) >= self.specs[key[1]]["max_hold_seconds"]:
                    signed_return = (price / trade["entry"] - 1) * (1 if direction == "UP" else -1)
                    self._close_trade(key, price, "WIN" if signed_return > 0.0002 else ("FLIP" if abs(signed_return) <= 0.0002 else "LOSS"))
            if len(history) < 8 or now - history[0][0] < 15:
                return None
            def move(seconds):
                cutoff = now - seconds
                prior_price = next((value for stamp, value in reversed(history) if stamp <= cutoff), None)
                if not prior_price or prior_price <= 0:
                    return 0.0
                return (price / prior_price - 1) * 100
            # Use elapsed time, not an arbitrary number of exchange ticks.
            short, medium, long = (move(5), move(15), move(60)) if self.timeframe == 5 else (move(15), move(60), move(180))
            book = self.books.get(asset, {})
            book_fresh = 0 <= now - book.get("at", 0) <= 8
            imbalance = book.get("imbalance", 0.0) if book_fresh else 0.0
            spread = _num(book.get("spread_bps")) if book_fresh else None
            data_fresh = 0 <= time.time() - now <= 15
            if not data_fresh:
                return None
            def clamp(x):
                return max(0, min(100, round(x)))
            def evidence_scale(x):
                # Keep a visible 1–99 evidence range; this is not a win-probability forecast.
                return max(1, min(99, round(x)))
            # Scores are evidence meters, never win-probability estimates.
            flow_pct = _num((event.get("flow_60s") or {}).get("net_flow_pct"), 0.0)
            scores = {
                "SCALP": clamp(50 + short * 95 + imbalance * 18 + flow_pct * 0.12),
                "SNIPE": clamp(48 + abs(short - medium) * 65 + max(0, abs(imbalance) - 0.10) * 35 + abs(flow_pct) * 0.08),
                "FLIP": clamp(48 + max(0, -short * medium) * 110 + max(0, abs(imbalance) - 0.12) * 28),
                "HOLD": clamp(50 + long * 28 + medium * 22 + (8 if short * medium > 0 else -8) + flow_pct * 0.08),
            }
            directional_bias = short * 140 + medium * 85 + long * 45 + imbalance * 20 + flow_pct * 0.08
            up_evidence = evidence_scale(50 + directional_bias)
            down_evidence = evidence_scale(50 - directional_bias)
            plans = []
            for strategy, base_spec in self.specs.items():
                spec = dict(base_spec)
                score = evidence_scale(scores[strategy])
                performance = self._stats(asset, strategy)
                # Learn conservatively from this asset + strategy's settled paper results.
                # Underperforming strategies must earn stronger evidence before opening
                # another plan; never lower the bar just to create more activity.
                required_score = spec["threshold"]
                if performance["completed"] >= 20 and performance["win_rate"] is not None:
                    if performance["win_rate"] < 45:
                        required_score += 8
                    elif performance["win_rate"] < 52:
                        required_score += 5
                    elif performance["win_rate"] < 58:
                        required_score += 2
                required_score = min(90, required_score)
                direction = "UP" if (short + medium + long + imbalance * 0.15) >= 0 else "DOWN"
                if strategy == "SNIPE" and short * medium < 0:
                    direction = "UP" if short > 0 else "DOWN"
                if strategy == "FLIP" and short * medium < 0:
                    direction = "UP" if short > 0 else "DOWN"
                active = self.active.get((asset, strategy))
                key = (asset, strategy)
                cooldown_active = time.time() < self.cooldowns.get(key, 0)
                book_aligned = book_fresh and (imbalance >= 0.08 if direction == "UP" else imbalance <= -0.08)
                spread_ok = spread is not None and spread <= 18.0
                if not active and not cooldown_active and score >= required_score and book_aligned and spread_ok:
                    entry = price
                    sign = 1 if direction == "UP" else -1
                    target = entry * (1 + sign * spec["target_pct"] / 100)
                    stop = entry * (1 - sign * spec["stop_pct"] / 100)
                    self._open_trade(asset, strategy, direction, entry, target, stop, score)
                    active = self.active.get((asset, strategy))
                if active:
                    direction = active["direction"]
                    entry, target, stop = active["entry"], active["target"], active["stop"]
                    profit = (price / entry - 1) * 100 * (1 if direction == "UP" else -1)
                    target_progress = clamp(max(0.0, profit / max(0.01, spec["target_pct"]) * 100))
                    direction_sign = 1 if direction == "UP" else -1
                    adverse_short = max(0.0, -direction_sign * short)
                    adverse_medium = max(0.0, -direction_sign * medium)
                    adverse_book = max(0.0, -direction_sign * imbalance) if book_fresh else 0.0
                    adverse_flow = max(0.0, -direction_sign * flow_pct)
                    stop_pressure = clamp(max(0.0, -profit / max(0.01, spec["stop_pct"]) * 100))
                    sell_score = clamp(
                        8 + target_progress * 0.45
                        + min(25, adverse_short * 180)
                        + min(20, adverse_medium * 100)
                        + min(20, adverse_book * 20)
                        + min(15, adverse_flow * 0.15)
                        + stop_pressure * 0.35
                    )
                    # Hold is its own continuation-evidence meter, not simply 100 minus flip risk.
                    hold_score = clamp(
                        50 + direction_sign * short * 140
                        + direction_sign * medium * 85
                        + direction_sign * long * 45
                        + direction_sign * imbalance * 20
                        + direction_sign * flow_pct * 0.08
                    )
                    action = ("SELL / EXIT" if sell_score >= 75 else
                              "PROTECT PROFIT" if sell_score >= 55 else
                              "HOLD" if hold_score >= 60 else "WATCH RISK")
                    safe_exit_price = price if sell_score >= 55 and profit > 0 else target
                    safe_exit_action = ("EXIT NOW · REVERSAL / EXIT PRESSURE" if sell_score >= 75 and profit > 0 else
                                        "PROTECT PROFIT NOW" if sell_score >= 55 and profit > 0 else
                                        "HOLD TOWARD TARGET")
                    safe_exit_roi_pct = round((safe_exit_price / entry - 1) * 100 * direction_sign, 3)
                    status = "OPEN PAPER PLAN"
                else:
                    entry = target = stop = None
                    profit = None
                    safe_exit_price = None
                    safe_exit_action = "WAIT FOR CONFIRMED ENTRY"
                    safe_exit_roi_pct = None
                    action = ("COOLDOWN AFTER EXIT" if cooldown_active else
                          "WATCH · EVIDENCE BUILDING" if score < required_score else
                          "SETUP FORMING · WAIT FOR FRESH ORDER BOOK" if not book_fresh else
                          "WATCH · SPREAD TOO WIDE" if not spread_ok else
                          "WATCH · WAIT FOR DIRECTIONAL DEPTH")
                    sell_score = 0
                    hold_score = 0
                    target_progress = 0
                    status = "WATCHING"
                # No unsupported entry/target/stop values are exposed for a blocked setup.
                plans.append({
                    "strategy": strategy, "horizon": spec["horizon"], "direction": direction,
                    "evidence_pct": score, "call_confidence_pct": score, "buy_in_pct": score,
                    "up_evidence_pct": up_evidence, "down_evidence_pct": down_evidence,
                    "entry_price": entry, "target_price": target, "stop_price": stop,
                    "expected_profit_pct": spec["target_pct"] if active else None,
                    "live_profit_pct": round(profit, 3) if profit is not None else None,
                    "sell_pct": sell_score, "exit_pressure_pct": sell_score,
                    "hold_pct": hold_score, "hold_evidence_pct": hold_score, "hold_confidence_pct": hold_score,
                    "safe_exit_price": safe_exit_price, "safe_exit_roi_pct": safe_exit_roi_pct,
                    "safe_exit_action": safe_exit_action,
                    "target_progress_pct": target_progress, "action": action, "status": status,
                    "persisted": bool(active.get("persisted")) if active else False,
                    "setup_ready": bool(score >= required_score and book_aligned and spread_ok and not active and not cooldown_active),
                    "required_score_pct": required_score,
                    "entry_block_reason": None if active else (
                        "COOLDOWN AFTER EXIT" if cooldown_active else
                        "EVIDENCE BELOW THRESHOLD" if score < required_score else
                        "FRESH ORDER BOOK REQUIRED" if not book_fresh else
                        "SPREAD / LIQUIDITY TOO WIDE" if not spread_ok else
                        "DIRECTIONAL DEPTH NOT CONFIRMED"
                    ),
                    "book_confirmed": bool(book_aligned),
                    "spread_bps": round(spread, 2) if spread is not None else None,
                    "book_imbalance_pct": round(imbalance * 100, 1) if book_fresh else None,
                    "performance": self._stats(asset, strategy), "last_exit": self.last_exits.get(key),
                })
            emit_key = (asset, "STRATEGIES")
            if now - self.last_emit.get(emit_key, 0) < 2:
                return None
            self.last_emit[emit_key] = now
            return {"type": "strategy_update", "asset": asset, "timeframe": self.timeframe, "profile": self.profile,
                    "price": price, "source": "live_spot_plus_top5_orderbook",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "strategies": plans,
                    "learning": "PERSISTENT OUTCOME TRACKING ACTIVE" if self.db_url else "SESSION-ONLY PAPER TRACKING · DATABASE NEEDED FOR SAVED HISTORY"}
