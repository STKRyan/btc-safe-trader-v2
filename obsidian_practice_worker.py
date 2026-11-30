"""Obsidian-only, paper-only crypto practice worker.

Uses public Binance market data. This module has no exchange-authenticated
client and contains no order-placement code. Evidence scores are filters,
not probabilities or promised win rates.
"""
from __future__ import annotations

import json
import os
import signal
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psycopg
from psycopg.types.json import Jsonb

DATABASE_URL = os.environ["DATABASE_URL"]
LIVE_TRADING_ENABLED = os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() == "true"
PRACTICE_MODE = os.getenv("PRACTICE_MODE", "paper").strip().lower()
TARGET_SETTLED = max(30, min(100, int(os.getenv("PRACTICE_TARGET_SETTLED", "30"))))
MAX_CALLS = max(TARGET_SETTLED, min(100, int(os.getenv("PRACTICE_MAX_CALLS", "100"))))
SCAN_SECONDS = max(15, int(os.getenv("PRACTICE_SCAN_SECONDS", "20")))
BASE = "https://data-api.binance.vision/api/v3/"
ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")
STOP = False


def stop_handler(_signum, _frame):
    global STOP
    STOP = True


signal.signal(signal.SIGTERM, stop_handler)
signal.signal(signal.SIGINT, stop_handler)


def utcnow():
    return datetime.now(timezone.utc)


def fetch_json(path, params):
    url = BASE + path + "?" + urlencode(params)
    req = Request(url, headers={"User-Agent": "Obsidian-Practice/1.0", "Accept": "application/json"})
    with urlopen(req, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def market_evidence(asset):
    symbol = asset + "USDT"
    candles = fetch_json("klines", {"symbol": symbol, "interval": "1m", "limit": 30})
    book = fetch_json("depth", {"symbol": symbol, "limit": 20})
    trades = fetch_json("aggTrades", {"symbol": symbol, "limit": 100})
    if len(candles) < 20 or not book.get("bids") or not book.get("asks") or len(trades) < 20:
        return None

    closes = [float(row[4]) for row in candles]
    volumes = [float(row[5]) for row in candles]
    if min(closes[-16:]) <= 0:
        return None
    last = closes[-1]
    ret5 = (last / closes[-6] - 1.0) * 100.0
    ret15 = (last / closes[-16] - 1.0) * 100.0
    prior_vol = sum(volumes[-10:-5]) / 5.0
    recent_vol = sum(volumes[-5:]) / 5.0
    volume_ratio = recent_vol / max(prior_vol, 1e-12)

    bids = [(float(p), float(q)) for p, q in book["bids"][:10] if float(q) > 0]
    asks = [(float(p), float(q)) for p, q in book["asks"][:10] if float(q) > 0]
    bid_usd = sum(p * q for p, q in bids)
    ask_usd = sum(p * q for p, q in asks)
    book_imbalance = (bid_usd - ask_usd) / max(bid_usd + ask_usd, 1e-12)

    buy_usd = sell_usd = 0.0
    for trade in trades:
        notional = float(trade["p"]) * float(trade["q"])
        if bool(trade.get("m")):
            sell_usd += notional
        else:
            buy_usd += notional
    flow_imbalance = (buy_usd - sell_usd) / max(buy_usd + sell_usd, 1e-12)

    # Three checks over live public market data: candle structure, executed
    # aggressor flow, and displayed book pressure. These are not independent
    # exchange feeds and are not represented as calibrated probabilities.
    candle_side = None
    if ret5 >= 0.04 and ret15 >= 0.08 and volume_ratio >= 0.8:
        candle_side = "UP"
    elif ret5 <= -0.04 and ret15 <= -0.08 and volume_ratio >= 0.8:
        candle_side = "DOWN"

    flow_side = "UP" if flow_imbalance >= 0.12 else (
        "DOWN" if flow_imbalance <= -0.12 else None)
    book_side = "UP" if book_imbalance >= 0.10 else (
        "DOWN" if book_imbalance <= -0.10 else None)

    checks = {"price_structure": candle_side, "aggressor_flow": flow_side, "book_pressure": book_side}
    up_votes = sum(v == "UP" for v in checks.values())
    down_votes = sum(v == "DOWN" for v in checks.values())
    side = "UP" if up_votes >= 2 else ("DOWN" if down_votes >= 2 else None)
    if side is None:
        return None

    aligned = [abs(ret5) / 0.10, abs(ret15) / 0.20,
               abs(flow_imbalance) / 0.25, abs(book_imbalance) / 0.20]
    score = min(95.0, 65.0 + min(25.0, sum(aligned) * 2.0))
    if score < 70.0:
        return None

    return {
        "symbol": symbol, "price": last, "direction": side,
        "evidence_score": round(score, 1), "checks": checks,
        "votes": max(up_votes, down_votes), "ret_5m_pct": round(ret5, 4),
        "ret_15m_pct": round(ret15, 4), "volume_ratio": round(volume_ratio, 3),
        "flow_imbalance": round(flow_imbalance, 4),
        "book_imbalance": round(book_imbalance, 4),
        "observed_at": utcnow().isoformat(),
    }


def initialize(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_runs (
          run_id TEXT PRIMARY KEY,
          status TEXT NOT NULL,
          mode TEXT NOT NULL CHECK (mode = 'paper'),
          target_settled INTEGER NOT NULL,
          max_calls INTEGER NOT NULL,
          started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
          finished_at TIMESTAMPTZ,
          last_scan_at TIMESTAMPTZ,
          error_count INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS obsidian_practice_calls (
          id BIGSERIAL PRIMARY KEY,
          run_id TEXT NOT NULL REFERENCES obsidian_practice_runs(run_id),
          asset TEXT NOT NULL,
          symbol TEXT NOT NULL,
          timeframe_minutes INTEGER NOT NULL,
          strategy TEXT NOT NULL,
          tier TEXT NOT NULL,
          direction TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
          evidence_score NUMERIC(5,1) NOT NULL,
          entry_price NUMERIC(24,10) NOT NULL,
          entry_at TIMESTAMPTZ NOT NULL,
          settle_at TIMESTAMPTZ NOT NULL,
          exit_price NUMERIC(24,10),
          gross_return_pct NUMERIC(12,6),
          net_return_pct NUMERIC(12,6),
          outcome TEXT,
          evidence JSONB NOT NULL,
          settled_at TIMESTAMPTZ,
          created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS obsidian_practice_calls_run_idx ON obsidian_practice_calls(run_id, outcome)")
    conn.execute("CREATE INDEX IF NOT EXISTS obsidian_practice_calls_due_idx ON obsidian_practice_calls(run_id, settle_at) WHERE outcome IS NULL")


def active_run(conn):
    row = conn.execute("""
      SELECT run_id,status FROM obsidian_practice_runs
      ORDER BY started_at DESC LIMIT 1
    """).fetchone()
    if row:
        return row[0] if row[1] == "running" else None
    run_id = str(uuid.uuid4())
    conn.execute("""
      INSERT INTO obsidian_practice_runs(run_id,status,mode,target_settled,max_calls)
      VALUES(%s,'running','paper',%s,%s)
    """, (run_id, TARGET_SETTLED, MAX_CALLS))
    print(f"OBSIDIAN_PRACTICE_STARTED run_id={run_id} mode=paper target={TARGET_SETTLED} max={MAX_CALLS}", flush=True)
    return run_id


def settle_due(conn, run_id):
    due = conn.execute("""
      SELECT id,symbol,direction,entry_price,entry_at,settle_at
      FROM obsidian_practice_calls
      WHERE run_id=%s AND outcome IS NULL AND settle_at <= now()
      ORDER BY settle_at LIMIT 100
    """, (run_id,)).fetchall()
    for call_id, symbol, direction, entry_price, entry_at, settle_at in due:
        try:
            ticker = fetch_json("ticker/price", {"symbol": symbol})
            exit_price = float(ticker["price"])
            entry = float(entry_price)
            gross = ((exit_price / entry) - 1.0) * 100.0
            if direction == "DOWN":
                gross = -gross
            # Conservative paper assumptions: 0.10% fee each side and
            # 0.05% slippage each side. Net return is the scored outcome.
            net = gross - 0.30
            outcome = "WIN" if net > 0 else ("LOSS" if net < 0 else "TIE")
            conn.execute("""
              UPDATE obsidian_practice_calls
              SET exit_price=%s,gross_return_pct=%s,net_return_pct=%s,
                  outcome=%s,settled_at=now()
              WHERE id=%s AND outcome IS NULL
            """, (exit_price, gross, net, outcome, call_id))
            print(f"OBSIDIAN_PRACTICE_SETTLED id={call_id} {symbol} {direction} {outcome} net_pct={net:.4f}", flush=True)
        except Exception as exc:
            print(f"SETTLEMENT_RETRY id={call_id} error={type(exc).__name__}", flush=True)


def counts(conn, run_id):
    row = conn.execute("""
      SELECT count(*) FILTER (WHERE outcome IS NOT NULL),
             count(*) FILTER (WHERE outcome IS NULL),
             count(*) FILTER (WHERE outcome='WIN'),
             count(*) FILTER (WHERE outcome='LOSS'),
             count(*) FILTER (WHERE outcome='TIE'),
             count(*)
      FROM obsidian_practice_calls WHERE run_id=%s
    """, (run_id,)).fetchone()
    return tuple(int(x or 0) for x in row)


def main():
    if LIVE_TRADING_ENABLED or PRACTICE_MODE != "paper":
        raise RuntimeError("Safety stop: this worker only permits PAPER mode; live trading must remain disabled")
    with psycopg.connect(DATABASE_URL, autocommit=True, connect_timeout=8) as conn:
        # A session-level lock prevents two copies from recording the same run.
        if not conn.execute("SELECT pg_try_advisory_lock(781204991)").fetchone()[0]:
            raise RuntimeError("Another Obsidian practice worker already holds the run lock")
        initialize(conn)
        run_id = active_run(conn)
        if not run_id:
            print("OBSIDIAN_PRACTICE_IDLE no unfinished run; refusing to auto-create another sample", flush=True)
            while not STOP:
                time.sleep(60)
            return
        while not STOP:
            try:
                settle_due(conn, run_id)
                settled, pending, wins, losses, ties, total = counts(conn, run_id)
                if settled >= TARGET_SETTLED or (total >= MAX_CALLS and pending == 0):
                    conn.execute("UPDATE obsidian_practice_runs SET status='completed',finished_at=now() WHERE run_id=%s", (run_id,))
                    print(f"OBSIDIAN_PRACTICE_COMPLETED run_id={run_id} settled={settled} total={total} wins={wins} losses={losses} ties={ties}", flush=True)
                    break

                for asset in ASSETS:
                    if STOP:
                        break
                    settled, pending, wins, losses, ties, total = counts(conn, run_id)
                    if total >= MAX_CALLS:
                        break
                    # One active 5-minute call per asset prevents overlapping entries.
                    active = conn.execute("""
                      SELECT 1 FROM obsidian_practice_calls
                      WHERE run_id=%s AND asset=%s AND outcome IS NULL LIMIT 1
                    """, (run_id, asset)).fetchone()
                    if active:
                        continue
                    try:
                        evidence = market_evidence(asset)
                        if not evidence:
                            continue
                        now = utcnow()
                        settle_at = now.timestamp() + 300
                        conn.execute("""
                          INSERT INTO obsidian_practice_calls
                          (run_id,asset,symbol,timeframe_minutes,strategy,tier,direction,
                           evidence_score,entry_price,entry_at,settle_at,evidence)
                          VALUES(%s,%s,%s,5,'scalp','Premium',%s,%s,%s,%s,
                                 to_timestamp(%s),%s)
                        """, (run_id, asset, evidence["symbol"], evidence["direction"],
                              evidence["evidence_score"], evidence["price"], now,
                              settle_at, Jsonb(evidence)))
                        print(f"OBSIDIAN_PRACTICE_CALL asset={asset} side={evidence['direction']} score={evidence['evidence_score']} votes={evidence['votes']}/3", flush=True)
                    except Exception as exc:
                        conn.execute("UPDATE obsidian_practice_runs SET error_count=error_count+1 WHERE run_id=%s", (run_id,))
                        print(f"SCAN_RETRY asset={asset} error={type(exc).__name__}", flush=True)

                conn.execute("UPDATE obsidian_practice_runs SET last_scan_at=now() WHERE run_id=%s", (run_id,))
                time.sleep(SCAN_SECONDS)
            except Exception as exc:
                print(f"WORKER_LOOP_RETRY error={type(exc).__name__}", flush=True)
                time.sleep(SCAN_SECONDS)
        print(f"OBSIDIAN_PRACTICE_STOPPED run_id={run_id}", flush=True)


if __name__ == "__main__":
    main()
