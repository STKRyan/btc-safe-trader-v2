#!/usr/bin/env python3
"""Polymarket BTC conservative paper scanner v2.

Paper trading only. This program never submits orders to the Polymarket CLOB.
It reads public market data, sends Discord webhook alerts, and records simulated trades
in SQLite. Model scores and hold/flip gauges are heuristic, not calibrated odds.
"""

from __future__ import annotations

import argparse
import json
import html
import re
import math
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

import requests
import urllib.parse
from live_market_tape import register_live_tokens, live_flow_snapshot, register_exchange_assets, exchange_snapshot
from independent_brain_feeds import register_coinbase_assets, coinbase_snapshot

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
TIMEFRAMES = (5, 15)
# RISK-FIRST MODE: fewer, stricter paper calls; protection beats activity.
MIN_VOTES = {5: 3, 15: 3}  # majority of five directional checks; second brain/risk gates still apply
SCAN_INTERVAL_SECONDS = 1
DISCORD_DASHBOARD_UPDATE_SECONDS = max(10, int(os.getenv('BTC_DISCORD_REFRESH_SECONDS', '15')))  # keep Discord calm; analysis loop remains independent
SIGNAL_REPEAT_SECONDS = 30  # keep active paper calls updating without a long quiet period
PAPER_BANKROLL_USD = 100.00
PAPER_STAKE_USD = 1.00
JARVIS_KNOWLEDGE_URL = os.getenv("JARVIS_KNOWLEDGE_URL", "").strip()
JARVIS_KNOWLEDGE_TOKEN = os.getenv("JARVIS_KNOWLEDGE_TOKEN", "").strip()
_JARVIS_CACHE: dict[tuple[str,int], tuple[float,dict]] = {}
_JARVIS_LAST_PUBLISH: dict[tuple[str,int,str], float] = {}
_JARVIS_LAST_ERROR = 0.0


def jarvis_peer_context(asset: str, timeframe: int) -> dict:
    """Fetch fresh cross-bot market memory; stale peers abstain automatically."""
    key=(str(asset).upper(),int(timeframe)); now=time.time()
    cached=_JARVIS_CACHE.get(key)
    if cached and now-cached[0]<8:
        return cached[1]
    result={"events":[],"score":0,"side":"WAIT","sources":[]}
    if not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:
        _JARVIS_CACHE[key]=(now,result); return result
    try:
        response=requests.get(JARVIS_KNOWLEDGE_URL,
            params={"asset":key[0],"timeframe":key[1],"limit":24},
            headers={"x-jarvis-token":JARVIS_KNOWLEDGE_TOKEN},timeout=2.5)
        response.raise_for_status()
        payload=response.json()
        events=payload.get("events",[])
        latest={}; settled={}
        for event in events:
            bot=str(event.get("bot","")).lower()
            if bot in {"","btc"}:continue
            if event.get("event_type")=="settled_outcome":
                settled.setdefault(bot,[]).append(event)
                continue
            if event.get("event_type")!="market_snapshot":continue
            try:
                stamp=datetime.fromisoformat(str(event.get("received_at","")).replace("Z","+00:00"))
                age=(datetime.now(timezone.utc)-stamp).total_seconds()
            except Exception:continue
            if age>120 or age< -15 or event.get("side") not in ("UP","DOWN"):continue
            if bot not in latest:latest[bot]={**event,"age_seconds":age}
        history={}
        for bot,rows in settled.items():
            rows=rows[:30]
            wins=sum(e.get("outcome")=="WIN" for e in rows)
            flips=sum(e.get("outcome")=="FLIP" for e in rows)
            losses=sum(e.get("outcome")=="LOSS" for e in rows)
            decisive=wins+losses
            history[bot]={"sample":decisive,"settled":wins+flips+losses,"wins":wins,"flips":flips,"losses":losses,
                "win_rate":round(100*wins/decisive,1) if decisive else None}
        score=0.0
        for bot,event in latest.items():
            h=history.get(bot,{})
            rate=h.get("win_rate")
            weight=max(0.65,min(1.25,float(rate)/65.0)) if h.get("sample",0)>=10 and rate is not None else 1.0
            score += (1 if event["side"]=="UP" else -1)*weight
        trusted=[h for h in history.values() if h["sample"]>=10 and h["win_rate"] is not None]
        if trusted and sum(h["win_rate"] for h in trusted)/len(trusted)<45:
            score=0.0
        # Prefer the archived multi-scanner record for its peer weight. It is
        # keyed to this exact asset/timeframe and keeps corrected FLIPs separate.
        archived=payload.get("historical_performance") or {}
        for record in archived.get("bots",[]) if isinstance(archived.get("bots",[]),list) else []:
            peer=str(record.get("bot","")).lower()
            if not peer or peer=="multi":continue
            prior=history.get(peer,{})
            if int(record.get("settled",0) or 0)>=int(prior.get("settled",0) or 0):
                history[peer]={
                    "sample":int(record.get("sample",0) or 0),
                    "settled":int(record.get("settled",0) or 0),
                    "wins":int(record.get("wins",0) or 0),
                    "flips":int(record.get("flips",0) or 0),
                    "losses":int(record.get("losses",0) or 0),
                    "win_rate":record.get("win_rate"),
                    "channel":record.get("channel","")
                }
        forecast=archived.get("forecast") or {}
        archive_sample=int(forecast.get("wins",0) or 0)+int(forecast.get("losses",0) or 0)
        if archive_sample:
            history["multi"]={
                "sample":archive_sample,"wins":int(forecast.get("wins",0) or 0),
                "flips":int(forecast.get("flips",0) or 0),
                "losses":int(forecast.get("losses",0) or 0),
                "win_rate":forecast.get("win_rate")
            }
        majority=next((row for row in archived.get("brains",[]) if row.get("brain")=="INITIAL_MAJORITY"),None)
        if majority and int(majority.get("sample",0) or 0):
            history["multi_initial_majority"]={
                "sample":int(majority.get("sample",0) or 0),
                "wins":int(majority.get("wins",0) or 0),
                "losses":int(majority.get("losses",0) or 0),
                "win_rate":majority.get("win_rate")
            }
        brain_history=archived.get("brains",[]) if isinstance(archived.get("brains",[]),list) else []
        result={"events":list(latest.values()),"score":score,
                "side":"UP" if score>0 else "DOWN" if score<0 else "WAIT",
                "sources":list(latest.keys()),"history":history,"brain_history":brain_history}
    except Exception:
        pass
    _JARVIS_CACHE[key]=(now,result)
    return result


def jarvis_publish(event: dict, force: bool = False) -> None:
    """Publish only sanitized market evidence to the private shared knowledge service."""
    if not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:
        return
    key=(str(event.get("bot","btc")).lower(),str(event.get("asset","BTC")).upper(),int(event.get("timeframe",5)),str(event.get("event_type","market_snapshot")))
    now=time.time()
    if not force and now-_JARVIS_LAST_PUBLISH.get(key,0)<10:
        return
    _JARVIS_LAST_PUBLISH[key]=now
    try:
        response=requests.post(JARVIS_KNOWLEDGE_URL,json=event,
            headers={"x-jarvis-token":JARVIS_KNOWLEDGE_TOKEN},timeout=2.5)
        response.raise_for_status()
    except Exception:
        global _JARVIS_LAST_ERROR
        if now-_JARVIS_LAST_ERROR>60:
            print("Jarvis shared knowledge is temporarily unavailable; local learning remains active.",flush=True)
            _JARVIS_LAST_ERROR=now

MAX_DAILY_PAPER_LOSS_USD = 4.00
MAX_DAILY_ENTRIES = 3
MAX_OPEN_PAPER_TRADES = 1
MIN_BOOK_DEPTH_USD = 1500.00
MAX_SPREAD = 0.025
MIN_SECONDS_REMAINING = 45
MAX_SECONDS_REMAINING_FRACTION = 0.98  # permit high-quality entries about 5–45s after a new 5m/15m window opens
MAX_ENTRY_ASK = 0.75
MIN_EDGE_PROXY = 0.08
COOLDOWN_SECONDS = 60
# Scalp signals are deliberately paper-only and use tighter liquidity/momentum filters.
SCALP_MIN_VOTES = 3
SCALP_MIN_SECONDS_LEFT = 90
SCALP_MAX_SECONDS_LEFT = 240
SCALP_MIN_ASK = 0.25
SCALP_MAX_ASK = 0.75
SCALP_MAX_SPREAD = 0.02
SCALP_MIN_DEPTH_USD = 500.00
SCALP_TAKE_PROFIT = 0.04       # +4% contract-price return target
SCALP_STOP_LOSS = 0.03         # -3% contract-price protective stop
SCALP_MAX_HOLD_SECONDS = 120
HTTP_TIMEOUT = 12
DB_PATH = os.getenv("BTC_BOT_DB", "btc_poly_v2.sqlite3")

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BTC-Conservative-Paper-Bot/2.0"})


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def discord_send(message: str, reply_markup: Optional[dict] = None) -> bool:
    """Send a compact, color-accented BTC signal card to Discord."""
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        webhook = os.getenv("DISCORD_BTC_LIVE_WEBHOOK_URL", "").strip()
        if webhook:
            print("Discord alert using configured BTC live webhook fallback.")
        else:
            print("DISCORD_WEBHOOK_URL and DISCORD_BTC_LIVE_WEBHOOK_URL are missing; Discord alert was not sent.")
            return False
    if not (webhook.startswith("https://discord.com/api/webhooks/") or
            webhook.startswith("https://discordapp.com/api/webhooks/")):
        print("DISCORD_WEBHOOK_URL does not look like a Discord webhook URL.")
        return False
    text = message
    text = re.sub(r"<\s*br\s*/?\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*b\s*>", "**", text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*/\s*b\s*>", "**", text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*i\s*>", "*", text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*/\s*i\s*>", "*", text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*code\s*>", chr(96), text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*/\s*code\s*>", chr(96), text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headline = re.sub(r"\*\*", "", lines[0] if lines else "BTC SIGNAL UPDATE").strip()[:220]
    upper = text.upper()
    status_text = " ".join(lines[:2]).upper()
    if any(word in status_text for word in ("SELL / REDUCE","PROTECT / EXIT","EXIT RISK","STOP LOSS")):
        color,badge=0xEF4444,"🔴 EXIT / PROTECT"
    elif any(word in status_text for word in ("SELL 50%","TAKE PROFIT","TAKE-PROFIT")):
        color,badge=0xF59E0B,"🟠 TAKE PROFIT"
    elif re.search(r"\bFLIP(?:PED)?\b", status_text):
        color,badge=0xF59E0B,"🟠 FLIP"
    elif "WAIT" in status_text or "NO ENTRY" in status_text or "NO MARKET" in status_text:
        color,badge=0x8794A8,"⚪ WAIT"
    elif "HOLD" in status_text:
        color,badge=0x14B8A6,"🩵 HOLD"
    elif re.search(r"\bDOWN\b",status_text):
        color,badge=0xEF4444,"🔴 DOWN"
    elif re.search(r"\bUP\b",status_text):
        color,badge=0x19C37D,"🟢 UP"
    else:
        color,badge=0x4BD9FF,"📡 UPDATE"

    def pick(terms, limit=1):
        found=[]
        for line in lines[1:]:
            clean=line.replace("**","").strip()
            if any(term in clean.upper() for term in terms):
                if clean not in found:
                    found.append(clean)
                if len(found)>=limit: break
        return found
    bias=pick(["BIAS"])
    meters=pick(["HOLD ","FLIP RISK","SCALP FIT","SNIPE METER","CALL STRENGTH"],5)
    market=pick(["ASK $","EDGE "],2)
    records=pick(["LAST ","FORECAST W/F/L","SNIPE W/F/L"],2)
    confirm=pick(["SECOND BRAIN:","ENTRY FILTERS","NO ENTRY"],2)
    fields=[]
    if bias: fields.append({"name":"DIRECTION","value":bias[0][:250],"inline":False})
    if meters: fields.append({"name":"🟠 LIVE METERS","value":"\n".join(meters)[:900],"inline":False})
    if records: fields.append({"name":"📊 RESULTS","value":"\n".join(records)[:900],"inline":False})
    if market: fields.append({"name":"MARKET","value":"\n".join(market)[:500],"inline":True})
    if confirm: fields.append({"name":"CHECK","value":"\n".join(confirm)[:500],"inline":True})
    payload={
        "embeds":[{
            "title":f"{badge} · {headline or 'BTC SIGNAL'}",
            "description":"**LIVE PAPER SIGNAL**\nUpdated with the latest scan. See the persistent dashboard for the full meters.",
            "color":color,
            "fields":fields[:4],
            "footer":{"text":"BTC signal desk · paper only · no live orders"},
            "timestamp":utc_now().isoformat()
        }],
        "allowed_mentions":{"parse":[]}
    }
    try:
        response = SESSION.post(webhook, json=payload, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        return True
    except Exception as exc:
        print(f"Discord send failed: {type(exc).__name__}: {exc}")
        return False
def menu_markup() -> dict:
    return {"inline_keyboard": [
        [{"text": "📊 Dashboard", "callback_data": "dashboard"},
         {"text": "⚡ Scalp setups", "callback_data": "scalps"}],
        [{"text": "📂 Open positions", "callback_data": "positions"}],
    ]}


def http_json(url: str, params: Optional[dict] = None) -> Any:
    response = SESSION.get(url, params=params, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_slug TEXT NOT NULL,
            timeframe INTEGER NOT NULL,
            side TEXT NOT NULL,
            model_p REAL NOT NULL,
            market_p REAL NOT NULL,
            edge REAL NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(market_slug, timeframe, side)
        );
        CREATE TABLE IF NOT EXISTS paper_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_slug TEXT NOT NULL,
            timeframe INTEGER NOT NULL,
            side TEXT NOT NULL,
            token_id TEXT NOT NULL,
            entry_price REAL NOT NULL,
            quantity REAL NOT NULL,
            remaining_quantity REAL NOT NULL DEFAULT 0,
            realized_pnl REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'OPEN',
            partial_taken INTEGER NOT NULL DEFAULT 0,
            last_action TEXT NOT NULL DEFAULT '',
            opened_at TEXT NOT NULL,
            closed_at TEXT,
            entry_features TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS alerts (
            alert_key TEXT PRIMARY KEY,
            sent_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS btc_snipe_ticks (
            market_slug TEXT NOT NULL,
            timeframe INTEGER NOT NULL,
            side TEXT NOT NULL,
            ask REAL NOT NULL,
            ts REAL NOT NULL,
            PRIMARY KEY(market_slug,timeframe,side)
        );
        CREATE TABLE IF NOT EXISTS bot_state (
            state_key TEXT PRIMARY KEY,
            state_value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS scalp_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_slug TEXT NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            target_price REAL NOT NULL,
            stop_price REAL NOT NULL,
            setup_score INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(market_slug, side)
        );
        CREATE TABLE IF NOT EXISTS btc_snipe_journal (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_id TEXT NOT NULL,
            market_slug TEXT NOT NULL,
            timeframe INTEGER NOT NULL,
            side TEXT NOT NULL,
            entry_price REAL NOT NULL,
            features TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'OPEN',
            outcome TEXT,
            winning_side TEXT,
            created_at TEXT NOT NULL,
            last_check REAL NOT NULL DEFAULT 0,
            resolved_at TEXT,
            UNIQUE(market_id,timeframe,side)
        );
        CREATE TABLE IF NOT EXISTS btc_loss_reviews (
            trade_id INTEGER PRIMARY KEY,
            timeframe INTEGER NOT NULL,
            trade_type TEXT NOT NULL,
            tags TEXT NOT NULL DEFAULT '[]',
            reviewed_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS btc_forecasts (
            market_id TEXT NOT NULL,
            market_slug TEXT NOT NULL,
            timeframe INTEGER NOT NULL,
            initial_side TEXT NOT NULL,
            current_side TEXT NOT NULL,
            pending_side TEXT NOT NULL DEFAULT '',
            pending_since REAL NOT NULL DEFAULT 0,
            flip_count INTEGER NOT NULL DEFAULT 0,
            features TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'OPEN',
            outcome TEXT,
            winning_side TEXT,
            created_at TEXT NOT NULL,
            last_seen REAL NOT NULL,
            last_check REAL NOT NULL DEFAULT 0,
            resolved_at TEXT,
            PRIMARY KEY(market_id, timeframe)
        );
        """
    )

    # Repair older bot_state tables without deleting saved dashboard state.
    state_columns = {row[1] for row in conn.execute("PRAGMA table_info(bot_state)")}
    if "state_value" not in state_columns:
        conn.execute(
            "ALTER TABLE bot_state ADD COLUMN state_value TEXT NOT NULL DEFAULT ''"
        )

    # Migrate databases created by earlier bot versions. CREATE TABLE IF NOT
    # EXISTS does not add columns to an existing SQLite table, so add any fields
    # required by this version before the scanner queries them.
    trade_columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
    migrations = {
        "timeframe": "INTEGER NOT NULL DEFAULT 5",
        "side": "TEXT NOT NULL DEFAULT 'UP'",
        "token_id": "TEXT NOT NULL DEFAULT ''",
        "entry_price": "REAL NOT NULL DEFAULT 0",
        "quantity": "REAL NOT NULL DEFAULT 0",
        "remaining_quantity": "REAL NOT NULL DEFAULT 0",
        "realized_pnl": "REAL NOT NULL DEFAULT 0",
        "status": "TEXT NOT NULL DEFAULT 'OPEN'",
        "partial_taken": "INTEGER NOT NULL DEFAULT 0",
        "last_action": "TEXT NOT NULL DEFAULT ''",
        "opened_at": "TEXT NOT NULL DEFAULT ''",
        "closed_at": "TEXT",
        "trade_type": "TEXT NOT NULL DEFAULT 'STANDARD'",
        "entry_features": "TEXT NOT NULL DEFAULT '{}'",
    }
    for column, declaration in migrations.items():
        if column not in trade_columns:
            conn.execute(f"ALTER TABLE paper_trades ADD COLUMN {column} {declaration}")

    # Preserve old open positions by treating their original quantity as the
    # remaining quantity. Carry forward legacy pnl_usd values when present.
    trade_columns = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
    conn.execute(
        "UPDATE paper_trades SET remaining_quantity=quantity "
        "WHERE status='OPEN' AND COALESCE(remaining_quantity,0)=0 AND quantity>0"
    )
    if "pnl_usd" in trade_columns:
        conn.execute(
            "UPDATE paper_trades SET realized_pnl=COALESCE(pnl_usd,0) "
            "WHERE COALESCE(realized_pnl,0)=0 AND COALESCE(pnl_usd,0)<>0"
        )
    conn.commit()
    return conn


def alert_once(conn: sqlite3.Connection, key: str, message: str) -> None:
    """Save the newest call for the dashboard; never post a separate alert."""
    clean = message
    clean = re.sub(r"<\s*br\s*/?\s*>", "\n", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<\s*b\s*>", "**", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<\s*/\s*b\s*>", "**", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<\s*i\s*>", "*", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<\s*/\s*i\s*>", "*", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<\s*code\s*>", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<\s*/\s*code\s*>", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"<[^>]+>", "", clean)
    clean = html.unescape(clean).strip()
    match = re.search(r"BTC\s+(\d+)m", clean, flags=re.IGNORECASE)
    timeframe = int(match.group(1)) if match else 5
    if timeframe not in (5, 15):
        timeframe = 5
    state_key = f"live_call_note_{timeframe}m"
    conn.execute(
        "INSERT INTO bot_state(state_key,state_value) VALUES(?,?) "
        "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
        (state_key, clean[:1800])
    )
    conn.execute(
        "INSERT INTO alerts(alert_key,sent_at) VALUES(?,?) "
        "ON CONFLICT(alert_key) DO UPDATE SET sent_at=excluded.sent_at",
        (key, time.time())
    )
    conn.commit()

def market_slug(minutes: int, now_epoch: Optional[int] = None) -> str:
    now_epoch = int(now_epoch or time.time())
    period = minutes * 60
    start = now_epoch - (now_epoch % period)
    return f"btc-updown-{minutes}m-{start}"


def get_market(minutes: int) -> Optional[dict]:
    slug = market_slug(minutes)
    try:
        data = http_json(f"{GAMMA}/markets", {"slug": slug})
        if isinstance(data, list) and data:
            return data[0]
        if isinstance(data, dict) and data:
            return data
    except Exception as exc:
        print(f"Gamma lookup failed for {slug}: {exc}")
    return None


def parse_list(value: Any) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def outcome_tokens(market: dict) -> dict[str, str]:
    outcomes = parse_list(market.get("outcomes"))
    tokens = parse_list(market.get("clobTokenIds"))
    mapping: dict[str, str] = {}
    for outcome, token in zip(outcomes, tokens):
        name = str(outcome).strip().lower()
        if name in ("up", "yes"):
            mapping["UP"] = str(token)
        elif name in ("down", "no"):
            mapping["DOWN"] = str(token)
    return mapping


def get_book(token_id: str) -> Optional[dict]:
    try:
        return http_json(f"{CLOB}/book", {"token_id": token_id})
    except Exception as exc:
        print(f"Order book lookup failed: {exc}")
        return None


def book_stats(book: dict) -> Optional[dict]:
    bids = sorted(book.get("bids", []), key=lambda x: float(x.get("price", 0)), reverse=True)
    asks = sorted(book.get("asks", []), key=lambda x: float(x.get("price", 1)))
    if not bids or not asks:
        return None
    bid = float(bids[0]["price"])
    ask = float(asks[0]["price"])
    bid_depth = sum(float(x.get("price", 0)) * float(x.get("size", 0)) for x in bids[:10])
    ask_depth = sum(float(x.get("price", 0)) * float(x.get("size", 0)) for x in asks[:10])
    return {
        "bid": bid,
        "ask": ask,
        "spread": max(0.0, ask - bid),
        "depth": min(bid_depth, ask_depth),
        "imbalance": (bid_depth - ask_depth) / max(1.0, bid_depth + ask_depth),
    }


def get_candles() -> list[list[float]]:
    end = utc_now()
    start = end.timestamp() - 120 * 60
    params = {
        "granularity": 60,
        "start": datetime.fromtimestamp(start, timezone.utc).isoformat(),
        "end": end.isoformat(),
    }
    data = http_json(COINBASE, params)
    # Coinbase candle order: [time, low, high, open, close, volume], newest first.
    return sorted(data, key=lambda row: int(row[0]))


def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    result = [values[0]]
    for value in values[1:]:
        result.append(alpha * value + (1.0 - alpha) * result[-1])
    return result


def rsi(values: list[float], period: int = 14) -> Optional[float]:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(x, 0.0) for x in changes[-period:]]
    losses = [max(-x, 0.0) for x in changes[-period:]]
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0 if avg_gain else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def technical_signal(candles: list[list[float]], timeframe: int = 5,
                     exchange: Optional[dict] = None, coinbase: Optional[dict] = None,
                     peer_context: Optional[dict] = None) -> dict:
    """Build independent 5m/15m forecasts from the live one-minute feed."""
    timeframe = 15 if int(timeframe) == 15 else 5
    closes = [float(row[4]) for row in candles]
    volumes = [float(row[5]) for row in candles]
    highs = [float(row[2]) for row in candles]
    lows = [float(row[1]) for row in candles]
    if len(closes) < 55:
        raise RuntimeError(f"Not enough Coinbase candles ({len(closes)}); need at least 55")
    fast_n, mid_n, horizon_n = (1, 3, 5) if timeframe == 5 else (3, 5, 15)
    ema_fast_n, ema_mid_n, ema_slow_n = (9, 21, 50) if timeframe == 5 else (15, 30, 60)
    rsi_n = 14 if timeframe == 5 else 21
    macd_fast_n, macd_slow_n = (12, 26) if timeframe == 5 else (18, 39)
    e_fast, e_mid, e_slow = ema(closes, ema_fast_n), ema(closes, ema_mid_n), ema(closes, ema_slow_n)
    current_rsi = rsi(closes, rsi_n)
    macd_fast, macd_slow = ema(closes, macd_fast_n), ema(closes, macd_slow_n)
    macd_now, macd_prev = macd_fast[-1] - macd_slow[-1], macd_fast[-2] - macd_slow[-2]
    move1 = (closes[-1] / closes[-2] - 1.0) * 100.0
    move3 = (closes[-1] / closes[-4] - 1.0) * 100.0
    move10 = (closes[-1] / closes[-11] - 1.0) * 100.0
    fast_move = (closes[-1] / closes[-1-fast_n] - 1.0) * 100.0
    mid_move = (closes[-1] / closes[-1-mid_n] - 1.0) * 100.0
    horizon_move = (closes[-1] / closes[-1-horizon_n] - 1.0) * 100.0
    volume_window = 10 if timeframe == 5 else 20
    vol_avg = sum(volumes[-(volume_window+1):-1]) / max(1, len(volumes[-(volume_window+1):-1]))
    vol_ratio = volumes[-1] / vol_avg if vol_avg > 0 else 0.0
    range_window = 20 if timeframe == 5 else 45
    recent_high, recent_low = max(highs[-range_window:]), min(lows[-range_window:])
    range_position = 100.0 * (closes[-1]-recent_low) / max(1e-12,recent_high-recent_low)
    range_pct = 100.0 * (recent_high-recent_low) / max(1e-12,closes[-1])
    momentum_floor = 0.035 if timeframe == 5 else 0.055
    votes = 0
    votes += 1 if e_fast[-1] > e_mid[-1] > e_slow[-1] else (-1 if e_fast[-1] < e_mid[-1] < e_slow[-1] else 0)
    votes += 1 if current_rsi is not None and 52 <= current_rsi <= 68 else (-1 if current_rsi is not None and 32 <= current_rsi <= 48 else 0)
    votes += 1 if macd_now > macd_prev else (-1 if macd_now < macd_prev else 0)
    votes += 1 if mid_move >= momentum_floor and horizon_move > 0 else (-1 if mid_move <= -momentum_floor and horizon_move < 0 else 0)
    votes += 1 if vol_ratio >= 1.10 and mid_move > 0 else (-1 if vol_ratio >= 1.10 and mid_move < 0 else 0)
    # Both brains receive the same independently timestamped exchange evidence.
    # These market votes can refine the directional forecast, but the original
    # five chart checks remain separate for the stricter entry gate.
    market_score = 0
    exchange = exchange or {}; coinbase = coinbase or {}
    try:
        ex_fresh = bool(exchange.get("stream_connected")) and int(exchange.get("trade_count",0) or 0)>=4 and all(
            x is not None and float(x)<=3 for x in
            (exchange.get("trade_age"),exchange.get("book_age"),exchange.get("quote_age")))
    except (TypeError,ValueError):
        ex_fresh = False
    if ex_fresh:
        ex_net=float(exchange.get("net_flow_pct",0) or 0)
        ex_book=float(exchange.get("validated_imbalance",exchange.get("imbalance",0)) or 0)
        if ex_net>=12 and ex_book>=0.04: market_score += 1
        elif ex_net<=-12 and ex_book<=-0.04: market_score -= 1
    cb_fresh=bool(coinbase.get("available")) and bool(coinbase.get("fresh")) and int(coinbase.get("trade_count",0) or 0)>=3
    if cb_fresh and coinbase.get("net_flow_pct") is not None and coinbase.get("imbalance") is not None:
        cb_net=float(coinbase.get("net_flow_pct")); cb_book=float(coinbase.get("imbalance"))
        if cb_net>=12 and cb_book>=0.03: market_score += 1
        elif cb_net<=-12 and cb_book<=-0.03: market_score -= 1
    peer_context=peer_context or {}
    peer_score=int(peer_context.get("score",0) or 0)
    combined_score = votes + market_score + peer_score
    side = "UP" if combined_score >= 2 else "DOWN" if combined_score <= -2 else "NEUTRAL"
    return {"timeframe":timeframe,"score":votes,"chart_score":votes,
        "market_score":market_score,"peer_score":peer_score,"combined_score":combined_score,"side":side,
        "rsi":current_rsi if current_rsi is not None else 50.0,
        "move1":move1,"move3":move3,"move10":move10,
        "fast_move_pct":fast_move,"mid_move_pct":mid_move,
        "horizon_move_pct":horizon_move,"vol_ratio":vol_ratio,
        "last_price":closes[-1],"range_high":recent_high,"range_low":recent_low,
        "range_position":range_position,"range_pct":range_pct}


def seconds_remaining(minutes: int, now_epoch: Optional[float] = None) -> int:
    now_epoch = now_epoch or time.time()
    period = minutes * 60
    return int(period - (now_epoch % period))


def model_probability(score: int, side: str) -> float:
    # A deliberately rough score proxy, not a statistically calibrated probability.
    directional = abs(score)
    return min(0.78, 0.50 + 0.055 * directional)


def daily_closed_pnl(conn: sqlite3.Connection, timeframe: Optional[int] = None) -> float:
    today = utc_now().date().isoformat()
    query = (
        "SELECT COALESCE(SUM(realized_pnl),0) AS pnl FROM paper_trades "
        "WHERE substr(COALESCE(closed_at,opened_at),1,10)=?"
    )
    params: list[Any] = [today]
    if timeframe is not None:
        query += " AND timeframe=?"
        params.append(int(timeframe))
    row = conn.execute(query, params).fetchone()
    return float(row["pnl"] or 0.0)


def open_trade_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM paper_trades WHERE status='OPEN'").fetchone()
    return int(row["n"])

def entries_today(conn: sqlite3.Connection) -> int:
    today = utc_now().date().isoformat()
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM paper_trades WHERE substr(opened_at,1,10)=?", (today,)
    ).fetchone()
    return int(row["n"])


def record_observation(conn: sqlite3.Connection, slug: str, minutes: int, side: str,
                       model_p: float, market_p: float, edge: float) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO signals(market_slug,timeframe,side,model_p,market_p,edge,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (slug, minutes, side, model_p, market_p, edge, utc_now().isoformat()),
    )
    conn.commit()


def gauge_bar(value: int | float, width: int = 10) -> str:
    """Compact visual for heuristic scores; not a probability."""
    pct = max(0, min(100, int(round(float(value)))))
    filled = round(pct / 100 * width)
    return "▰" * filled + "▱" * (width - filled)


def gauge_line(label: str, value: int | float, icon: str = "") -> str:
    pct = max(0, min(100, int(round(float(value)))))
    return f"{icon} <b>{label} {pct}%</b>  <code>{color_meter(pct, '🟧', 10)}</code>"


def direction_split(score: int) -> tuple[int, int]:
    """Translate the signed indicator vote into a bounded directional-bias display.

    These are visualization scores only, not calibrated market probabilities.
    """
    up = max(10, min(90, 50 + int(score) * 8))
    return up, 100 - up


def shared_learning_data() -> dict:
    try:
        with open("data/shared_learning.json", "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return {}

def update_shared_learning(conn: sqlite3.Connection, bot: str = "btc") -> None:
    rows=conn.execute("SELECT realized_pnl FROM paper_trades WHERE status='CLOSED' ORDER BY COALESCE(closed_at,opened_at) DESC,id DESC LIMIT 50").fetchall()
    count=len(rows)
    wins=sum(float(row["realized_pnl"] or 0)>0 for row in rows)
    losses=sum(float(row["realized_pnl"] or 0)<0 for row in rows)
    data=shared_learning_data()
    data[bot]={"sample":count,"wins":wins,"losses":losses,"win_rate":round(100*wins/count,1) if count else None,"updated_at":utc_now().isoformat()}
    data["updated_at"]=utc_now().isoformat()
    os.makedirs("data",exist_ok=True)
    with open("data/shared_learning.json","w",encoding="utf-8") as handle:
        json.dump(data,handle,indent=2)

def btc_trade_tracker(conn: sqlite3.Connection, timeframe: Optional[int] = None,
                       trade_type: Optional[str] = None, limit: int = 100) -> dict:
    """Realized paper-trade W/L and streak stats; no forecast-only outcomes."""
    query = "SELECT realized_pnl FROM paper_trades WHERE status='CLOSED'"
    params: list[Any] = []
    if timeframe is not None:
        query += " AND timeframe=?"
        params.append(int(timeframe))
    if trade_type is not None:
        query += " AND UPPER(trade_type)=?"
        params.append(str(trade_type).upper())
    query += " ORDER BY COALESCE(closed_at,opened_at) DESC,id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    rows = conn.execute(query, params).fetchall()
    pnls = [float(row["realized_pnl"] or 0.0) for row in rows]
    wins = sum(p > 0 for p in pnls)
    losses = sum(p < 0 for p in pnls)
    flats = len(pnls) - wins - losses
    decisive = wins + losses
    current_wins = current_losses = 0
    for pnl in pnls:
        if pnl > 0 and current_losses == 0:
            current_wins += 1
        elif pnl < 0 and current_wins == 0:
            current_losses += 1
        else:
            break
    best_wins = run = 0
    # Compute the best streak across all closed trades in chronological order.
    all_query = "SELECT realized_pnl FROM paper_trades WHERE status='CLOSED'"
    all_params: list[Any] = []
    if timeframe is not None:
        all_query += " AND timeframe=?"
        all_params.append(int(timeframe))
    if trade_type is not None:
        all_query += " AND UPPER(trade_type)=?"
        all_params.append(str(trade_type).upper())
    all_query += " ORDER BY COALESCE(closed_at,opened_at),id"
    for row in conn.execute(all_query, all_params).fetchall():
        if float(row["realized_pnl"] or 0.0) > 0:
            run += 1
            best_wins = max(best_wins, run)
        else:
            run = 0
    return {"sample":len(pnls),"wins":wins,"losses":losses,"flats":flats,
            "win_rate":100.0*wins/decisive if decisive else None,
            "loss_rate":100.0*losses/decisive if decisive else None,
            "current_win_streak":current_wins,"current_loss_streak":current_losses,
            "best_win_streak":best_wins,"net_pnl":sum(pnls)}


def btc_streak_guard(conn: sqlite3.Connection, timeframe: int,
                      trade_type: Optional[str] = None) -> dict:
    """Protect paper entry streaks; forecast recovery is independent of trade entry."""
    trades = btc_trade_tracker(conn, timeframe=timeframe, trade_type=trade_type, limit=100)
    forecasts = conn.execute(
        "SELECT outcome FROM btc_forecasts WHERE timeframe=? AND status='RESOLVED' "
        "ORDER BY resolved_at DESC LIMIT 12", (int(timeframe),)
    ).fetchall()
    forecast_wins = 0
    for row in forecasts:
        if row["outcome"] in ("WIN", "FLIP"):
            forecast_wins += 1
        else:
            break
    return {"trades":trades,"forecast_recovery_wins":forecast_wins}


def btc_loss_diagnosis(conn: sqlite3.Connection, timeframe: Optional[int] = None,
                         trade_type: Optional[str] = None, limit: int = 100) -> str:
    """Explain recent realized paper losses using entry snapshots and exit labels."""
    query = "SELECT realized_pnl,last_action,entry_features FROM paper_trades WHERE status='CLOSED' AND realized_pnl<0"
    params: list[Any] = []
    if timeframe is not None:
        query += " AND timeframe=?"
        params.append(int(timeframe))
    if trade_type is not None:
        query += " AND UPPER(trade_type)=?"
        params.append(str(trade_type).upper())
    query += " ORDER BY COALESCE(closed_at,opened_at) DESC,id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    rows = conn.execute(query, params).fetchall()
    if not rows:
        return "Loss diagnosis: no closed losing paper trades yet"
    exits: dict[str,int] = {}
    tags: dict[str,int] = {}
    recorded = 0
    for row in rows:
        action = str(row["last_action"] or "").upper()
        exit_tag = "STOP" if "STOP" in action else "FLIP" if "FLIP" in action else "TIME" if "TIME" in action else "OTHER"
        exits[exit_tag] = exits.get(exit_tag,0)+1
        try:
            features = json.loads(row["entry_features"] or "{}")
            if not isinstance(features,dict) or not features:
                continue
            recorded += 1
        except Exception:
            continue
        score = abs(int(features.get("score",0) or 0))
        flip = int(features.get("flip_risk",0) or 0)
        spread = float(features.get("spread",0) or 0)
        depth = float(features.get("depth",0) or 0)
        ask = float(features.get("ask",0) or 0)
        move1 = float(features.get("move1",0) or 0)
        move3 = float(features.get("move3",0) or 0)
        range_pos = float(features.get("range_position",50) or 50)
        checks = [
            ("weak votes <4",score<4),
            ("high flip risk ≥65",flip>=65),
            ("wide spread >1.5¢",spread>0.015),
            ("thin depth <$2k",depth<2000),
            ("expensive entry >$0.65",ask>0.65),
            ("1m/3m momentum conflict",move1*move3<=0),
            ("near range extreme",range_pos>=85 or range_pos<=15),
            ("second brain disagreed",features.get("second_brain_agrees") is False),
        ]
        for label,matched in checks:
            if matched:
                tags[label]=tags.get(label,0)+1
    exit_text=" · ".join(f"{key} {value}" for key,value in sorted(exits.items(),key=lambda kv:-kv[1])[:3])
    if recorded:
        tag_text=" · ".join(f"{key} {value}/{recorded}" for key,value in sorted(tags.items(),key=lambda kv:-kv[1])[:3])
        return f"Losses n={len(rows)} · exits: {exit_text}\nEntry patterns (may overlap, n={recorded}): {tag_text or 'no repeated filter pattern'}"
    return f"Losses n={len(rows)} · exits: {exit_text}\nEntry details: older trades have no saved feature snapshot; new trades will be analyzed."


def btc_forecast_score_text(conn: sqlite3.Connection) -> str:
    rows=conn.execute("SELECT outcome FROM btc_forecasts WHERE status='RESOLVED' AND outcome IN ('WIN','FLIP','LOSS') ORDER BY resolved_at ASC,market_id ASC,timeframe ASC").fetchall()
    wins=sum(r["outcome"]=="WIN" for r in rows); flips=sum(r["outcome"]=="FLIP" for r in rows); losses=sum(r["outcome"]=="LOSS" for r in rows)
    current=best=0
    for r in rows:
        if r["outcome"] in ("WIN","FLIP"): current+=1; best=max(best,current)
        else: current=0
    saved=conn.execute("SELECT state_value FROM bot_state WHERE state_key='btc_forecast_best_streak'").fetchone()
    best=max(best,int(saved["state_value"]) if saved else 0)
    conn.execute("INSERT INTO bot_state(state_key,state_value) VALUES('btc_forecast_best_streak',?) ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",(str(best),)); conn.commit()
    n=len(rows); rate=100*(wins+flips)/n if n else None
    return (f"FORECAST W/F/L **{wins}/{flips}/{losses}** · correct {rate:.1f}% · n={n}\n🔥 Current **{current}** · 🏆 Record **{best}**") if n else "Forecast W/F/L · waiting for first settled market"


def btc_snipe_score_text(conn: sqlite3.Connection) -> str:
    rows=conn.execute("SELECT outcome,features FROM btc_snipe_journal WHERE status='RESOLVED' AND outcome IN ('WIN','FLIP','LOSS') ORDER BY resolved_at ASC,id ASC").fetchall()
    wins=sum(r["outcome"]=="WIN" for r in rows); flips=sum(r["outcome"]=="FLIP" for r in rows); losses=sum(r["outcome"]=="LOSS" for r in rows)
    shadow_wins=shadow_losses=shadow_count=0
    for row in rows:
        try: features=json.loads(row["features"] or "{}")
        except Exception: features={}
        if features.get("streak_guard_blocked"):
            shadow_count+=1
            if row["outcome"] in ("WIN","FLIP"): shadow_wins+=1
            elif row["outcome"]=="LOSS": shadow_losses+=1
    current=best=0
    for r in rows:
        if r["outcome"] in ("WIN","FLIP"): current+=1; best=max(best,current)
        else: current=0
    saved=conn.execute("SELECT state_value FROM bot_state WHERE state_key='btc_snipe_best_streak'").fetchone()
    best=max(best,int(saved["state_value"]) if saved else 0)
    conn.execute("INSERT INTO bot_state(state_key,state_value) VALUES('btc_snipe_best_streak',?) ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",(str(best),)); conn.commit()
    n=len(rows); rate=100*(wins+flips)/n if n else None
    if not n: return "Snipe journal · waiting for first settled setup"
    shadow_text=(f" · guard-blocked shadow {shadow_wins}W/{shadow_losses}L n={shadow_count}" if shadow_count else "")
    return (f"SNIPE W/F/L **{wins}/{flips}/{losses}** · correct {rate:.1f}% · n={n}"
            f"{shadow_text}\n🎯 Current **{current}** · 🏆 Record **{best}**")
def btc_tracker_text(conn: sqlite3.Connection) -> str:
    five = btc_trade_tracker(conn, timeframe=5, limit=1000000)
    fifteen = btc_trade_tracker(conn, timeframe=15, limit=1000000)
    snipes = btc_trade_tracker(conn, timeframe=5, trade_type="SCALP", limit=1000000)
    def rate(stats: dict) -> str:
        return f"{stats['win_rate']:.0f}%W/{stats['loss_rate']:.0f}%L" if stats["win_rate"] is not None else "building sample"
    def record(stats: dict) -> str:
        return f"{stats['wins']}W/{stats['losses']}L · {rate(stats)} · n={stats['sample']}"
    return (
        f"BTC 5M: {record(five)}\nBTC 15M: {record(fifteen)}\n"
        f"⚡ SNIPE/SCALP 5M: {record(snipes)}\n"
        f"🔥 STREAK 5M: {five['current_win_streak']}W/{five['current_loss_streak']}L · best {five['best_win_streak']}\n"
        f"STREAK 15M: {fifteen['current_win_streak']}W/{fifteen['current_loss_streak']}L · best {fifteen['best_win_streak']}\n"
        f"SNIPE STREAK: {snipes['current_win_streak']}W/{snipes['current_loss_streak']}L · best {snipes['best_win_streak']}\n"
        f"{btc_forecast_score_text(conn)}\n{btc_snipe_score_text(conn)}"
    )


def btc_saved_loss_review_text(conn: sqlite3.Connection, minutes: int) -> str:
    rows=conn.execute("SELECT tags FROM btc_loss_reviews WHERE timeframe=? ORDER BY reviewed_at DESC LIMIT 20",(int(minutes),)).fetchall()
    tally={}
    for row in rows:
        try: tags=json.loads(row["tags"] or "[]")
        except Exception: tags=[]
        for tag in set(tags): tally[tag]=tally.get(tag,0)+1
    top=sorted(tally.items(),key=lambda kv:-kv[1])[:3]
    return f"n={len(rows)} · "+" · ".join(f"{tag} {count}/{len(rows)}" for tag,count in top) if rows else "building sample"


def btc_loss_report_text(conn: sqlite3.Connection) -> str:
    return (
        f"BTC 5M · {btc_loss_diagnosis(conn,5)[:280]}\n"
        f"BTC 15M · {btc_loss_diagnosis(conn,15)[:220]}\n"
        f"⚡ SNIPE 5M · {btc_loss_diagnosis(conn,5,'SCALP')[:280]}\n"
        f"🧠 SAVED LOSS PATTERNS · 5M {btc_saved_loss_review_text(conn,5)}"
    )


def recent_paper_performance(conn: sqlite3.Connection, limit: int = 20,
                             timeframe: Optional[int] = None) -> dict:
    """Summarize recent closed paper trades, optionally for one timeframe."""
    query = "SELECT realized_pnl FROM paper_trades WHERE status='CLOSED'"
    params: list[Any] = []
    if timeframe is not None:
        query += " AND timeframe=?"
        params.append(int(timeframe))
    query += " ORDER BY COALESCE(closed_at,opened_at) DESC, id DESC LIMIT ?"
    params.append(int(limit))
    rows = conn.execute(query, params).fetchall()
    count = len(rows)
    wins = sum(1 for row in rows if float(row["realized_pnl"] or 0.0) > 0)
    losses = sum(1 for row in rows if float(row["realized_pnl"] or 0.0) < 0)
    return {"count": count, "wins": wins, "losses": losses,
            "win_rate": (100.0 * wins / count) if count else None,
            "loss_rate": (100.0 * losses / count) if count else None}


def suggested_hold_window(minutes: int, score: int, flip: int) -> str:
    """A cautious review window, never a promise to hold until a target."""
    strength = abs(int(score))
    if strength < MIN_VOTES[minutes] or flip >= 60:
        return "WAIT · recheck in 30s"
    if minutes == 5:
        return "1–2 min · reassess every scan" if strength >= 4 and flip < 40 else "30–60s · reassess"
    return "3–5 min · reassess every scan" if strength >= 4 and flip < 40 else "1–2 min · reassess"


def scalp_fit_score(score: int, tech: dict, stats: dict) -> int:
    """Rank scalp conditions from indicators and liquidity; this is not a win rate."""
    side = "UP" if score > 0 else "DOWN"
    move1 = float(tech.get("move1", 0.0))
    move3 = float(tech.get("move3", 0.0))
    aligned = (move1 > 0 and move3 > 0) if side == "UP" else (move1 < 0 and move3 < 0)
    score_value = 35 + abs(int(score)) * 8
    score_value += 12 if aligned else -8
    score_value += 10 if float(stats.get("depth", 0)) >= 2000 else 0
    score_value += 8 if float(stats.get("spread", 1)) <= 0.015 else 0
    return max(0, min(95, int(score_value)))


def create_paper_trade(conn: sqlite3.Connection, market: dict, minutes: int, side: str,
                       token_id: str, ask: float, trade_type: str = "STANDARD",
                       entry_features: Optional[dict] = None) -> bool:
    if ask <= 0 or ask >= 1:
        return False
    quantity = PAPER_STAKE_USD / ask
    conn.execute(
        "INSERT INTO paper_trades(market_slug,timeframe,side,token_id,entry_price,quantity,remaining_quantity,opened_at,trade_type,entry_features) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (market.get("slug", ""), minutes, side, token_id, ask, quantity, quantity,
         utc_now().isoformat(), trade_type,
         json.dumps(entry_features or {}, separators=(",",":"), default=str)),
    )
    conn.commit()
    # No separate Discord entry post. The persistent dashboard displays the position.
    return True


def hold_and_flip(roi: float, score: int, position_side: str, imbalance: float) -> tuple[int, int]:
    aligned = score if position_side == "UP" else -score
    hold = max(0, min(100, 50 + aligned * 8 + int(imbalance * 15) + (8 if roi > 0 else -5 if roi < -0.04 else 0)))
    flip = max(0, min(100, 50 - aligned * 8 - int(imbalance * 15) + (15 if aligned < 0 else 0)))
    return hold, flip


# BTC Polymarket call-sign upgrade
# Paste this over the EXISTING manage_open_trades() function in btc_poly_bot_v2.py.
# It uses the bot's existing data, hold_and_flip(), SQLite fields and Discord sender.
# No new package, API key, or extra service is required.

def manage_open_trades(conn: sqlite3.Connection, tech: dict, minutes: Optional[int] = None) -> None:
    if minutes in (5, 15):
        rows = conn.execute("SELECT * FROM paper_trades WHERE status='OPEN' AND timeframe=?", (int(minutes),)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM paper_trades WHERE status='OPEN'").fetchall()
    for trade in rows:
        book = get_book(trade["token_id"])
        stats = book_stats(book) if book else None
        if not stats:
            continue
        bid = stats["bid"]
        entry = float(trade["entry_price"])
        if entry <= 0:
            continue
        roi = bid / entry - 1.0
        hold, flip = hold_and_flip(roi, int(tech["score"]), trade["side"], stats["imbalance"])
        range_position=tech.get("range_position")
        if range_position is not None and ((trade["side"]=="UP" and range_position>=90) or (trade["side"]=="DOWN" and range_position<=10)):
            flip=min(100,flip+10); hold=max(0,hold-10)
        qty = float(trade["remaining_quantity"])
        partial_taken = int(trade["partial_taken"])
        realized = float(trade["realized_pnl"])
        trade_type = str(trade["trade_type"] or "STANDARD").upper()
        position_side = trade["side"]
        market_side = tech.get("side", "NEUTRAL")

        if market_side == "NEUTRAL" or int(tech["score"]) == 0:
            call = "⚪ WAIT"
        elif market_side != position_side and abs(int(tech["score"])) >= 2:
            call = f"🔄 FLIP RISK — {market_side}"
        else:
            call = "🟢 UP LEAN" if market_side == "UP" else "🔴 DOWN LEAN"

        if trade_type == "SCALP":
            target = entry * (1.0 + SCALP_TAKE_PROFIT)
            stop = entry * (1.0 - SCALP_STOP_LOSS)
            opened = datetime.fromisoformat(str(trade["opened_at"]).replace("Z", "+00:00"))
            age_seconds = max(0, (utc_now() - opened).total_seconds())
            action = "HOLD SCALP"
            if roi >= SCALP_TAKE_PROFIT:
                action = "🎯 SCALP TARGET — EXIT 100%"
            elif roi <= -SCALP_STOP_LOSS:
                action = "🛑 SCALP STOP — EXIT 100%"
            elif flip >= 75 or (market_side not in (position_side, "NEUTRAL") and abs(int(tech["score"])) >= 2):
                action = "🔄 SCALP FLIP WARNING — EXIT 100%"
            elif age_seconds >= SCALP_MAX_HOLD_SECONDS:
                action = "⏱ SCALP TIME EXIT — EXIT 100%"
            close_qty = qty if "EXIT 100%" in action else 0.0
            partial_target = target
            full_target = target
            protective_stop = stop
            sell_line = f"<b>Current sell bid:</b> ${bid:.3f}"
            action_label = action
        else:
            # Standard directional calls prioritize the call and percentage exits.
            # Snipe/flip-watch readings are informational; they do not close a position
            # by themselves. A strong confirmed reversal remains a protective exit.
            partial_target = entry * 1.04
            full_target = entry * 1.10
            protective_stop = entry * 0.95
            next_target = full_target if partial_taken else partial_target
            action = "HOLD TO TARGET"
            close_qty = 0.0
            if roi <= -0.05:
                action, close_qty = "🛑 STOP LOSS -5% / EXIT 100%", qty
            elif roi >= 0.10:
                action, close_qty = "🎯 PROFIT TARGET +10% / EXIT 100%", qty
            elif (market_side != position_side and abs(int(tech["score"])) >= 4
                  and stats["imbalance"] * (1 if market_side == "UP" else -1) >= 0.10):
                action, close_qty = "🔄 STRONG CONFIRMED REVERSAL / EXIT 100%", qty
            elif roi >= 0.04 and not partial_taken:
                action, close_qty = "🟠 PROFIT +4% / SELL 50% · HOLD REST TO +10%", qty / 2.0
            sell_line = f"<b>Next sell target:</b> ${full_target if partial_taken else partial_target:.3f}"
            action_label = action

        if close_qty > 0:
            realized += (bid - entry) * close_qty
            qty -= close_qty
            closed = qty <= 0.000001
            if closed:
                qty, status, closed_at = 0.0, "CLOSED", utc_now().isoformat()
            else:
                status, closed_at = "OPEN", None
            if "SELL 50%" in action:
                partial_taken = 1
            conn.execute(
                "UPDATE paper_trades SET remaining_quantity=?,realized_pnl=?,status=?,partial_taken=?,last_action=?,closed_at=? WHERE id=?",
                (qty, realized, status, partial_taken, action, closed_at, trade["id"]),
            )
            conn.commit()
            sell_line = f"<b>Simulated exit bid:</b> ${bid:.3f}"

        if action != trade["last_action"]:
            conn.execute("UPDATE paper_trades SET last_action=? WHERE id=?", (action, trade["id"]))
            conn.commit()



def record_btc_snipe(conn: sqlite3.Connection, market: dict, minutes: int,
                       side: str, entry: float, features: dict) -> None:
    """Save every qualified snipe once, whether or not a paper position opens."""
    market_id=str(market.get("id") or "")
    if not market_id or side not in ("UP","DOWN") or not 0<float(entry)<1: return
    conn.execute("INSERT OR IGNORE INTO btc_snipe_journal(market_id,market_slug,timeframe,side,entry_price,features,created_at) VALUES(?,?,?,?,?,?,?)",
        (market_id,str(market.get("slug") or market_slug(minutes)),int(minutes),side,float(entry),
         json.dumps(features,separators=(",",":"),default=str),utc_now().isoformat()))
    conn.commit()


def resolve_btc_snipes(conn: sqlite3.Connection) -> None:
    """Resolve saved snipes and credit a FLIP only when the final forecast corrected direction."""
    stamp=time.time()
    # Resolve a small stale-first batch each cycle. A large historical backlog
    # must never hold the live BTC dashboards hostage behind serial HTTP calls.
    rows=conn.execute("SELECT * FROM btc_snipe_journal WHERE status='OPEN' ORDER BY last_check ASC,id ASC LIMIT 2").fetchall()
    for row in rows:
        try:
            if stamp-float(row["last_check"] or 0)<180: continue
            conn.execute("UPDATE btc_snipe_journal SET last_check=? WHERE id=?",(stamp,row["id"])); conn.commit()
            response=SESSION.get(f"{GAMMA}/markets/{row['market_id']}",timeout=5)
            response.raise_for_status()
            data=response.json()
            if not isinstance(data,dict) or not data.get("closed"): continue
            outs=parse_list(data.get("outcomes")); prices=parse_list(data.get("outcomePrices"))
            mapping={str(name).lower():float(price) for name,price in zip(outs,prices)}
            winning="UP" if mapping.get("up",mapping.get("yes",0))>=0.99 else ("DOWN" if mapping.get("down",mapping.get("no",0))>=0.99 else None)
            if not winning: continue
            forecast=conn.execute("SELECT current_side,flip_count FROM btc_forecasts WHERE market_id=? AND timeframe=?",(row["market_id"],row["timeframe"])).fetchone()
            final_side=str(forecast["current_side"]) if forecast else str(row["side"])
            flips=int(forecast["flip_count"] or 0) if forecast else 0
            outcome="WIN" if str(row["side"])==winning else ("FLIP" if final_side==winning and flips>0 else "LOSS")
            if outcome=="LOSS":
                try: sf=json.loads(row["features"] or "{}")
                except Exception: sf={}
                tags=[]
                if abs(int(sf.get("score",0) or 0))<4: tags.append("weak votes <4")
                if int(sf.get("flip_risk",0) or 0)>=65: tags.append("high flip risk >=65")
                if float(sf.get("spread",0) or 0)>0.015: tags.append("wide spread >1.5c")
                if float(sf.get("depth",0) or 0)<2000: tags.append("thin depth <$2k")
                if float(sf.get("ask",0) or 0)>0.65: tags.append("expensive entry >$0.65")
                if float(sf.get("move1",0) or 0)*float(sf.get("move3",0) or 0)<=0: tags.append("momentum conflict")
                rp=float(sf.get("range_position",50) or 50)
                if rp>=85 or rp<=15: tags.append("near range extreme")
                conn.execute("INSERT OR IGNORE INTO btc_loss_reviews(trade_id,timeframe,trade_type,tags,reviewed_at) VALUES(?,?,?,?,?)",
                    (-int(row["id"]),int(row["timeframe"]),"SNIPE",json.dumps(tags),utc_now().isoformat()))
            conn.execute("UPDATE btc_snipe_journal SET status='RESOLVED',outcome=?,winning_side=?,resolved_at=? WHERE id=?",
                (outcome,winning,utc_now().isoformat(),row["id"])); conn.commit()
            print(f"BTC snipe settled: {row['timeframe']}m {outcome} · {row['side']} -> {winning}",flush=True)
        except Exception as exc: print(f"BTC snipe resolve error: {type(exc).__name__}: {exc}",flush=True)


def btc_snipe_streak_guard(conn: sqlite3.Connection, tech: dict, brain: dict, ask: float) -> dict:
    """Tighten snipe selection after losses and protect winning streaks."""
    rows=conn.execute("SELECT outcome FROM btc_snipe_journal WHERE status='RESOLVED' AND outcome IN ('WIN','FLIP','LOSS') ORDER BY resolved_at DESC,id DESC LIMIT 20").fetchall()
    wins=sum(r["outcome"] in ("WIN","FLIP") for r in rows); losses=sum(r["outcome"]=="LOSS" for r in rows)
    current_loss=current_win=0
    for r in rows:
        if r["outcome"]=="LOSS" and current_win==0: current_loss+=1
        elif r["outcome"] in ("WIN","FLIP") and current_loss==0: current_win+=1
        else: break
    recovery=btc_streak_guard(conn,5,"SCALP")["forecast_recovery_wins"]
    score=abs(int(tech.get("score",0) or 0)); risk=int(brain.get("flip_risk",95)); reasons=[]
    if current_loss>=2 and recovery<2: reasons.append(f"{current_loss} snipe losses; wait for 2 forecast wins ({recovery}/2)")
    elif current_loss==1 and (score<4 or risk>50): reasons.append("after a snipe loss require 4/5 votes and flip risk <=50")
    if current_win>=3 and (score<4 or risk>45 or ask>0.65): reasons.append("protecting 3+ snipe wins; skip weak/late setup")
    if len(rows)>=12 and wins/(wins+losses)<0.50 and recovery<2: reasons.append("recent snipe results below 50%; learning pause")
    return {"sample":len(rows),"wins":wins,"losses":losses,"current_win_streak":current_win,"current_loss_streak":current_loss,"blocked":bool(reasons),"reasons":reasons}


def scan_scalp(conn: sqlite3.Connection, tech: dict) -> None:
    """Find selective short-horizon 5m contract scalps; paper trade only."""
    market = get_market(5)
    if not market:
        return
    slug = str(market.get("slug") or market_slug(5))
    side = str(tech.get("side", "NEUTRAL"))
    score = int(tech.get("score", 0))
    if side not in ("UP", "DOWN") or abs(score) < SCALP_MIN_VOTES:
        return
    move1 = float(tech.get("move1", 0.0))
    move3 = float(tech.get("move3", 0.0))
    rsi_value = float(tech.get("rsi", 50.0))
    momentum_ok = (move1 > 0 and move3 > 0.035) if side == "UP" else (move1 < 0 and move3 < -0.035)
    rsi_ok = (48 <= rsi_value <= 70) if side == "UP" else (30 <= rsi_value <= 52)
    remaining = seconds_remaining(5)
    if not (SCALP_MIN_SECONDS_LEFT <= remaining <= SCALP_MAX_SECONDS_LEFT and momentum_ok and rsi_ok):
        return
    tokens = outcome_tokens(market)
    token_id = tokens.get(side)
    if not token_id:
        return
    book = get_book(token_id)
    stats = book_stats(book) if book else None
    if not stats:
        return
    ask, bid = stats["ask"], stats["bid"]
    register_live_tokens(list(tokens.values()))
    scalp_flow = live_flow_snapshot(token_id, seconds=5)
    scalp_exchange = exchange_snapshot("BTC", seconds=5)
    scalp_coinbase = coinbase_snapshot("BTC", seconds=10)
    scalp_peer_context = jarvis_peer_context("BTC", 5)
    scalp_opinion = second_opinion(tech, stats, conn=conn, minutes=5, slug=slug, trade_type="SCALP",
                                   flow=scalp_flow, exchange=scalp_exchange, coinbase=scalp_coinbase,
                                   peer_context=scalp_peer_context)
    if not scalp_opinion["agrees"]:
        return
    scalp_streak = btc_streak_guard(conn, 5, "SCALP")
    scalp_stats = scalp_streak["trades"]
    scalp_losses = scalp_stats["current_loss_streak"]
    scalp_flip = int(scalp_opinion.get("flip_risk",100))
    if scalp_losses >= 2 and scalp_streak["forecast_recovery_wins"] < 2:
        print(f"BTC 5m scalp streak guard: {scalp_losses} snipe losses; waiting for 2 forecast wins.")
        return
    if scalp_losses == 1 and (abs(score) < 4 or scalp_flip > 50):
        print("BTC 5m scalp streak guard: after one snipe loss require 4/5 votes and flip risk <=50.")
        return
    if scalp_stats["current_win_streak"] >= 3 and (abs(score) < 4 or scalp_flip > 45 or ask > 0.65):
        print("BTC 5m scalp streak protection: preserving 3+ wins; skip weak/late setup.")
        return
    filters_ok = (
        SCALP_MIN_ASK <= ask <= SCALP_MAX_ASK
        and stats["spread"] <= SCALP_MAX_SPREAD
        and stats["depth"] >= SCALP_MIN_DEPTH_USD
    )
    if not filters_ok:
        return
    snipe_guard=btc_snipe_streak_guard(conn,tech,scalp_opinion,ask)
    # Journal every qualified snipe setup before the streak guard. Blocked setups
    # become shadow outcomes, so the BTC brain can measure whether its protection
    # correctly avoided a loss or skipped a winner instead of learning only from
    # entries it already allowed.
    record_btc_snipe(conn,market,5,side,ask,{
        "score":score,"rsi":rsi_value,"move1":move1,"move3":move3,
        "range_position":tech.get("range_position"),"ask":ask,"bid":bid,
        "spread":stats["spread"],"depth":stats["depth"],"imbalance":stats["imbalance"],
        "second_brain_agrees":bool(scalp_opinion["agrees"]),"second_brain_side":scalp_opinion["side"],
        "flip_risk":scalp_flip,"remaining_seconds":remaining,
        "streak_guard_blocked":bool(snipe_guard["blocked"]),
        "streak_guard_reasons":snipe_guard.get("reasons",[])
    })
    if snipe_guard["blocked"]:
        print("BTC snipe streak protection: "+"; ".join(snipe_guard["reasons"]),flush=True)
        return
    # A setup score ranks agreement of independent filters; it is not a win probability.
    setup_score = min(95, 45 + abs(score)*7 + min(12, abs(move3)*100) + (8 if stats["imbalance"] * (1 if side == "UP" else -1) > 0 else 0))
    target = ask * (1.0 + SCALP_TAKE_PROFIT)
    stop = ask * (1.0 - SCALP_STOP_LOSS)
    conn.execute(
        "INSERT OR IGNORE INTO scalp_signals(market_slug,side,entry_price,target_price,stop_price,setup_score,created_at) VALUES(?,?,?,?,?,?,?)",
        (slug, side, ask, target, stop, setup_score, utc_now().isoformat()),
    )
    conn.commit()
    # Scalp setups are reflected in the dashboard, not sent as separate posts.
    # Reuse the existing conservative daily caps and stake. Avoid duplicate entries in the same 5m market.
    already = conn.execute(
        "SELECT 1 FROM paper_trades WHERE market_slug=? AND side=? AND trade_type='SCALP' LIMIT 1",
        (slug, side),
    ).fetchone()
    if already:
        return
    if daily_closed_pnl(conn) <= -MAX_DAILY_PAPER_LOSS_USD or entries_today(conn) >= MAX_DAILY_ENTRIES:
        return
    if open_trade_count(conn) >= MAX_OPEN_PAPER_TRADES:
        return
    scalp_features = {
        "score":score,"rsi":rsi_value,"move1":move1,"move3":move3,
        "range_position":tech.get("range_position"),"ask":ask,"bid":bid,
        "spread":stats["spread"],"depth":stats["depth"],
        "imbalance":stats["imbalance"],"second_brain_agrees":bool(scalp_opinion["agrees"]),
        "second_brain_side":scalp_opinion["side"],
        "flip_risk":int(scalp_opinion.get("flip_risk",0)),
        "setup_score":setup_score,"remaining_seconds":remaining
    }
    create_paper_trade(conn, market, 5, side, token_id, ask, "SCALP", scalp_features)


def dashboard_text(conn: sqlite3.Connection) -> str:
    open_count = open_trade_count(conn)
    pnl = daily_closed_pnl(conn)
    last = conn.execute("SELECT side,setup_score,entry_price,target_price FROM scalp_signals ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        score = int(last["setup_score"] or 0)
        scalp = (f"⚡ LAST SCALP: <b>{last['side']}</b> · {score}/100\n"
                 f"<code>{gauge_bar(score)}</code>\nIN ${last['entry_price']:.3f} → TP ${last['target_price']:.3f}")
    else:
        scalp = "⚡ SCALP: <b>NO QUALIFIED SETUP</b>"
    pnl_icon = "🟢" if pnl >= 0 else "🔴"
    return ("<b>₿ BTC SIGNAL DESK</b>\n"
            f"🧪 PAPER · 📂 OPEN {open_count} · {pnl_icon} P/L ${pnl:+.2f}\n\n"
            f"{scalp}\n\n"
            "<i>Scores are heuristic gauges, not win probabilities.</i>")


def scalps_text(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT * FROM scalp_signals ORDER BY id DESC LIMIT 5").fetchall()
    if not rows:
        body = "<b>NO QUALIFIED SETUPS</b>\nWaiting for filters to align."
    else:
        cards = []
        for r in rows:
            score = int(r["setup_score"] or 0)
            icon = "🟢" if r["side"] == "UP" else "🔴"
            cards.append(f"<b>{icon} {r['side']} · {score}/100</b>\n"
                         f"<code>{gauge_bar(score)}</code>\n"
                         f"IN ${r['entry_price']:.3f} · TP ${r['target_price']:.3f} · SL ${r['stop_price']:.3f}")
        body = "\n\n".join(cards)
    return "<b>⚡ SCALP RADAR</b>\n" + body + "\n\n<i>Setup score ≠ win probability.</i>"


def positions_text(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT * FROM paper_trades WHERE status='OPEN' ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        body = "<b>NO OPEN POSITIONS</b>\nStanding by."
    else:
        cards = []
        for r in rows:
            kind = "⚡ SCALP" if r["trade_type"] == "SCALP" else "📈 STANDARD"
            cards.append(f"<b>{kind} · {r['timeframe']}m {r['side']}</b>\n"
                         f"IN ${r['entry_price']:.3f} · LEFT {r['remaining_quantity']:.3f} shares")
        body = "\n\n".join(cards)
    return "<b>📂 OPEN POSITIONS</b>\n" + body




def record_btc_forecast(conn: sqlite3.Connection, market: dict, minutes: int, tech: dict) -> None:
    """Record a market-window forecast and debounce rapid direction noise."""
    market_id = str(market.get("id") or "")
    side = str(tech.get("side", "NEUTRAL"))
    if not market_id or side not in ("UP", "DOWN"):
        return
    stamp = time.time()
    slug = str(market.get("slug") or market_slug(minutes))
    features = json.dumps({key: tech.get(key) for key in
                           ("score", "chart_score", "market_score", "combined_score",
                            "timeframe", "rsi", "move1", "move3", "move10",
                            "horizon_move_pct", "vol_ratio", "range_position", "last_price")})
    row = conn.execute(
        "SELECT * FROM btc_forecasts WHERE market_id=? AND timeframe=?",
        (market_id, minutes),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT OR IGNORE INTO btc_forecasts(market_id,market_slug,timeframe,initial_side,current_side,features,created_at,last_seen) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (market_id, slug, minutes, side, side, features, utc_now().isoformat(), stamp),
        )
    else:
        current = str(row["current_side"])
        pending = str(row["pending_side"] or "")
        pending_since = float(row["pending_since"] or 0)
        flips = int(row["flip_count"] or 0)
        if side == current:
            pending, pending_since = "", 0.0
        elif pending != side:
            pending, pending_since = side, stamp
        elif stamp - pending_since >= 9.0:
            current = side
            flips += 1
            pending, pending_since = "", 0.0
            print(f"BTC forecast flip confirmed: {minutes}m {row['current_side']} -> {side} · flips={flips}", flush=True)
        conn.execute(
            "UPDATE btc_forecasts SET current_side=?,pending_side=?,pending_since=?,flip_count=?,features=?,last_seen=? "
            "WHERE market_id=? AND timeframe=?",
            (current, pending, pending_since, flips, features, stamp, market_id, minutes),
        )
    conn.commit()


def resolve_btc_forecasts(conn: sqlite3.Connection) -> None:
    """Resolve expired BTC forecasts from Polymarket's final market outcome."""
    stamp = time.time()
    # Process only a tiny stale-first batch so a long resolution backlog
    # cannot delay the next live call or dashboard refresh.
    rows = conn.execute(
        "SELECT * FROM btc_forecasts WHERE status='OPEN' ORDER BY last_check ASC,last_seen ASC LIMIT 20"
    ).fetchall()
    processed = 0
    for row in rows:
        try:
            try:
                market_start = int(str(row["market_slug"]).rsplit("-", 1)[1])
            except Exception:
                continue
            if stamp < market_start + int(row["timeframe"]) * 60 + 12:
                continue
            if stamp - float(row["last_check"] or 0) < 120:
                continue
            if processed >= 2:
                break
            processed += 1
            conn.execute(
                "UPDATE btc_forecasts SET last_check=? WHERE market_id=? AND timeframe=?",
                (stamp, row["market_id"], row["timeframe"]),
            )
            conn.commit()
            response = SESSION.get(f"{GAMMA}/markets/{row['market_id']}", timeout=5)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not data.get("closed"):
                continue
            outcomes = parse_list(data.get("outcomes"))
            prices = parse_list(data.get("outcomePrices"))
            mapping = {str(name).lower(): float(price) for name, price in zip(outcomes, prices)}
            winning = "UP" if mapping.get("up", mapping.get("yes", 0)) >= 0.99 else (
                "DOWN" if mapping.get("down", mapping.get("no", 0)) >= 0.99 else None
            )
            if not winning:
                continue
            correct = str(row["current_side"]) == winning
            outcome = "FLIP" if correct and int(row["flip_count"] or 0) > 0 else (
                "WIN" if correct else "LOSS"
            )
            conn.execute(
                "UPDATE btc_forecasts SET status='RESOLVED',outcome=?,winning_side=?,resolved_at=? "
                "WHERE market_id=? AND timeframe=?",
                (outcome, winning, utc_now().isoformat(), row["market_id"], row["timeframe"]),
            )
            conn.commit()
            jarvis_publish({
                "bot":"btc","asset":"BTC","timeframe":int(row["timeframe"]),
                "event_type":"settled_outcome","side":winning,
                "initial_side":str(row["initial_side"] or row["current_side"]),
                "score":0,"market_score":0,"flip_risk":50,
                "outcome":outcome,
                "features":{"flip_count":int(row["flip_count"] or 0)}
            },force=True)
            print(f"BTC forecast resolved: {row['timeframe']}m {outcome} · flips={row['flip_count']}", flush=True)
        except Exception as exc:
            print(f"BTC forecast resolve error: {type(exc).__name__}: {exc}", flush=True)
    resolve_btc_snipes(conn)


def btc_forecast_learning(conn: Optional[sqlite3.Connection], minutes: int) -> dict:
    """Summarize resolved forecast accuracy and market-window churn."""
    if conn is None:
        return {"sample": 0, "wins": 0, "losses": 0, "flips": 0, "correct_flips": 0,
                "win_rate": None, "flip_rate": 0.0, "caution": False, "pause": False}
    rows = conn.execute(
        "SELECT outcome,flip_count FROM btc_forecasts WHERE timeframe=? AND status='RESOLVED' "
        "ORDER BY resolved_at DESC LIMIT 24", (minutes,)
    ).fetchall()
    sample = len(rows)
    wins = sum(row["outcome"] == "WIN" for row in rows)
    losses = sum(row["outcome"] == "LOSS" for row in rows)
    flips = sum(int(row["flip_count"] or 0) > 0 or row["outcome"] == "FLIP" for row in rows)
    correct_flips = sum(row["outcome"] == "FLIP" for row in rows)
    decisive = wins + correct_flips + losses
    win_rate = (100.0 * (wins + correct_flips) / decisive) if decisive else None
    flip_rate = flips / sample if sample else 0.0
    caution = sample >= 8 and ((win_rate is not None and win_rate < 50.0) or flip_rate >= 0.35)
    pause = sample >= 12 and ((win_rate is not None and win_rate < 40.0) or flip_rate >= 0.50)
    return {"sample": sample, "wins": wins, "losses": losses, "flips": flips,
            "correct_flips": correct_flips, "win_rate": win_rate, "flip_rate": flip_rate,
            "caution": caution, "pause": pause}


def record_btc_loss_reviews(conn: sqlite3.Connection) -> None:
    """Persist a post-loss review so repeated mistakes tighten future calls."""
    rows=conn.execute(
        "SELECT id,timeframe,trade_type,last_action,entry_features FROM paper_trades "
        "WHERE status='CLOSED' AND realized_pnl<0 AND id NOT IN "
        "(SELECT trade_id FROM btc_loss_reviews) ORDER BY id"
    ).fetchall()
    for row in rows:
        try:
            f=json.loads(row["entry_features"] or "{}")
            if not isinstance(f,dict): f={}
        except Exception: f={}
        tags=[]
        if abs(int(f.get("score",0) or 0))<4: tags.append("weak votes <4")
        if int(f.get("flip_risk",0) or 0)>=65: tags.append("high flip risk >=65")
        if float(f.get("spread",0) or 0)>0.015: tags.append("wide spread >1.5c")
        if float(f.get("depth",0) or 0)<2000: tags.append("thin depth <$2k")
        if float(f.get("ask",0) or 0)>0.65: tags.append("expensive entry >$0.65")
        if float(f.get("move1",0) or 0)*float(f.get("move3",0) or 0)<=0: tags.append("momentum conflict")
        rp=float(f.get("range_position",50) or 50)
        if rp>=85 or rp<=15: tags.append("near range extreme")
        if f.get("second_brain_agrees") is False: tags.append("second brain disagreed")
        if "FLIP" in str(row["last_action"] or "").upper(): tags.append("exit after reversal")
        conn.execute("INSERT OR IGNORE INTO btc_loss_reviews(trade_id,timeframe,trade_type,tags,reviewed_at) VALUES(?,?,?,?,?)",
            (row["id"],int(row["timeframe"]),str(row["trade_type"] or "STANDARD"),json.dumps(tags),utc_now().isoformat()))
    conn.commit()


def btc_loss_pattern_guard(conn: Optional[sqlite3.Connection], minutes: int,
                           tech: dict, stats: Optional[dict], current_flip_risk: int,
                           trade_type: str = "STANDARD") -> dict:
    """Block a repeated condition only after it appears in multiple saved losing reviews."""
    if conn is None: return {"sample":0,"active":[],"block":False}
    review_type=str(trade_type).upper()
    # Snipe journal losses are labeled SNIPE; include them in SCALP learning
    # so the short-horizon guard actually learns from resolved snipe outcomes.
    if review_type=="SCALP":
        rows=conn.execute("SELECT tags FROM btc_loss_reviews WHERE timeframe=? AND UPPER(trade_type) IN ('SCALP','SNIPE') ORDER BY reviewed_at DESC LIMIT 20",
            (int(minutes),)).fetchall()
    else:
        rows=conn.execute("SELECT tags FROM btc_loss_reviews WHERE timeframe=? AND UPPER(trade_type)=? ORDER BY reviewed_at DESC LIMIT 20",
            (int(minutes), review_type)).fetchall()
    tally={}
    for row in rows:
        try: tags=json.loads(row["tags"] or "[]")
        except Exception: tags=[]
        for tag in set(tags): tally[tag]=tally.get(tag,0)+1
    score=abs(int(tech.get("score",0) or 0))
    move1=float(tech.get("move1",0) or 0); move3=float(tech.get("move3",0) or 0)
    rp=float(tech.get("range_position",50) or 50)
    current={
        "weak votes <4":score<4,
        "high flip risk >=65":int(current_flip_risk)>=65,
        "wide spread >1.5c":bool(stats and float(stats.get("spread",0) or 0)>0.015),
        "thin depth <$2k":bool(stats and float(stats.get("depth",0) or 0)<2000),
        "expensive entry >$0.65":bool(stats and float(stats.get("ask",0) or 0)>0.65),
        "momentum conflict":move1*move3<=0,
        "near range extreme":rp>=85 or rp<=15,
    }
    active=[tag for tag,matched in current.items() if matched and tally.get(tag,0)>=3]
    block=len(rows)>=5 and any(tally.get(tag,0)>=4 for tag in active)
    return {"sample":len(rows),"active":active,"counts":{tag:tally.get(tag,0) for tag in active},"block":block}


def second_opinion(tech: dict, stats: Optional[dict] = None,
                   conn: Optional[sqlite3.Connection] = None, minutes: int = 5,
                   slug: Optional[str] = None, trade_type: str = "STANDARD",
                   flow: Optional[dict] = None, exchange: Optional[dict] = None,
                   coinbase: Optional[dict] = None, peer_context: Optional[dict] = None) -> dict:
    """Second-brain challenge: momentum, book pressure, exhaustion and resolved memory."""
    move1 = float(tech.get("fast_move_pct", tech.get("move1", 0.0)))
    move3 = float(tech.get("mid_move_pct", tech.get("move3", 0.0)))
    move10 = float(tech.get("horizon_move_pct", tech.get("move10", 0.0)))
    score = 0
    score += 1 if move1 > 0.015 else -1 if move1 < -0.015 else 0
    score += 1 if move3 > 0.025 else -1 if move3 < -0.025 else 0
    score += 1 if move10 > 0.04 else -1 if move10 < -0.04 else 0
    imbalance = float(stats.get("imbalance", 0.0)) if stats else 0.0
    primary_sign = 1 if str(tech.get("side","")).upper()=="UP" else -1
    if stats:
        # Polymarket book depth is for the selected UP or DOWN outcome token.
        # Align its pressure with the selected contract before scoring direction.
        selected_book_pressure = imbalance * primary_sign
        score += 1 if selected_book_pressure > 0.12 else -1 if selected_book_pressure < -0.12 else 0
    live_sources = {"polymarket": "STALE / ABSTAIN", "binance": "STALE / ABSTAIN", "coinbase": "STALE / ABSTAIN"}
    peer_context = peer_context or {}
    peer_score = int(peer_context.get("score",0) or 0)
    if peer_score:
        score += 1 if peer_score>0 else -1
        live_sources["peer"] = f"FRESH {peer_context.get('side','WAIT')} · {len(peer_context.get('sources',[]))} bot source(s)"
    else:
        live_sources["peer"] = "NO FRESH PEER VERDICT"
    peer_history_notes=[]
    for peer_bot,history in (peer_context.get("history") or {}).items():
        if int(history.get("sample",0) or 0)>=10 and history.get("win_rate") is not None:
            rate=float(history["win_rate"])
            if rate>=60: peer_history_notes.append(f"{peer_bot} shared record {rate:.0f}% across {history['sample']} settled calls")
            elif rate<45: peer_history_notes.append(f"{peer_bot} shared record weak at {rate:.0f}% across {history['sample']} calls")
    brain_records=[row for row in peer_context.get("brain_history",[]) if int(row.get("sample",0) or 0)>=50 and row.get("win_rate") is not None]
    if brain_records:
        strongest=max(brain_records,key=lambda row:float(row.get("win_rate",0) or 0))
        weakest=min(brain_records,key=lambda row:float(row.get("win_rate",0) or 0))
        if float(strongest.get("win_rate",0) or 0)>=65:
            peer_history_notes.append(f"best archived sub-brain {strongest.get('brain')} {float(strongest['win_rate']):.1f}% ({int(strongest['sample'])} calls)")
        if float(weakest.get("win_rate",0) or 0)<45:
            peer_history_notes.append(f"weak archived sub-brain {weakest.get('brain')} {float(weakest['win_rate']):.1f}% ({int(weakest['sample'])} calls)")
    flow = flow or {}; exchange = exchange or {}; coinbase = coinbase or {}
    # Polymarket live contract tape: only fresh prints on the selected outcome count.
    flow_age, quote_age = flow.get("trade_age"), flow.get("quote_age")
    try:
        flow_fresh = bool(flow.get("stream_connected")) and int(flow.get("trade_count",0) or 0)>=3 and flow_age is not None and float(flow_age)<=3 and quote_age is not None and float(quote_age)<=5
    except (TypeError,ValueError):
        flow_fresh = False
    if flow_fresh:
        flow_net = float(flow.get("net_flow_pct",0) or 0)
        flow_move = flow.get("trade_move_pct")
        if flow_net >= 15 and (flow_move is None or float(flow_move)*primary_sign >= 0):
            score += primary_sign; live_sources["polymarket"] = f"FRESH SUPPORT {flow_net:+.0f}%"
        elif flow_net <= -15:
            score -= primary_sign; live_sources["polymarket"] = f"FRESH OPPOSES {flow_net:+.0f}%"
        else:
            live_sources["polymarket"] = f"FRESH NEUTRAL {flow_net:+.0f}%"
    # Binance spot aggressor flow and validated order-book pressure.
    try:
        ex_fresh = bool(exchange.get("stream_connected")) and int(exchange.get("trade_count",0) or 0)>=4 and all(x is not None and float(x)<=3 for x in (exchange.get("trade_age"),exchange.get("book_age"),exchange.get("quote_age")))
    except (TypeError,ValueError):
        ex_fresh = False
    if ex_fresh:
        ex_net = float(exchange.get("net_flow_pct",0) or 0)
        ex_book = float(exchange.get("validated_imbalance",exchange.get("imbalance",0)) or 0)
        if ex_net >= 12 and ex_book >= 0.04: score += 1; live_sources["binance"] = f"FRESH UP {ex_net:+.0f}% / {ex_book:+.2f}"
        elif ex_net <= -12 and ex_book <= -0.04: score -= 1; live_sources["binance"] = f"FRESH DOWN {ex_net:+.0f}% / {ex_book:+.2f}"
        else: live_sources["binance"] = f"FRESH MIXED {ex_net:+.0f}% / {ex_book:+.2f}"
    # Independent Coinbase flow is a separate exchange check, not a duplicate vote
    # from the Polymarket outcome book.
    cb_fresh = bool(coinbase.get("available")) and bool(coinbase.get("fresh")) and int(coinbase.get("trade_count",0) or 0)>=3
    if cb_fresh:
        cb_net = coinbase.get("net_flow_pct"); cb_book = coinbase.get("imbalance")
        if cb_net is not None and cb_book is not None:
            cb_net, cb_book = float(cb_net), float(cb_book)
            if cb_net >= 12 and cb_book >= 0.03: score += 1; live_sources["coinbase"] = f"FRESH UP {cb_net:+.0f}% / {cb_book:+.2f}"
            elif cb_net <= -12 and cb_book <= -0.03: score -= 1; live_sources["coinbase"] = f"FRESH DOWN {cb_net:+.0f}% / {cb_book:+.2f}"
            else: live_sources["coinbase"] = f"FRESH MIXED {cb_net:+.0f}% / {cb_book:+.2f}"
    range_position = tech.get("range_position")
    if range_position is not None:
        if range_position >= 90:
            score -= 1
        elif range_position <= 10:
            score += 1
    side = "UP" if score >= 2 else "DOWN" if score <= -2 else "WAIT"
    primary = str(tech.get("side", "NEUTRAL"))
    agrees = side == primary and primary in ("UP", "DOWN")
    memory = btc_forecast_learning(conn, minutes)
    market_flips = 0
    if conn is not None and slug:
        row = conn.execute(
            "SELECT flip_count FROM btc_forecasts WHERE market_slug=? AND timeframe=? AND status='OPEN'",
            (slug, minutes),
        ).fetchone()
        market_flips = int(row["flip_count"] or 0) if row else 0
    risk = 30
    if side != primary:
        risk += 22
    if move1 * move3 < 0:
        risk += 12
    if (primary == "UP" and float(tech.get("rsi", 50)) >= 72) or (
        primary == "DOWN" and float(tech.get("rsi", 50)) <= 28
    ):
        risk += 12
    if range_position is not None and ((primary == "UP" and range_position >= 90) or
                                      (primary == "DOWN" and range_position <= 10)):
        risk += 10
    if stats and imbalance * (1 if primary == "UP" else -1) < -0.10:
        risk += 12
    risk += min(20, market_flips * 7)
    risk += min(15, int(memory["flip_rate"] * 30))
    risk = max(5, min(95, risk))
    loss_guard=btc_loss_pattern_guard(conn,minutes,tech,stats,risk,trade_type=trade_type)
    risk=max(5,min(95,risk+min(24,8*len(loss_guard["active"]))))
    if market_flips >= 2: agrees = False
    if memory["pause"] or loss_guard["block"]: agrees = False
    if memory["caution"] and score < 3: agrees = False
    label = "CONFIRMED" if agrees else (
        "CHOPPY WINDOW · WAIT" if market_flips >= 2 else
        "LOSS-PATTERN PAUSE · WAIT" if loss_guard["block"] else
        "LEARNING PAUSE · WAIT" if memory["pause"] else "DISAGREEMENT / WAIT"
    )
    loss_text=(" · repeated loss patterns: "+", ".join(loss_guard["active"])) if loss_guard["active"] else ""
    debate = (
        f"PRIMARY {primary} / CHECK {side} ({score:+d}) · "
        f"window flips {market_flips} · resolved {memory['sample']} "
        f"with {memory['flip_rate']*100:.0f}% flip history{loss_text}"
    )
    live_summary = " · ".join(f"{name.upper()} {state}" for name,state in live_sources.items())
    debate += " · LIVE: " + live_summary
    if peer_history_notes:
        debate += " · PEER HISTORY: " + "; ".join(peer_history_notes[:3])
    return {"side": side, "score": score, "agrees": agrees, "label": label,
            "flip_risk": risk, "market_flips": market_flips, "memory": memory,
            "loss_guard":loss_guard,"live_sources":live_sources,"peer_score":peer_score,
            "peer_history":peer_history_notes,"debate": debate}

def _live_market_odds(minutes: int) -> dict:
    """Cached current Polymarket UP/DOWN best-ask prices for dashboard meters."""
    now=time.time()
    cache=getattr(_live_market_odds,"_cache",{})
    cached=cache.get(int(minutes))
    if cached and now-cached[0]<2:
        return cached[1]
    result={"up":None,"down":None,"raw":{}}
    try:
        market=get_market(minutes)
        if market:
            tokens=outcome_tokens(market)
            for side in ("UP","DOWN"):
                token=tokens.get(side)
                book=get_book(token) if token else None
                stats=book_stats(book) if book else None
                if stats and 0<float(stats["ask"])<1:
                    ask=float(stats["ask"])
                    result[side.lower()]=int(round(ask*100))
                    result["raw"][side.lower()]=ask
    except Exception as exc:
        print(f"BTC {minutes}m live odds refresh failed: {type(exc).__name__}: {exc}")
    cache[int(minutes)]=(now,result)
    _live_market_odds._cache=cache
    return result

def color_meter(value: int, fill: str="🟩", width: int=10) -> str:
    """Compact segmented meter with dark empty segments for contrast."""
    value=max(0,min(100,int(value)))
    filled=round(value*width/100)
    return fill*filled+"⬛"*(width-filled)

def btc_snipe_meter(conn: sqlite3.Connection, minutes: int, side: str,
                      live_odds: dict, confirmed: bool, flip_risk: int) -> dict:
    """Track selected Polymarket contract movement for a readable SNIPE meter."""
    ask=live_odds.get("raw",{}).get(str(side).lower())
    if side not in ("UP","DOWN") or ask is None:
        return {"strength":0,"move":None,"status":"SNIPE WATCH · contract quote unavailable"}
    slug=market_slug(minutes); stamp=time.time()
    row=conn.execute(
        "SELECT ask,ts FROM btc_snipe_ticks WHERE market_slug=? AND timeframe=? AND side=?",
        (slug,minutes,side)
    ).fetchone()
    move=None
    trigger_mark=None
    if row and 2<=stamp-float(row["ts"])<=90 and float(row["ask"])>0:
        previous_ask=float(row["ask"])
        move=(float(ask)/previous_ask-1)*100
        trigger_mark=round(min(0.99,previous_ask*1.01),3)
    conn.execute(
        "INSERT INTO btc_snipe_ticks(market_slug,timeframe,side,ask,ts) VALUES(?,?,?,?,?) "
        "ON CONFLICT(market_slug,timeframe,side) DO UPDATE SET ask=excluded.ask,ts=excluded.ts",
        (slug,minutes,side,float(ask),stamp)
    )
    conn.commit()
    if move is None:
        status="SNIPE WATCH · building contract baseline"
    elif flip_risk>=70:
        status="SNIPE BLOCKED · flip risk high"
    elif move>=1 and confirmed:
        status="SNIPE CONFIRMED · contract rising with signal"
    elif move<=-1:
        status="SNIPE WAIT · selected contract weakening"
    else:
        status="SNIPE WATCH · move not strong enough"
    strength=0 if move is None else max(0,min(100,round(max(0.0,move)*3+(20 if move>=1 and confirmed else 0))))
    return {"strength":strength,"move":move,"status":status,"trigger_mark":trigger_mark}


_GOLD_SPOT_CACHE = {"at": 0.0, "data": None}


def _gold_spot_snapshot() -> dict:
    """Cached XAU/USD spot and recorded intraday context; never authorizes a BTC trade."""
    now = time.time()
    cached = _GOLD_SPOT_CACHE.get("data")
    if cached is not None and now - float(_GOLD_SPOT_CACHE.get("at", 0.0)) < 60:
        return cached
    result = {"side": "WAIT", "price": None, "move2": None, "move10": None,
              "move30": None, "status": "GOLD SPOT FEED UNAVAILABLE"}
    try:
        response = SESSION.get(
            "https://xaus.com/api/v1/intraday",
            params={"symbol": "xau", "hours": 24},
            timeout=6,
        )
        response.raise_for_status()
        payload = response.json()
        points = payload.get("points") or []
        state = payload.get("data_state") or {}
        clean = []
        for point in points:
            try:
                clean.append((int(point["t"]), float(point["p"])))
            except (KeyError, TypeError, ValueError):
                continue
        clean.sort(key=lambda item: item[0])
        price = float(payload.get("spot_usd_oz") or (payload.get("xau") or {}).get("price") or (clean[-1][1] if clean else 0))
        if len(clean) >= 16 and price > 0:
            latest_ts, latest_price = clean[-1]
            def prior_price(seconds_back):
                eligible = [value for stamp, value in clean if stamp <= latest_ts - seconds_back]
                return eligible[-1] if eligible else None
            p2, p10, p30 = prior_price(120), prior_price(600), prior_price(1800)
            if p2 and p10 and p30:
                move2 = (latest_price / p2 - 1.0) * 100.0
                move10 = (latest_price / p10 - 1.0) * 100.0
                move30 = (latest_price / p30 - 1.0) * 100.0
                age = state.get("age_seconds")
                fresh = state.get("status") == "fresh" and (age is None or float(age) <= 300)
                side = ("UP" if fresh and move2 > 0.01 and move10 > 0.025 and move30 >= 0 else
                        "DOWN" if fresh and move2 < -0.01 and move10 < -0.025 and move30 <= 0 else "WAIT")
                freshness = "FRESH" if fresh else "STALE"
                result = {"side": side, "price": price, "move2": move2, "move10": move10,
                          "move30": move30, "status": f"GOLD SPOT BIAS {side} · {freshness} · INDICATOR ONLY"}
    except Exception as exc:
        print(f"Gold spot context refresh failed: {type(exc).__name__}: {exc}", flush=True)
    if result.get("price") is not None:
        print(f"Gold spot context · ${float(result['price']):,.2f}/troy oz · {result['status']}", flush=True)
    else:
        print("Gold spot context unavailable · dashboard will show WAIT", flush=True)
    _GOLD_SPOT_CACHE["at"] = now
    _GOLD_SPOT_CACHE["data"] = result
    return result


def _gold_spot_card_text(snapshot: dict) -> str:
    price = snapshot.get("price")
    if price is None:
        return "XAU/USD spot feed unavailable · no Gold entry signal"
    return (f"**{snapshot['status']}** · **${float(price):,.2f}/troy oz**\n"
            f"2m {float(snapshot['move2']):+.3f}% · 10m {float(snapshot['move10']):+.3f}% · "
            f"30m {float(snapshot['move30']):+.3f}%\n"
            "Spot-price context only · not a Kalshi contract quote or trade authorization")



def _dashboard_embed(conn: sqlite3.Connection, tech: dict, opinions: dict,
                     minutes: int = 5, dashboard_name: str = "CRYPTO RADAR") -> dict:
    """Build Crypto Radar's bright, simple, phone-first live paper card."""
    minutes = 15 if int(minutes) == 15 else 5
    timeframe = minutes
    open_rows = conn.execute(
        "SELECT timeframe,side,entry_price,remaining_quantity,trade_type,last_action "
        "FROM paper_trades WHERE status='OPEN' AND timeframe=? ORDER BY id DESC LIMIT 3",
        (timeframe,),
    ).fetchall()
    pnl = daily_closed_pnl(conn, timeframe)
    perf = recent_paper_performance(conn, 20, timeframe)
    stats = btc_trade_tracker(conn, timeframe=timeframe, limit=1000000)
    scalp_stats = btc_trade_tracker(conn, timeframe=5, trade_type="SCALP", limit=1000000)

    side = str(tech.get("side", "NEUTRAL")).upper()
    confirmed = bool(opinions.get("agrees")) and side in ("UP", "DOWN")
    safe_call = side if confirmed else "WAIT"
    score = int(tech.get("score", 0))
    move1 = float(tech.get("move1", 0.0))
    move3 = float(tech.get("move3", 0.0))
    move10 = float(tech.get("move10", 0.0))
    rsi_now = float(tech.get("rsi", 50.0))
    price = float(tech.get("last_price", 0.0))

    flip = max(5, min(95, int(opinions.get("flip_risk", 50))))
    hold = max(5, min(95, 100 - flip))
    live_odds = _live_market_odds(minutes)
    up_odds, down_odds = live_odds.get("up"), live_odds.get("down")
    snipe = btc_snipe_meter(conn, minutes, side, live_odds, confirmed, flip)
    snipe_move = "—" if snipe["move"] is None else f"{snipe['move']:+.2f}%"
    selected_ask = live_odds.get("raw", {}).get(safe_call.lower()) if safe_call in ("UP","DOWN") else None
    if selected_ask is not None:
        selected_ask = float(selected_ask)
        scalp_target_mark = min(0.99, selected_ask * (1.0 + SCALP_TAKE_PROFIT))
        scalp_stop_mark = max(0.01, selected_ask * (1.0 - SCALP_STOP_LOSS))
        hold_target_mark = min(0.99, selected_ask * 1.10)
        hold_stop_mark = max(0.01, selected_ask * 0.95)
        scalp_mark_text = f"SCALP +4% ${scalp_target_mark:.3f} · stop -3% ${scalp_stop_mark:.3f}"
        hold_mark_text = f"HOLD +10% ${hold_target_mark:.3f} · protect -5% ${hold_stop_mark:.3f}"
    else:
        scalp_mark_text = "SCALP marks waiting for a live contract ask"
        hold_mark_text = "HOLD marks waiting for a live contract ask"
    snipe_mark_text = (f"SNIPE trigger +1% ${float(snipe['trigger_mark']):.3f}"
                       if snipe.get("trigger_mark") is not None
                       else "SNIPE trigger mark building from live contract ticks")
    strategy_marks = f"{hold_mark_text}\n{scalp_mark_text}\n{snipe_mark_text}"

    momentum_aligned = move1 * move3 > 0
    signal_strength = max(0, min(100,
        8 + abs(score) * 14 + (14 if confirmed else 0)
        + (8 if momentum_aligned else 0)
        + min(10, int(abs(move1) * 500))
    ))
    # Use the requested directional/status colors throughout the live card.
    direction_fill = "🟩" if safe_call == "UP" else "🟥" if safe_call == "DOWN" else "⬜"
    strength_bar = color_meter(signal_strength, direction_fill, 18)
    hold_bar = color_meter(hold, "⬜", 12)
    flip_bar = color_meter(flip, "🟧", 12)
    snipe_bar = color_meter(snipe["strength"], "🩵", 12)

    period = minutes * 60
    elapsed = int(time.time() % period)
    progress = int(elapsed * 100 / period)
    left = period - elapsed
    countdown = f"{left//60:02d}:{left%60:02d}"
    progress_bar = color_meter(progress, "🟧", 14)

    if safe_call == "UP":
        call_icon, call_color = "🟢", 0x22C55E
        call_words = "UP · PRICE MAY GO UP"
        plain_reason = "The checks lean UP and agree."
    elif safe_call == "DOWN":
        call_icon, call_color = "🔴", 0xEF4444
        call_words = "DOWN · PRICE MAY GO DOWN"
        plain_reason = "The checks lean DOWN and agree."
    else:
        call_icon, call_color = "⚪", 0x8B949E
        call_words = "WAIT · NO CLEAR CALL"
        plain_reason = "The checks do not agree. Wait for a clearer setup."

    if open_rows:
        open_action = str(open_rows[0]["last_action"] or "HOLD / WATCH").replace("<", "").replace(">", "")[:120]
        position_line = f"📂 OPEN PAPER: **{open_rows[0]['side']}** · {open_action}"
    else:
        position_line = "📂 OPEN PAPER: **No open position**"

    odds = (
        f"🟢 **UP {up_odds}%**  {color_meter(up_odds, '🟩', 8)}\n"
        f"🔴 **DOWN {down_odds}%**  {color_meter(down_odds, '🟥', 8)}"
        if up_odds is not None and down_odds is not None
        else "Waiting for live contract prices."
    )

    why = (
        f"**{abs(score)}/5 checks** lean {side if side in ('UP','DOWN') else 'neither'}.\n"
        f"RSI {rsi_now:.0f} · 1m {move1:+.2f}% · 3m {move3:+.2f}% · {minutes}m horizon {float(tech.get('horizon_move_pct',move10)):+.2f}%.\n"
        f"Chart checks {int(tech.get('chart_score',score)):+d}/5 · live exchange context {int(tech.get('market_score',0)):+d} · "
        f"Second check: **{'AGREES' if confirmed else 'DOES NOT AGREE'}**."
    )
    if float(tech.get("range_position", 50.0)) >= 85:
        why += "\n⚠️ Price is near its recent high."
    elif float(tech.get("range_position", 50.0)) <= 15:
        why += "\n⚠️ Price is near its recent low."

    perf_line = (
        f"**{perf['wins']} W · {perf['losses']} L** / last {perf['count']} paper trades\n"
        f"Win {perf['win_rate']:.0f}% · Loss {perf['loss_rate']:.0f}%"
        if perf["count"] else "Paper wins/losses are building."
    )
    perf_line += f"\nToday: **${pnl:+.2f}**"
    streak_line = (
        f"🔥 Now: **{stats['current_win_streak']} wins**\n"
        f"🏆 Best: **{stats['best_win_streak']} wins**\n"
        f"⚡ Snipe: **{scalp_stats['wins']}W / {scalp_stats['losses']}L** · "
        f"streak {scalp_stats['current_win_streak']} · best {scalp_stats['best_win_streak']}"
    )

    # Preserve explicit all-time W/F/L records and add timeframe flip history.
    forecast_rows = conn.execute(
        "SELECT outcome,flip_count FROM btc_forecasts WHERE timeframe=? AND status='RESOLVED' "
        "AND outcome IN ('WIN','FLIP','LOSS') ORDER BY resolved_at ASC,market_id ASC",
        (timeframe,),
    ).fetchall()
    fw = sum(row["outcome"] == "WIN" for row in forecast_rows)
    ff = sum(row["outcome"] == "FLIP" for row in forecast_rows)
    fl = sum(row["outcome"] == "LOSS" for row in forecast_rows)
    ftotal = len(forecast_rows)
    flip_windows = sum(int(row["flip_count"] or 0) > 0 for row in forecast_rows)
    flip_rate = 100.0 * flip_windows / ftotal if ftotal else 0.0
    forecast_record = (
        f"**{fw} W · {ff} F · {fl} L** ({timeframe}m)\n"
        f"Correct: {100.0*(fw+ff)/ftotal:.0f}% · Windows flipped: **{flip_rate:.0f}%** · n={ftotal}"
        if ftotal else f"**0 W · 0 F · 0 L** ({timeframe}m) · building history"
    )
    all_time_forecast = btc_forecast_score_text(conn)
    all_time_snipe = btc_snipe_score_text(conn)
    snipe_text = (
        f"**{snipe['status']}**\n"
        f"**{snipe['strength']} / 100**  {snipe_bar}\n"
        f"Contract move: **{snipe_move}**"
    )
    risk_text = (
        f"⬜ HOLD **{hold}%**  {hold_bar}\n"
        f"🟧 FLIP RISK **{flip}%**  {flip_bar}\n"
        f"Scalp: **{'READY TO CHECK' if confirmed and abs(score)>=3 else 'WAITING'}**"
    )

    note_row = conn.execute(
        "SELECT state_value FROM bot_state WHERE state_key='live_call_note_5m'"
    ).fetchone()
    latest_call_note = str(note_row["state_value"])[:900] if note_row else (
        f"**{call_words}**\n{plain_reason}"
    )
    note_head = latest_call_note.splitlines()[0].upper() if latest_call_note else ""
    if re.search(r"\b(SELL|TAKE PROFIT|PROTECT|STOP LOSS)\b", note_head):
        call_icon, call_color = "🟧", 0xF97316
        call_words = "SELL / PROTECT · ORANGE"
        plain_reason = "Paper position management says reduce or protect."
        direction_fill = "🟧"
    elif "FLIP" in note_head:
        call_icon, call_color = "🟧", 0xF97316
        call_words = "FLIP · RECHECK DIRECTION"
        plain_reason = "The direction changed. Recheck before acting."
        direction_fill = "🟧"
    elif "HOLD" in note_head:
        call_icon, call_color = "⬜", 0x8B949E
        call_words = "HOLD · WATCH THE MARKET"
        plain_reason = "Hold the paper position and watch for a clear change."
        direction_fill = "⬜"
    strength_bar = color_meter(signal_strength, direction_fill, 18)

    # BTC LIVE keeps its established layout. Crypto Radar gets the separate compact redesign.
    # This prevents a Crypto Radar presentation change from altering the BTC Live channel.
    if str(dashboard_name).upper() == "BTC LIVE":
        btc_live_fields = [
            {"name":f"{call_icon} LIVE STRENGTH","value":f"**{signal_strength}%**\n{strength_bar}\n*Signal strength, not a win chance.*","inline":False},
            {"name":"🧒 WHAT DOES IT MEAN?","value":f"**{call_words}**\n{plain_reason}\n{position_line}","inline":False},
            {"name":"📡 LATEST CALL NOTE","value":latest_call_note[:900],"inline":False},
            {"name":"🩵 LIVE SNIPE METER","value":snipe_text[:900],"inline":False},
            {"name":"🎯 HOLD · SCALP · SNIPE MARKS","value":strategy_marks[:900],"inline":False},
            {"name":"📊 WINS · FLIPS · LOSSES","value":forecast_record[:900],"inline":False},
            {"name":"🔥 WINS & STREAK","value":(perf_line+"\n"+streak_line)[:900],"inline":True},
            {"name":"🛡️ HOLD / FLIP","value":risk_text[:900],"inline":True},
            {"name":"📚 ALL-TIME RECORDS","value":(all_time_forecast+"\n"+all_time_snipe)[:1000],"inline":False},
            {"name":"🧠 WHY THIS CALL?","value":why[:900],"inline":False},
            {"name":"📉 LIVE UP / DOWN PRICE","value":odds[:900],"inline":False},
            {"name":"📖 LOSS LESSONS","value":btc_loss_report_text(conn)[:700],"inline":False},
        ]
        btc_live_description = (
            f"## {call_icon} **{call_words}**\n"
            f"### ₿ BTC **$PRICE_PLACEHOLDER**\n"
            f"**{minutes} MIN** · closes in **{countdown}**\n"
            f"{progress_bar} **{progress}%**\n\n"
            f"**{call_words}**\n"
            f"*Updates live · paper signals only*"
        ).replace("$PRICE_PLACEHOLDER", f"{price:,.2f}")
        return {
            "author":{"name":f"🟠 {dashboard_name} · {minutes}M LIVE","icon_url":"https://assets.coingecko.com/coins/images/1/large/bitcoin.png"},
            "title":f"🟠 {dashboard_name} · BTC {minutes} MIN",
            "description":btc_live_description,
            "color":call_color,
            "thumbnail":{"url":"https://assets.coingecko.com/coins/images/1/large/bitcoin.png"},
            "fields":btc_live_fields,
            "footer":{"text":"LIVE PAPER SIGNALS · NO LIVE ORDERS · ORANGE BARS = LIVE INDICATOR METERS"},
            "timestamp":utc_now().isoformat(),
        }

    # Compact, phone-first layout: one clear call, short paired metrics,
    # and the percentage bars kept together instead of many long sections.
    # Show actual outcome ask quotes next to the live implied-price meters.
    # The feed does not provide a combined top-level bid/ask, so do not fake one.
    raw_odds = live_odds.get("raw") or {}
    up_ask = raw_odds.get("up")
    down_ask = raw_odds.get("down")
    quote_line = (
        f"UP ask **{float(up_ask):.3f}** · DOWN ask **{float(down_ask):.3f}**"
        if up_ask is not None and down_ask is not None
        else "Contract asks loading"
    )
    market_line = (
        f"**${price:,.2f}** · {minutes}m · {countdown} left\n"
        f"🟢 **UP {up_odds}%** {color_meter(up_odds, '🟩', 8)}\n"
        f"🔴 **DOWN {down_odds}%** {color_meter(down_odds, '🟥', 8)}\n"
        f"{quote_line}"
        if up_odds is not None and down_odds is not None
        else f"**${price:,.2f}** · {minutes}m · {countdown} left\n{quote_line}"
    )
    call_summary = (
        f"**{call_words}** · **{signal_strength}/100**\n"
        f"{strength_bar}\n"
        f"{abs(score)}/5 checks · Second brain **{'AGREES' if confirmed else 'WAIT / NO AGREEMENT'}**"
    )
    snipe_compact = (
        f"**{snipe['status']}** · **{snipe['strength']}/100**\n"
        f"{snipe_bar} · Move **{snipe_move}**\n"
        f"Scalp **{'READY' if confirmed and abs(score)>=3 else 'WATCH'}**"
    )
    record_compact = (
        f"**{fw}W · {ff}F · {fl}L** · Correct **{100.0*(fw+ff)/ftotal:.0f}%**"
        if ftotal else f"**0W · 0F · 0L** · building sample"
    ) + f"\nFlip windows **{flip_rate:.0f}%** · n={ftotal}"
    paper_compact = (
        f"Recent **{perf['wins']}W / {perf['losses']}L** · Win **{perf['win_rate']:.0f}%**\n"
        f"Today **${pnl:+.2f}** · Streak **{stats['current_win_streak']}** "
        f"(best {stats['best_win_streak']})\n"
        f"Open: {open_rows[0]['side'] if open_rows else 'none'}"
    )
    context_compact = (
        f"Votes **{abs(score)}/5** · RSI **{rsi_now:.0f}**\n"
        f"1m **{move1:+.2f}%** · 3m **{move3:+.2f}%** · 10m **{move10:+.2f}%**\n"
        f"{'🧠 ' + plain_reason}"
    )
    fields = [
        {"name":f"{call_icon} CALL","value":call_summary[:900],"inline":False},
        {"name":"📡 LIVE MARKET","value":market_line[:900],"inline":True},
        {"name":"🛡️ HOLD / FLIP","value":risk_text[:900],"inline":True},
        {"name":"🎯 SNIPE","value":snipe_compact[:900],"inline":True},
        {"name":"📊 RECORD","value":record_compact[:900],"inline":True},
        {"name":"🔥 PAPER RESULTS","value":paper_compact[:900],"inline":True},
        {"name":"🧠 CHECKS","value":context_compact[:900],"inline":False},
    ]
    description = (
        f"## {call_icon} **{call_words}**\n"
        f"**₿ BTC ${price:,.2f}** · **{minutes}m** · closes **{countdown}**\n"
        f"{progress_bar} **{progress}%** · live paper dashboard"
    )
    return {
        "author":{"name":f"🟠 {dashboard_name} · {minutes}M LIVE","icon_url":"https://assets.coingecko.com/coins/images/1/large/bitcoin.png"},
        "title":f"🟠 {dashboard_name} · BTC {minutes} MIN",
        "description":description,
        "color":call_color,
        "thumbnail":{"url":"https://assets.coingecko.com/coins/images/1/large/bitcoin.png"},
        "fields":fields,
        "footer":{"text":"LIVE PAPER SIGNALS · NO LIVE ORDERS · ORANGE BARS = LIVE INDICATOR METERS"},
        "timestamp":utc_now().isoformat(),
    }

def fit_discord_embed(embed: dict, max_total: int = 5700) -> dict:
    """Keep rich dashboard embeds safely inside Discord's character limits."""
    result = json.loads(json.dumps(embed))
    result["title"] = str(result.get("title", ""))[:256]
    result["description"] = str(result.get("description", ""))[:4096]
    if isinstance(result.get("author"), dict):
        result["author"]["name"] = str(result["author"].get("name", ""))[:256]
    if isinstance(result.get("footer"), dict):
        result["footer"]["text"] = str(result["footer"].get("text", ""))[:2048]
    fields = []
    for field in result.get("fields", [])[:25]:
        name = str(field.get("name", "Field"))[:256] or "Field"
        value = str(field.get("value", "—"))[:1024] or "—"
        fields.append({"name": name, "value": value, "inline": bool(field.get("inline", False))})
    result["fields"] = fields

    def total_chars():
        count = len(result.get("title", "")) + len(result.get("description", ""))
        count += len(result.get("author", {}).get("name", ""))
        count += len(result.get("footer", {}).get("text", ""))
        count += sum(len(f["name"]) + len(f["value"]) for f in result.get("fields", []))
        return count

    # Dashboard fields can be verbose; compact each field first while keeping
    # every category visible, then trim values further if the total is still high.
    for field in result["fields"]:
        if len(field["value"]) > 430:
            field["value"] = field["value"][:427] + "…"
    while total_chars() > max_total and result["fields"]:
        largest = max(result["fields"], key=lambda f: len(f["value"]))
        excess = total_chars() - max_total
        new_length = max(80, len(largest["value"]) - excess - 1)
        if new_length >= len(largest["value"]):
            result["fields"].pop()
        else:
            largest["value"] = largest["value"][:new_length] + "…"
    return result


def update_dashboard(conn: sqlite3.Connection, tech: dict, opinions: dict, opinions_15: Optional[dict] = None) -> None:
    """Create once, then edit the same Discord webhook message on a safe cadence."""
    # Optional site-data writer was removed; keep Discord dashboard independent.
    last_update_row = conn.execute(
        "SELECT state_value FROM bot_state WHERE state_key='dashboard_last_update'"
    ).fetchone()
    try:
        last_update = float(last_update_row["state_value"]) if last_update_row else 0.0
    except (TypeError, ValueError):
        last_update = 0.0
    if time.time() - last_update < DISCORD_DASHBOARD_UPDATE_SECONDS:
        return
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        # Crypto Radar must have its own destination. Never route it to BTC Live:
        # doing so makes both dashboards overwrite messages in the same channel.
        print("Crypto Radar dashboard skipped: set its dedicated DISCORD_WEBHOOK_URL in Render; BTC Live webhook is not used as a fallback.")
        return
    if not (webhook.startswith("https://discord.com/api/webhooks/") or
            webhook.startswith("https://discordapp.com/api/webhooks/")):
        print("Discord dashboard skipped: webhook secret is not a valid Discord webhook URL.")
        return
    row = conn.execute("SELECT state_value FROM bot_state WHERE state_key='dashboard_message_id'").fetchone()
    message_id = row["state_value"] if row else ""
    payload = {"embeds":[fit_discord_embed(_dashboard_embed(conn, tech, opinions))],"allowed_mentions":{"parse":[]}}
    # Record the attempt time too, so a Discord rate-limit/error cannot cause
    # repeated requests on every 1-second scanner cycle.
    conn.execute(
        "INSERT INTO bot_state(state_key,state_value) VALUES('dashboard_last_update',?) "
        "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
        (str(time.time()),),
    )
    conn.commit()
    try:
        if message_id:
            url = webhook.rstrip("/") + "/messages/" + message_id
            response = SESSION.patch(url, json=payload, timeout=HTTP_TIMEOUT)
            if response.status_code in (404, 500):
                print(f"Discord dashboard edit returned HTTP {response.status_code}; creating a replacement message.")
                message_id = ""
            else:
                response.raise_for_status()
                conn.execute(
                    "INSERT INTO bot_state(state_key,state_value) VALUES('dashboard_last_update',?) "
                    "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
                    (str(time.time()),),
                )
                conn.commit()
                print("Discord dashboard updated successfully.")
                return
        response = SESSION.post(webhook.rstrip("/") + "?wait=true", json=payload, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        result = response.json()
        new_id = str(result.get("id", ""))
        if new_id:
            conn.execute("INSERT INTO bot_state(state_key,state_value) VALUES('dashboard_message_id',?) ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value", (new_id,))
            conn.execute(
                "INSERT INTO bot_state(state_key,state_value) VALUES('dashboard_last_update',?) "
                "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
                (str(time.time()),),
            )
            conn.commit()
            print("Discord dashboard posted successfully; message ID saved.")
        else:
            print("Discord dashboard POST succeeded, but Discord returned no message ID.")
    except Exception as exc:
        print(f"Discord dashboard update failed: {type(exc).__name__}: {exc}")

def update_btc_channel_message(conn: sqlite3.Connection, webhook_env: str, state_prefix: str, embed: dict, interval: int) -> None:
    """Create a channel message once, then edit it at a controlled cadence."""
    webhook = os.getenv(webhook_env, "").strip()
    logged_key = state_prefix + "_missing_webhook_logged"
    if not webhook:
        # Log missing dashboard webhooks once, so Render makes configuration
        # problems visible without flooding logs on the 1-second scan loop.
        logged = conn.execute(
            "SELECT state_value FROM bot_state WHERE state_key=?", (logged_key,)
        ).fetchone()
        if not logged:
            print(f"{state_prefix} skipped: required Render environment variable {webhook_env} is missing.")
            conn.execute(
                "INSERT INTO bot_state(state_key,state_value) VALUES(?,?) "
                "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
                (logged_key, "1"),
            )
            conn.commit()
        return
    conn.execute("DELETE FROM bot_state WHERE state_key=?", (logged_key,))
    conn.commit()
    if not (webhook.startswith("https://discord.com/api/webhooks/") or
            webhook.startswith("https://discordapp.com/api/webhooks/")):
        print(f"{state_prefix} skipped: invalid Discord webhook URL.")
        return
    last_key = state_prefix + "_last_update"
    message_key = state_prefix + "_message_id"
    row = conn.execute("SELECT state_value FROM bot_state WHERE state_key=?", (last_key,)).fetchone()
    try:
        last_update = float(row["state_value"]) if row else 0.0
    except (TypeError, ValueError):
        last_update = 0.0
    if time.time() - last_update < interval:
        return
    row = conn.execute("SELECT state_value FROM bot_state WHERE state_key=?", (message_key,)).fetchone()
    message_id = row["state_value"] if row else ""
    payload = {"embeds": [fit_discord_embed(embed)], "allowed_mentions": {"parse": []}}
    conn.execute(
        "INSERT INTO bot_state(state_key,state_value) VALUES(?,?) "
        "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
        (last_key, str(time.time())),
    )
    conn.commit()
    try:
        if message_id:
            response = SESSION.patch(webhook.rstrip("/") + "/messages/" + message_id,
                                    json=payload, timeout=HTTP_TIMEOUT)
            if response.status_code not in (404, 500):
                if not response.ok:
                    print(f"{state_prefix} Discord rejected update: HTTP {response.status_code} · {response.text[:800]}")
                response.raise_for_status()
                print(f"{state_prefix} Discord message updated.")
                return
            print(f"{state_prefix} Discord edit returned HTTP {response.status_code}; creating a replacement message.")
        response = SESSION.post(webhook.rstrip("/") + "?wait=true", json=payload, timeout=HTTP_TIMEOUT)
        if not response.ok:
            print(f"{state_prefix} Discord rejected post: HTTP {response.status_code} · {response.text[:800]}")
        response.raise_for_status()
        new_id = str(response.json().get("id", ""))
        if new_id:
            conn.execute(
                "INSERT INTO bot_state(state_key,state_value) VALUES(?,?) "
                "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value",
                (message_key, new_id),
            )
            conn.commit()
            print(f"{state_prefix} Discord message created; ID saved.")
    except Exception as exc:
        print(f"{state_prefix} Discord update failed: {type(exc).__name__}: {exc}")

def publish_btc_live_context(tech: dict, opinions: dict, minutes: int) -> None:
    """Send BTC Live market context to Jarvis without creating a duplicate vote.

    Crypto Radar is the directional publisher. BTC Live contributes the live
    price/indicator tape as a WAIT/context-only event so it cannot double-count
    the same underlying BTC signal as a second independent brain.
    """
    side = str(tech.get("side") or "WAIT").upper()
    summary = (
        f"BTC Live {minutes}m dashboard: price {tech.get('last_price')}; "
        f"directional chart reading {side}; RSI {tech.get('rsi')}; "
        f"moves 1m/3m/10m {tech.get('move1')}/{tech.get('move3')}/{tech.get('move10')}; "
        f"range position {tech.get('range_position')}; "
        f"independent second opinion {opinions.get('side','WAIT')}; "
        f"flip risk {opinions.get('flip_risk',50)}. "
        "Context only; verify against live venue feeds."
    )
    jarvis_publish({
        "bot": "btc_live", "asset": "BTC", "timeframe": int(minutes),
        "event_type": "market_snapshot", "side": "WAIT", "initial_side": "WAIT",
        "score": 0, "market_score": 0,
        "flip_risk": int(opinions.get("flip_risk", 50) or 50),
        "features": {
            "discord_channel": "btc-live",
            "discord_summary": summary[:480],
            "last_price": tech.get("last_price"),
            "change_5m_pct": tech.get("move3"),
            "change_15m_pct": tech.get("horizon_move_pct"),
            "range_position": tech.get("range_position"),
            "source_freshness": "checked",
        },
    })


def update_btc_live_channel(conn: sqlite3.Connection, tech: dict, opinions: dict) -> None:
    """Mirror the existing 5-minute BTC terminal into its Discord message."""
    publish_btc_live_context(tech, opinions, 5)
    embed = _dashboard_embed(conn, tech, opinions, minutes=5, dashboard_name="BTC LIVE")
    update_btc_channel_message(conn, "DISCORD_BTC_LIVE_WEBHOOK_URL",
                               "btc_live_dashboard", embed, DISCORD_DASHBOARD_UPDATE_SECONDS)


def update_btc_15m_live_channel(conn: sqlite3.Connection, tech: dict, opinions: dict) -> None:
    """Create and refresh a separate 15-minute Polymarket BTC dashboard message."""
    publish_btc_live_context(tech, opinions, 15)
    embed = _dashboard_embed(conn, tech, opinions, minutes=15, dashboard_name="BTC LIVE")
    update_btc_channel_message(conn, "DISCORD_BTC_LIVE_WEBHOOK_URL",
                               "btc_live_15m_dashboard", embed, DISCORD_DASHBOARD_UPDATE_SECONDS)




def _safe_market_stream_value(value):
    """Convert feed values into strict JSON without NaN/Infinity or opaque objects."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _safe_market_stream_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_market_stream_value(item) for item in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _aggregate_dashboard_candles(rows: list[list[float]], interval_minutes: int) -> list[dict]:
    """Aggregate the BTC scanner's existing Coinbase 1m candles; do not open another feed."""
    bucket_seconds = interval_minutes * 60
    buckets: dict[int, dict] = {}
    for row in rows:
        try:
            timestamp = int(float(row[0]))
            low, high, open_price, close_price, volume = map(float, row[1:6])
        except (TypeError, ValueError, IndexError):
            continue
        if timestamp <= 0 or min(low, high, open_price, close_price) <= 0:
            continue
        bucket = (timestamp // bucket_seconds) * bucket_seconds
        candle = buckets.get(bucket)
        if candle is None:
            buckets[bucket] = {
                "time": bucket * 1000, "open": open_price, "high": high,
                "low": low, "close": close_price, "volume": max(0.0, volume),
                "closeTime": (bucket + bucket_seconds) * 1000 - 1,
            }
        else:
            candle["high"] = max(candle["high"], high)
            candle["low"] = min(candle["low"], low)
            candle["close"] = close_price
            candle["volume"] += max(0.0, volume)
    return [buckets[key] for key in sorted(buckets)][-80:]


def publish_dashboard_market_stream(
    candles: list[list[float]], exchange: dict, coinbase: dict,
    tech_5m: dict, tech_15m: dict,
    opinion_5m: Optional[dict] = None, opinion_15m: Optional[dict] = None,
) -> None:
    """Fan out the existing BTC scanner snapshot to the website; Discord remains on this same scan cycle."""
    url = os.getenv(
        "JARVIS_MARKET_STREAM_URL",
        "https://jarvis-enterpris.onrender.com/api/internal/market-snapshot",
    ).strip()
    token = os.getenv("JARVIS_MARKET_STREAM_TOKEN", "").strip()
    if not url or not candles:
        return
    if not token:
        if not getattr(publish_dashboard_market_stream, "missing_token_warned", False):
            print("Website BTC stream is not enabled: add the JARVIS_MARKET_STREAM_TOKEN GitHub Actions secret.", flush=True)
            publish_dashboard_market_stream.missing_token_warned = True
        return
    interval = max(1.0, float(os.getenv("JARVIS_MARKET_STREAM_INTERVAL_SECONDS", "2")))
    now = time.time()
    last_sent = getattr(publish_dashboard_market_stream, "last_sent_at", 0.0)
    if now - last_sent < interval:
        return

    latest_price = exchange.get("last_price") or candles[-1][4]
    try:
        latest_price = float(latest_price)
    except (TypeError, ValueError):
        return
    if latest_price <= 0:
        return

    timestamp_ms = int(now * 1000)
    bids = exchange.get("top5_bid_levels") or []
    asks = exchange.get("top5_ask_levels") or []
    payload = {
        "eventId": f"btc-safe-trader-v2:{timestamp_ms}",
        "timestamp": timestamp_ms,
        "symbol": "BTC",
        "price": latest_price,
        "source": "btc-safe-trader-v2/live_market_tape",
        "candles5m": _aggregate_dashboard_candles(candles, 5),
        "candles15m": _aggregate_dashboard_candles(candles, 15),
        "orderBook": {
            "bids": [[float(level["price"]), float(level["size"])] for level in bids if level.get("price") and level.get("size")],
            "asks": [[float(level["price"]), float(level["size"])] for level in asks if level.get("price") and level.get("size")],
        },
        "exchange": exchange,
        "coinbase": coinbase,
        "analysis": {
            "5m": {
                "side": tech_5m.get("side"), "score": tech_5m.get("score"),
                "combined_score": tech_5m.get("combined_score"), "rsi": tech_5m.get("rsi"),
                "move1": tech_5m.get("move1"), "move3": tech_5m.get("move3"),
                "move10": tech_5m.get("move10"), "vol_ratio": tech_5m.get("vol_ratio"),
                "opinion": opinion_5m or {},
            },
            "15m": {
                "side": tech_15m.get("side"), "score": tech_15m.get("score"),
                "combined_score": tech_15m.get("combined_score"), "rsi": tech_15m.get("rsi"),
                "move1": tech_15m.get("move1"), "move3": tech_15m.get("move3"),
                "move10": tech_15m.get("move10"), "vol_ratio": tech_15m.get("vol_ratio"),
                "opinion": opinion_15m or {},
            },
        },
    }
    payload = _safe_market_stream_value(payload)
    if getattr(publish_dashboard_market_stream, "in_flight", False):
        return
    publish_dashboard_market_stream.last_sent_at = now
    publish_dashboard_market_stream.in_flight = True

    def deliver() -> None:
        try:
            response = requests.post(
                url, json=payload, headers={"Authorization": f"Bearer {token}"}, timeout=3.0
            )
            response.raise_for_status()
        except Exception as exc:
            failed_at = time.time()
            last_error = getattr(publish_dashboard_market_stream, "last_error_at", 0.0)
            if failed_at - last_error >= 30:
                print(f"Website BTC stream publish failed: {type(exc).__name__}: {str(exc)[:180]}", flush=True)
                publish_dashboard_market_stream.last_error_at = failed_at
        finally:
            publish_dashboard_market_stream.in_flight = False

    threading.Thread(target=deliver, daemon=True, name="jarvis-btc-dashboard-publisher").start()


def update_btc_chart_channel(conn: sqlite3.Connection, candles: list[list[float]], tech: dict) -> None:
    """Update one Discord message with a rolling 60-minute chart image."""
    if not candles:
        return
    # Keep the chart URL comfortably below Discord's embed URL limit.
    recent = candles[-24:]
    closes = [round(float(c[4]), 2) for c in recent]
    times = [datetime.fromtimestamp(float(c[0]), timezone.utc).strftime("%H:%M") for c in recent]
    latest = closes[-1]
    change = ((latest / closes[0]) - 1.0) * 100.0 if closes[0] else 0.0
    config = {
        "type": "line",
        "data": {"labels": times, "datasets": [{
            "label": "BTC/USD", "data": closes,
            "borderColor": "#2ecc71" if change >= 0 else "#e74c3c",
            "borderWidth": 2, "pointRadius": 0, "fill": False, "tension": 0.15
        }]},
        "options": {
            "plugins": {"legend": {"display": False}},
            "scales": {"x": {"ticks": {"maxTicksLimit": 8}},
                       "y": {"title": {"display": True, "text": "BTC price (USD)"}}}
        }
    }
    chart_params = {
        "width": 700, "height": 350, "format": "png",
        "backgroundColor": "white",
        "c": json.dumps(config, separators=(",", ":"))
    }
    chart_url = "https://quickchart.io/chart?" + urllib.parse.urlencode(chart_params)
    embed = {
        "title": "BTC LIVE PRICE GRAPH",
        "description": (
            f"BTC {latest:,.2f} USD · Rolling 60m: {change:+.2f}%\n"
            f"Scanner: {tech.get('side', 'WAIT')} · RSI {float(tech.get('rsi', 50)):.1f}\n"
            "1-minute candles · refreshes about every 30 seconds"
        ),
        "color": 0x19C37D if change >= 0 else 0xEF4444,
        "image": {"url": chart_url},
        "footer": {"text": "BTC price visualization · paper trading only"},
        "timestamp": utc_now().isoformat()
    }
    update_btc_channel_message(conn, "DISCORD_BTC_CHART_WEBHOOK_URL",
                               "btc_live_chart", embed, 30)


def scan_one(conn: sqlite3.Connection, minutes: int, tech: dict) -> None:
    market = get_market(minutes)
    if not market:
        slug_hint = market_slug(minutes)
        print(f"No active Gamma market found for BTC {minutes}m ({slug_hint})")
        alert_once(
            conn, f"status_v1:{slug_hint}:{minutes}:NO_MARKET",
            f"<b>₿ BTC {minutes}m · 🟡 WAIT</b>\n⛔ <b>NO ENTRY</b> · Market data unavailable\n<i>Scanner is running; waiting for a valid market.</i>"
        )
        return
    slug = str(market.get("slug") or market_slug(minutes))
    record_btc_forecast(conn, market, minutes, tech)
    remaining = seconds_remaining(minutes)
    tokens = outcome_tokens(market)
    if not tokens:
        print(f"Could not map UP/DOWN token IDs for {slug}; outcomes={market.get('outcomes')}")
        alert_once(
            conn, f"status_v1:{slug}:{minutes}:NO_TOKENS",
            f"<b>₿ BTC {minutes}m · 🟡 WAIT</b>\n⛔ <b>NO ENTRY</b> · Market outcomes unavailable\n<i>Safety filter active; no trade will be considered.</i>"
        )
        return
    side = tech["side"]
    if side not in ("UP", "DOWN"):
        print(f"BTC {minutes}m neutral signal; no entry")
        wait_key = f"signal_v3:{slug}:{minutes}:WAIT"
        wait_message = (
            f"<b>₿ BTC {minutes}m · ⚪ WAIT</b>\n"
            f"VOTES {tech['score']}/5 · RSI {tech['rsi']:.0f}\n"
            f"3m {tech['move3']:+.2f}% · 10m {tech['move10']:+.2f}%\n"
            "⏸ <b>NO ENTRY</b> · No clear edge\n"
            "<i>Paper only · heuristic signal.</i>"
        )
        alert_once(conn, wait_key, wait_message)
        return
    token_id = tokens.get(side)
    if not token_id:
        print(f"Missing {side} token for {slug}")
        alert_once(
            conn, f"status_v1:{slug}:{minutes}:MISSING_TOKEN",
            f"<b>₿ BTC {minutes}m · {side}</b>\n⛔ <b>NO ENTRY</b> · Outcome token unavailable\n<i>Safety filter active.</i>"
        )
        return
    book = get_book(token_id)
    stats = book_stats(book) if book else None
    if not stats:
        print(f"No usable order book for {slug} {side}")
        hold, flip = hold_and_flip(0.0, int(tech["score"]), side, 0.0)
        alert_once(
            conn, f"status_v1:{slug}:{minutes}:NO_BOOK:{side}",
            f"<b>₿ BTC {minutes}m · {'🟢 UP' if side == 'UP' else '🔴 DOWN'} WATCH</b>\n"
            f"{gauge_line('STRENGTH', hold, '🟢')}\n{gauge_line('FLIP RISK', flip, '🟠')}\n\n"
            f"VOTES {abs(int(tech['score']))}/5 · RSI {tech['rsi']:.0f}\n"
            f"3m {tech['move3']:+.2f}% · 10m {tech['move10']:+.2f}%\n"
            "⛔ <b>NO ENTRY</b> · Order book unavailable\n"
            "<i>Signal only · no trade opened.</i>"
        )
        return
    register_live_tokens(list(tokens.values()))
    flow = live_flow_snapshot(token_id, seconds=5)
    exchange = exchange_snapshot("BTC", seconds=5)
    coinbase = coinbase_snapshot("BTC", seconds=10)
    peer_context = jarvis_peer_context("BTC", minutes)
    opinions = second_opinion(tech, stats, conn=conn, minutes=minutes, slug=slug,
                              flow=flow, exchange=exchange, coinbase=coinbase,
                              peer_context=peer_context)
    jarvis_publish({
        "bot":"btc","asset":"BTC","timeframe":minutes,"event_type":"market_snapshot",
        "side":tech.get("side","WAIT"),"initial_side":tech.get("side","WAIT"),
        "score":tech.get("chart_score",tech.get("score",0)),
        "market_score":tech.get("market_score",0),
        "flip_risk":opinions.get("flip_risk",50),
        "features":{"rsi":tech.get("rsi"),"move1":tech.get("move1"),
            "move3":tech.get("mid_move_pct",tech.get("move3")),
            "horizon_move_pct":tech.get("horizon_move_pct"),
            "market_score":tech.get("market_score"),"combined_score":tech.get("combined_score"),
            "binance_net_flow_pct":exchange.get("net_flow_pct"),
            "binance_imbalance":exchange.get("imbalance"),
            "coinbase_net_flow_pct":coinbase.get("net_flow_pct"),
            "coinbase_imbalance":coinbase.get("imbalance"),
            "polymarket_net_flow_pct":flow.get("net_flow_pct"),
            "source_freshness":"checked",
            "discord_channel":"crypto-radar",
            "discord_summary":(
                f"Crypto Radar BTC {minutes}m market snapshot: {tech.get('side','WAIT')} "
                f"with chart score {tech.get('chart_score',tech.get('score',0))}; "
                f"RSI {tech.get('rsi')}; short moves {tech.get('move1')} / {tech.get('move3')}; "
                f"flip risk {opinions.get('flip_risk',50)}. Market feed evidence, not an instruction."
            )}
    })
    ask = stats["ask"]
    market_p = ask
    model_p = model_probability(int(tech["score"]), side)
    edge = model_p - market_p
    record_observation(conn, slug, minutes, side, model_p, market_p, edge)
    reasons = []
    if abs(int(tech["score"])) < MIN_VOTES[minutes]:
        reasons.append(f"directional votes {abs(int(tech['score']))}/5 below {MIN_VOTES[minutes]}")
    if stats["depth"] < MIN_BOOK_DEPTH_USD:
        reasons.append("book depth too low")
    if stats["spread"] > MAX_SPREAD:
        reasons.append("spread too wide")
    if ask > MAX_ENTRY_ASK:
        reasons.append("entry ask too expensive")
    if remaining < MIN_SECONDS_REMAINING:
        reasons.append("too little time remaining")
    if remaining / (minutes * 60) > MAX_SECONDS_REMAINING_FRACTION:
        reasons.append("market is too early")
    if edge < MIN_EDGE_PROXY:
        reasons.append("edge proxy below threshold")
    if not opinions["agrees"]:
        reasons.append(f"second opinion {opinions['side']} does not confirm primary {side}")
    if opinions.get("loss_guard",{}).get("block"):
        reasons.append("LOSS-PATTERN PAUSE: repeated conditions found in saved losing-trade reviews")
    # Learn conservatively from completed paper trades: poor recent results can
    # tighten entries, but strong results never loosen the original safety rules.
    performance = recent_paper_performance(conn, 20, minutes)
    if performance["count"] >= 10 and performance["win_rate"] < 60.0:
        reasons.append(f"recent {minutes}m paper results below 60%; adaptive safety pause")
    streak = btc_streak_guard(conn, minutes)
    trade_streak = streak["trades"]
    # After two paper losses, wait for two independently resolved forecast wins
    # before re-entering. A single loss tightens selection; it never loosens caps.
    if trade_streak["current_loss_streak"] >= 2 and streak["forecast_recovery_wins"] < 2:
        reasons.append(
            f"STREAK PROTECTION: {trade_streak['current_loss_streak']} paper losses; "
            f"need 2 resolved forecast wins before new entry "
            f"({streak['forecast_recovery_wins']}/2 so far)"
        )
    elif trade_streak["current_loss_streak"] == 1:
        if abs(int(tech["score"])) < 4 or not opinions["agrees"] or int(opinions.get("flip_risk", 100)) > 50:
            reasons.append("STREAK PROTECTION after 1 loss: require 4/5 votes, second-brain agreement, and flip risk ≤50")
    elif trade_streak["current_win_streak"] >= 3:
        if abs(int(tech["score"])) < 4 or int(opinions.get("flip_risk",100)) > 45 or ask > 0.65:
            reasons.append("WIN-STREAK PROTECTION: skip weak/late entries; require 4/5 votes, flip risk ≤45, and ask ≤$0.65")
    memory = opinions["memory"]
    if memory["caution"]:
        reasons.append(f"second-brain memory caution: {memory['flip_rate']*100:.0f}% of resolved {minutes}m windows flipped")
    if memory["pause"]:
        reasons.append(f"second-brain memory pause: {minutes}m resolved results remain weak")
    peer=shared_learning_data().get("multi",{})
    if peer.get("sample",0)>=10 and peer.get("win_rate") is not None and peer.get("win_rate")<45:
        reasons.append("shared learning caution: multi-asset bot recent win rate below 45%")
    if daily_closed_pnl(conn) <= -MAX_DAILY_PAPER_LOSS_USD:
        reasons.append("daily paper loss limit reached")
    if entries_today(conn) >= MAX_DAILY_ENTRIES:
        reasons.append("daily paper entry cap reached")
    if open_trade_count(conn) >= MAX_OPEN_PAPER_TRADES:
        reasons.append("maximum open paper positions reached")
    print(
        f"BTC {minutes}m {side} | votes {tech['score']}/5 | RSI {tech['rsi']:.1f} "
        f"| 3m {tech['move3']:+.3f}% | 10m {tech['move10']:+.3f}% "
        f"| ask {ask:.3f} bid {stats['bid']:.3f} depth ${stats['depth']:.0f} "
        f"| edge proxy {edge*100:+.1f}pp | {remaining}s left"
    )
    # Compact visual call: directional bias, hold/flip gauges, scalp fit and hold window.
    signal_hold, signal_flip = hold_and_flip(0.0, int(tech["score"]), side, stats["imbalance"])
    signal_flip = max(signal_flip, int(opinions.get("flip_risk", signal_flip)))
    signal_hold = max(0, min(100, 100 - signal_flip))
    range_position=tech.get("range_position")
    if range_position is not None and ((side=="UP" and range_position>=90) or (side=="DOWN" and range_position<=10)):
        signal_flip=min(100,signal_flip+10); signal_hold=max(0,signal_hold-10)
    up_bias, down_bias = direction_split(int(tech["score"]))
    scalp_fit = scalp_fit_score(int(tech["score"]), tech, stats) if minutes == 5 else 0
    hold_window = suggested_hold_window(minutes, int(tech["score"]), signal_flip)
    performance_line = (
        f"📚 LAST {performance['count']} PAPER: {performance['wins']}W/{performance['losses']}L · "
        f"Win {performance['win_rate']:.0f}% · Loss {performance['loss_rate']:.0f}%"
        if performance["count"] else "📚 PAPER TRACK RECORD: building sample"
    )
    if reasons:
        action = "⏸ WAIT" if side in ("UP", "DOWN") else "⚪ NO TRADE"
        entry_line = "🚫 <b>NO ENTRY</b> · " + "; ".join(reasons)
    else:
        action = "🟢 BUY PAPER" if side == "UP" else "🔴 BUY PAPER"
        entry_line = "✅ <b>ENTRY FILTERS PASS</b> · paper entry eligible"
    signal_key = f"signal_v4:{slug}:{minutes}:{side}"
    live_snipe = btc_snipe_meter(conn, minutes, side, _live_market_odds(minutes), bool(opinions["agrees"]), signal_flip)
    live_strength = max(0, min(100, 8 + abs(int(tech["score"])) * 14 + (14 if opinions["agrees"] else 0) + (8 if float(tech.get("move1",0))*float(tech.get("move3",0))>0 else 0)))
    call_fill = "🟩" if side == "UP" else "🟥" if side == "DOWN" else "⬜"
    message = (
        f"<b>🟠 CRYPTO RADAR · BTC {minutes}m  |  {action}</b>\n"
        f"<b>{'🟢 UP' if side == 'UP' else '🔴 DOWN'} BIAS</b>  {up_bias}% / {down_bias}%\n"
        f"🟢 UP {up_bias}% {color_meter(up_bias, '🟩', 10)}\n🔴 DOWN {down_bias}% {color_meter(down_bias, '🟥', 10)}\n\n"
        f"🟠 CALL STRENGTH: <b>{live_strength}/100</b>  <code>{color_meter(live_strength, call_fill, 12)}</code>\n"
        f"{gauge_line('HOLD', signal_hold, '⬜')}\n"
        f"{gauge_line('FLIP RISK', signal_flip, '🟧')}\n"
        f"⚡ SCALP FIT: <b>{scalp_fit}/100</b>  <code>{color_meter(scalp_fit, '🟧', 10)}</code>\n"
        f"🎯 SNIPE METER: <b>{live_snipe['strength']}/100</b>  <code>{color_meter(live_snipe['strength'], '🩵', 10)}</code>\n"
        f"⏱ HOLD WINDOW: <b>{hold_window}</b>\n\n"
        f"VOTES {abs(int(tech['score']))}/5 · RSI {tech['rsi']:.0f}\n"
        f"3m {tech['move3']:+.2f}% · 10m {tech['move10']:+.2f}% · 20-candle range {float(tech.get('range_position',50)):.0f}% from low\n"
        f"ASK ${ask:.3f} · BID ${stats['bid']:.3f} · DEPTH ${stats['depth']:.0f}\n"
        f"EDGE {edge*100:+.1f}pp\n"
        f"SECOND BRAIN: {opinions['side']} · {opinions['label']} · {opinions.get('debate','')}\n"
        f"LAST {memory['sample']}: {memory['wins']}W/{memory['correct_flips']}F/{memory['losses']}L · "
        f"{memory['flip_rate']*100:.0f}% windows changed direction\n"
        f"{entry_line}\n"
        f"{performance_line}\n"
        "<i>Paper only · bars are indicator scores, not win probabilities. Hold window is a review suggestion.</i>"
    )
    # Versioned key avoids the previous version's one-hour alert record suppressing this upgrade.
    alert_once(conn, signal_key, message)
    if reasons:
        return
    if daily_closed_pnl(conn) <= -MAX_DAILY_PAPER_LOSS_USD:
        print("Daily paper loss limit reached; entries paused")
        return
    if entries_today(conn) >= MAX_DAILY_ENTRIES:
        print("Daily paper entry cap reached")
        return
    if open_trade_count(conn) >= MAX_OPEN_PAPER_TRADES:
        print("Maximum open paper trades reached")
        return
    entry_features = {
        "score":int(tech["score"]),"rsi":float(tech["rsi"]),
        "move1":float(tech.get("move1",0)),"move3":float(tech.get("move3",0)),
        "move10":float(tech.get("move10",0)),"range_position":tech.get("range_position"),
        "ask":ask,"bid":stats["bid"],"spread":stats["spread"],
        "depth":stats["depth"],"imbalance":stats["imbalance"],
        "edge_proxy":edge,"second_brain_agrees":bool(opinions["agrees"]),
        "second_brain_side":opinions["side"],"flip_risk":int(opinions.get("flip_risk",0)),
        "remaining_seconds":remaining
    }
    create_paper_trade(conn, market, minutes, side, token_id, ask, "STANDARD", entry_features)


def print_summary(conn: sqlite3.Connection) -> None:
    open_count = open_trade_count(conn)
    pnl = daily_closed_pnl(conn)
    total = conn.execute("SELECT COUNT(*) AS n FROM signals").fetchone()["n"]
    print(f"Summary: open paper trades={open_count}, today's realized PnL=${pnl:.2f}, saved signal observations={total}", flush=True)
    print("Paper bankroll reference: $100.00; this is a simulation, not a live balance.", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="BTC Polymarket paper scanner")
    parser.add_argument("--duration", type=int, default=0, help="Run for this many seconds; 0 means continuous scanning")
    args = parser.parse_args()
    if args.duration < 0:
        parser.error("--duration must be zero or a positive number")
    conn = db_connect()
    register_exchange_assets(["BTC"])
    register_coinbase_assets(["BTC"])
    print("BTC signal desk starting in paper-only dashboard mode with Binance, Coinbase and Polymarket live evidence.", flush=True)
    started = time.time()
    try:
        while True:
            try:
                candles = get_candles()
                exchange_context = exchange_snapshot("BTC", seconds=5)
                coinbase_context = coinbase_snapshot("BTC", seconds=10)
                peer_by_timeframe = {minutes: jarvis_peer_context("BTC", minutes) for minutes in TIMEFRAMES}
                tech_by_timeframe = {
                    minutes: technical_signal(candles, minutes, exchange_context, coinbase_context,
                                              peer_by_timeframe[minutes])
                    for minutes in TIMEFRAMES
                }
                tech = tech_by_timeframe[5]
                tech_15 = tech_by_timeframe[15]
                for minutes, horizon_tech in tech_by_timeframe.items():
                    manage_open_trades(conn, horizon_tech, minutes=minutes)
                record_btc_loss_reviews(conn)
                scan_scalp(conn, tech)
                dashboard_opinion = second_opinion(
                    tech, conn=conn, minutes=5, slug=market_slug(5),
                    peer_context=peer_by_timeframe[5]
                )
                dashboard_opinion_15 = second_opinion(
                    tech_15, conn=conn, minutes=15, slug=market_slug(15),
                    peer_context=peer_by_timeframe[15]
                )
                for minutes in TIMEFRAMES:
                    try:
                        scan_one(conn, minutes, tech_by_timeframe[minutes])
                    except Exception as exc:
                        print(f"BTC {minutes}m scan error: {type(exc).__name__}: {exc}")
                update_dashboard(conn, tech, dashboard_opinion, dashboard_opinion_15)
                update_btc_live_channel(conn, tech, dashboard_opinion)
                update_btc_15m_live_channel(conn, tech_15, dashboard_opinion_15)
                # Dashboard and Discord announcements consume this same scan snapshot.
                publish_dashboard_market_stream(
                    candles, exchange_context, coinbase_context, tech, tech_15,
                    dashboard_opinion, dashboard_opinion_15
                )
                # BTC Live chart delivery remains paused and separate from signal delivery.
                # Resolve a small, bounded settlement batch only after fresh calls
                # and Discord dashboards have been delivered for this cycle.
                resolve_btc_forecasts(conn)
                update_shared_learning(conn)
                print_summary(conn)
            except Exception as exc:
                print(f"Scan cycle error: {type(exc).__name__}: {exc}", flush=True)
                print("Scan error logged; scanner will retry signal delivery on the next cycle.", flush=True)
            # Render worker mode: duration 0 means keep running continuously.
            # GitHub Actions can still pass --duration 180 for a bounded scan job.
            if args.duration > 0 and time.time() - started >= args.duration:
                break
            if args.duration > 0:
                remaining_runtime = max(1, args.duration - (time.time() - started))
                time.sleep(min(SCAN_INTERVAL_SECONDS, remaining_runtime))
            else:
                time.sleep(SCAN_INTERVAL_SECONDS)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
