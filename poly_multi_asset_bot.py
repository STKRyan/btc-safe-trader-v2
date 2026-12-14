#!/usr/bin/env python3
"""Polymarket multi-asset adaptive paper scanner.

Paper trading only: this program uses public market data and never submits orders.
It discovers supported crypto 5m+15m UP/DOWN markets via Gamma search,
uses independent reference-price feeds, and learns only from resolved paper calls.
"""
from __future__ import annotations
import argparse, json, math, os, re, sqlite3, sys, time, threading, queue
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
import requests
from jarvis_event_router import send_jarvis_webhook_alert, publish_jarvis_voice_announcement, classify_jarvis_alert
from live_market_tape import register_live_tokens, live_flow_snapshot, streamed_book_stats, register_exchange_assets, exchange_snapshot, set_live_event_sink
from independent_brain_feeds import register_coinbase_assets, coinbase_snapshot
from three_brain_intelligence import adjudicate_snipes, adjudicate_initial_call, settled_brain_score

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart"
DB_PATH = os.getenv("POLY_BOT_DB", "poly_multi_asset.sqlite3")
# Jarvis signal delivery is fail-closed to one verified Discord channel.
JARVIS_CALLS_CHANNEL_ID = "1581837119977033810"
JARVIS_CALLS_WEBHOOK_URL = os.getenv("JARVIS_CALLS_WEBHOOK_URL", "").strip()
_JARVIS_WEBHOOK_VERIFIED_AT = 0.0
_JARVIS_WEBHOOK_VERIFIED = False

def verified_jarvis_calls_webhook():
    global _JARVIS_WEBHOOK_VERIFIED_AT, _JARVIS_WEBHOOK_VERIFIED
    if not JARVIS_CALLS_CHANNEL_ID.isdigit() or not JARVIS_CALLS_WEBHOOK_URL.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        print("Jarvis Discord routing blocked: set JARVIS_CALLS_CHANNEL_ID and JARVIS_CALLS_WEBHOOK_URL.")
        return ""
    if time.monotonic() - _JARVIS_WEBHOOK_VERIFIED_AT > 60:
        try:
            check = S.get(JARVIS_CALLS_WEBHOOK_URL, timeout=8)
            check.raise_for_status()
            actual_channel_id = str(check.json().get("channel_id", ""))
            if actual_channel_id != JARVIS_CALLS_CHANNEL_ID:
                _JARVIS_WEBHOOK_VERIFIED = False
                print("Jarvis Discord routing blocked: webhook channel does not match JARVIS_CALLS_CHANNEL_ID.")
                return ""
            _JARVIS_WEBHOOK_VERIFIED = True
            _JARVIS_WEBHOOK_VERIFIED_AT = time.monotonic()
        except Exception as exc:
            _JARVIS_WEBHOOK_VERIFIED = False
            print(f"Jarvis Discord webhook verification failed: {type(exc).__name__}.")
            return ""
    return JARVIS_CALLS_WEBHOOK_URL if _JARVIS_WEBHOOK_VERIFIED else ""

# Keep analysis cadence independent from the Discord message cadence.
SCAN_SECONDS = 3.0
DISCORD_BOARD_UPDATE_SECONDS = max(10, int(os.getenv("MULTI_DISCORD_REFRESH_SECONDS", "15")))
SIGNAL_REPEAT_SECONDS = int(os.getenv("SIGNAL_REPEAT_SECONDS", "30"))
# Realistic paper portfolio only. These settings never place real orders.
PAPER_STARTING_BANKROLL = max(1000.0, float(os.getenv("PAPER_STARTING_BANKROLL_USD", "100000")))
PAPER_GOAL_USD = max(PAPER_STARTING_BANKROLL, float(os.getenv("PAPER_GOAL_USD", "1000000")))
PAPER_POSITION_FRACTION = min(0.05, max(0.001, float(os.getenv("PAPER_POSITION_FRACTION", "0.01"))))
# Hard account-wide exposure ceiling: 5% of the original bankroll, not 5% per trade.
PAPER_TOTAL_EXPOSURE_FRACTION = 0.05
JARVIS_KNOWLEDGE_URL=os.getenv("JARVIS_KNOWLEDGE_URL","").strip()
JARVIS_KNOWLEDGE_TOKEN=os.getenv("JARVIS_KNOWLEDGE_TOKEN","").strip()
_JARVIS_CACHE={}
_JARVIS_LAST_PUBLISH={}
_JARVIS_LAST_ERROR=0.0
_JARVIS_PUBLISH_POOL=ThreadPoolExecutor(max_workers=6,thread_name_prefix="jarvis-knowledge-publish")


def jarvis_peer_context(asset, timeframe):
    """Read fresh market verdicts from the other Jarvis bot(s)."""
    key=(str(asset).upper(),int(timeframe)); stamp=time.time()
    cached=_JARVIS_CACHE.get(key)
    if cached and stamp-cached[0]<30:return cached[1]
    result={"events":[],"score":0,"side":"WAIT","sources":[]}
    if not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:
        _JARVIS_CACHE[key]=(stamp,result);return result
    try:
        response=requests.get(JARVIS_KNOWLEDGE_URL,
            params={"asset":key[0],"timeframe":key[1],"limit":24},
            headers={"x-jarvis-token":JARVIS_KNOWLEDGE_TOKEN},timeout=5.0)
        response.raise_for_status();payload=response.json();events=payload.get("events",[])
        latest={}; settled={}
        for event in events:
            bot=str(event.get("bot","")).lower()
            if bot in {"","multi"}:continue
            if event.get("event_type")=="settled_outcome":
                settled.setdefault(bot,[]).append(event)
                continue
            if event.get("event_type")!="market_snapshot":continue
            try:
                event_at=datetime.fromisoformat(str(event.get("received_at","")).replace("Z","+00:00"))
                age=(datetime.now(timezone.utc)-event_at).total_seconds()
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
        # Archived Discord scanner outcomes are a separate long-run prior.
        # Corrected FLIPs stay separate and are not counted as losses or wins.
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
            history["multi_archive"]={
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
                "side":"UP" if score>0.25 else "DOWN" if score< -0.25 else "WAIT",
                "sources":list(latest.keys()),"history":history,"brain_history":brain_history}
    except Exception:pass
    _JARVIS_CACHE[key]=(stamp,result);return result


def _send_jarvis_knowledge_event(event, stamp):
    """Perform shared-knowledge HTTP work off the market-analysis thread."""
    global _JARVIS_LAST_ERROR
    try:
        response=requests.post(JARVIS_KNOWLEDGE_URL,json=event,
            headers={"x-jarvis-token":JARVIS_KNOWLEDGE_TOKEN},timeout=5.0)
        response.raise_for_status()
    except Exception:
        if stamp-_JARVIS_LAST_ERROR>60:
            print("Jarvis shared knowledge is temporarily unavailable; local learning remains active.",flush=True)
            _JARVIS_LAST_ERROR=stamp


def jarvis_publish(event, force=False):
    """Queue compact market snapshots so shared-knowledge HTTP never blocks a scan."""
    if not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:return
    key=(str(event.get("asset","")).upper(),int(event.get("timeframe",5)),str(event.get("event_type","market_snapshot")))
    stamp=time.time()
    if not force and stamp-_JARVIS_LAST_PUBLISH.get(key,0)<10:return
    _JARVIS_LAST_PUBLISH[key]=stamp
    try:
        _JARVIS_PUBLISH_POOL.submit(_send_jarvis_knowledge_event,dict(event),stamp)
    except RuntimeError:
        return


def jarvis_publish_batch(events, max_workers=12):
    """Queue settled market memories on the shared publisher pool."""
    events=list(events or [])
    if not events or not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:return
    for event in events:
        jarvis_publish(event,force=True)

DAILY_LOSS_LIMIT = max(1.0, float(os.getenv("DAILY_LOSS_LIMIT_USD", str(PAPER_STARTING_BANKROLL * 0.01))))
MAX_OPEN = min(10, max(1, int(os.getenv("MAX_OPEN_PAPER_TRADES", "5"))))
# Empirical entry gate: observed settled outcomes, not a fabricated probability.
MIN_ENTRY_CONFIDENCE = 60.0
MIN_CONFIDENCE_SAMPLE = 12
STOP_ROI = -0.14  # Maximum planned loss trigger; fills can slip in a thin market.
PARTIAL_PROFIT_ROI = 0.10
TARGET_PROFIT_ROI = 0.30
SCALP_MIN_TARGET_ROI = 0.10
SCALP_MAX_TARGET_ROI = 0.50
SCALP_PARTIAL_PROFIT_ROI = 0.10
SCALP_STOP_ROI = -0.08
TRAILING_GIVEBACK = 0.04
MIN_DEPTH = max(1000.00, float(os.getenv("MIN_BOOK_DEPTH_USD", "1000")))
MAX_SPREAD = min(0.025, float(os.getenv("MAX_SPREAD", "0.025")))
MIN_ASK, MAX_ASK = 0.25, 0.75
# Seven-asset scan universe. Assets without a currently listed Polymarket
# short-window contract are skipped cleanly; the scanner never fabricates a market.
TOP_ASSETS = ("BTC","ETH","SOL","XRP","DOGE","BNB","HYPE")
TIMEFRAMES = {a: (5, 15) for a in TOP_ASSETS}
SYMBOLS = {a: f"{a}USDT" for a in TOP_ASSETS}
_DISCOVERY_CACHE = {}
_CANDLE_CACHE = {}
_ASSET_CYCLE = 0
_ASSETS_PER_CYCLE = 3
_LATEST_LINES = {}
S = requests.Session(); S.headers.update({"User-Agent": "Poly-Multi-Asset-Paper-Scanner/1.0"})
_HTTP_LOCAL = threading.local()
_BOOK_STATS_CACHE = {}
_BOOK_STATS_CACHE_LOCK = threading.Lock()
_BOOK_STATS_CACHE_TTL = 30.0

# Persistent outbound event stream to the standalone website. The bot never
# waits on the dashboard: tape callbacks enqueue events and this worker ships them.
_WEBSITE_WS_URL = os.getenv("WEBSITE_FEED_WS_URL", "").strip()
_WEBSITE_TOKEN = os.getenv("WEBSITE_FEED_TOKEN", "").strip()
_WEBSITE_EVENTS = queue.Queue(maxsize=20000)
_WEBSITE_STREAM_STARTED = False

def _queue_website_event(event):
    if not _WEBSITE_WS_URL or not _WEBSITE_TOKEN: return
    try: _WEBSITE_EVENTS.put_nowait(event)
    except queue.Full:
        try: _WEBSITE_EVENTS.get_nowait()
        except queue.Empty: pass
        try: _WEBSITE_EVENTS.put_nowait(event)
        except queue.Full: pass

def _website_stream_reader(ws, stop_event, failures):
    """Read server control frames so Uvicorn ping frames receive prompt pong replies."""
    import websocket
    while not stop_event.is_set():
        try:
            # websocket-client sends the matching pong automatically when this
            # reader consumes a ping frame. Without a reader, Uvicorn's
            # keepalive ping can time out and close an otherwise healthy stream.
            ws.recv_data_frame(control_frame=True)
        except websocket.WebSocketTimeoutException:
            continue
        except Exception as exc:
            if not stop_event.is_set():
                try: failures.put_nowait(exc)
                except queue.Full: pass
            return


def _website_stream_worker():
    import websocket
    while True:
        ws = None
        reader_stop = threading.Event()
        reader_failures = queue.Queue(maxsize=1)
        try:
            ws = websocket.create_connection(
                _WEBSITE_WS_URL,
                header=[f"X-Feed-Token: {_WEBSITE_TOKEN}"],
                timeout=5, enable_multithread=True
            )
            ws.settimeout(2)
            reader = threading.Thread(
                target=_website_stream_reader,
                args=(ws, reader_stop, reader_failures),
                daemon=True,
                name="website-live-event-reader",
            )
            reader.start()
            print("Standalone website live event stream connected.", flush=True)
            while True:
                try:
                    failure = reader_failures.get_nowait()
                except queue.Empty:
                    failure = None
                if failure is not None:
                    raise failure
                try:
                    event = _WEBSITE_EVENTS.get(timeout=1)
                except queue.Empty:
                    if not reader.is_alive():
                        raise RuntimeError("Website event stream reader stopped")
                    continue
                try:
                    ws.send(json.dumps(event, separators=(",", ":"), default=str))
                except Exception:
                    # Preserve the event across a short reconnect when capacity allows.
                    try: _WEBSITE_EVENTS.put_nowait(event)
                    except queue.Full: pass
                    raise
        except Exception as exc:
            reader_stop.set()
            if ws:
                try: ws.close()
                except Exception: pass
            print(f"Website event stream reconnecting: {type(exc).__name__}", flush=True)
            time.sleep(1)

def _start_website_stream():
    global _WEBSITE_STREAM_STARTED
    if not _WEBSITE_WS_URL or not _WEBSITE_TOKEN or _WEBSITE_STREAM_STARTED: return
    _WEBSITE_STREAM_STARTED = True
    set_live_event_sink(_queue_website_event)
    threading.Thread(target=_website_stream_worker, daemon=True, name="website-live-event-stream").start()



def now(): return datetime.now(timezone.utc)
def iso(): return now().isoformat()
def jlist(v):
    if isinstance(v, list): return v
    if isinstance(v, str):
        try:
            x=json.loads(v); return x if isinstance(x,list) else []
        except Exception: return []
    return []
def get(url, params=None):
    # Thread-local sessions allow independent market requests to run concurrently.
    session=getattr(_HTTP_LOCAL,"session",None)
    if session is None:
        session=requests.Session()
        session.headers.update({"User-Agent":"Poly-Multi-Asset-Paper-Scanner/1.0"})
        _HTTP_LOCAL.session=session
    r=session.get(url,params=params,timeout=(3,8)); r.raise_for_status(); return r.json()
def send(text, embed=None):
    voice_text = str(text or "")
    for item in (embed if isinstance(embed, list) else ([embed] if embed else [])):
        if isinstance(item, dict):
            voice_text += " " + str(item.get("title", "")) + " " + str(item.get("description", ""))
            for field in item.get("fields", []):
                if isinstance(field, dict):
                    voice_text += " " + str(field.get("name", "")) + " " + str(field.get("value", ""))
    publish_jarvis_voice_announcement(voice_text)
    webhook = verified_jarvis_calls_webhook()
    if not webhook:
        return False
    payload={"content":text[:1900], "allowed_mentions":{"parse":[]}}
    if embed: payload["embeds"]=embed if isinstance(embed,list) else [embed]
    alert_type = classify_jarvis_alert(voice_text)
    try:
        return send_jarvis_webhook_alert(payload, alert_type=alert_type)
    except Exception as e: print(f"Discord send failed: {type(e).__name__}: {e}"); return False


def trade_event_embed(asset, timeframe, side, event, trade_type, entry, bid,
                      roi, tech, imbalance=0.0, detail="", target=None, stop=None,
                      target_roi=None, stop_roi=None, max_hold_minutes=None):
    """Premium multi-asset paper-trade event card; percentages are heuristic strength, not odds."""
    side=str(side).upper()
    down=side=="DOWN"
    direction="🔴 DOWN" if down else "🟢 UP"
    color=0xEF4444 if down else 0x22C55E
    event=str(event).upper()
    if "FLIP" in event:
        title=f"🟠 FLIP / REASSESS · {asset} {timeframe}m"
        color=0xF59E0B
    elif "EXIT" in event or "SELL" in event or "STOP" in event:
        title=f"🔴 SELL / EXIT · {asset} {timeframe}m"
        color=0xEF4444
    elif "ENTRY" in event:
        title=f"{'⚡ SCALP' if trade_type=='SCALP' else '🎯 HOLD'} {side} · {asset} {timeframe}m"
    else:
        title=f"{'🔴' if down else '🟢'} {event} · {asset} {timeframe}m"
    score=max(0,min(100,abs(int((tech or {}).get("score",0)))*20))
    risk=flip_risk(tech or {},side,imbalance) if side in ("UP","DOWN") else 50
    hold=max(0,min(100,100-risk))
    bar=color_pct_bar(hold,'🟥' if down else '🟩',12)
    flipbar=color_pct_bar(risk,'🟧',10)
    def px(v): return f"${float(v):.3f}" if v is not None else "—"
    target_label=(f"{float(target_roi)*100:+.1f}% contract ROI" if target_roi is not None else "contract target")
    stop_label=(f"{float(stop_roi)*100:+.1f}% contract ROI" if stop_roi is not None else "contract stop")
    hold_label=f"Max hold: {int(max_hold_minutes)}m" if max_hold_minutes is not None else "Exit at target/stop or signal invalidation"
    fields=[
        {"name":"TRADE CALL","value":f"**{trade_type} {side}**\n{target_label} · {stop_label}\n{hold_label}","inline":False},
        {"name":"HOLD PRESSURE","value":f"**{hold}%**\n{bar}","inline":True},
        {"name":"FLIP RISK","value":f"**{risk}%**\n{flipbar}","inline":True},
        {"name":"CONTRACT ENTRY / LIVE BID","value":f"{px(entry)} / {px(bid)}","inline":True},
        {"name":"CONTRACT P&L","value":f"**{roi*100:+.2f}%** (ask entry → current bid)","inline":True},
        {"name":"TARGET / STOP CONTRACT PRICE","value":f"{px(target)} / {px(stop)}","inline":True},
        {"name":"EXIT RULE","value":str(detail or "Exit at target, stop, time limit, or signal invalidation.")[:850],"inline":False}
    ]
    return {"title":title,"description":"Uses the selected UP/DOWN contract's live bid/ask. P&L and target percentages are calculated from contract prices; pressure is heuristic, not a win probability.","color":color,"fields":fields,"footer":{"text":"Multi-asset paper trading · no real orders submitted"},"timestamp":iso()}


def send_signal_once(c, key, message):
    """Repeat a current paper signal only after its cooldown; avoid scan-loop spam."""
    row=c.execute("SELECT sent_at FROM signal_alerts WHERE alert_key=?",(key,)).fetchone()
    if row and time.time()-float(row["sent_at"])<SIGNAL_REPEAT_SECONDS: return False
    if send(message):
        c.execute("INSERT INTO signal_alerts(alert_key,sent_at) VALUES(?,?) ON CONFLICT(alert_key) DO UPDATE SET sent_at=excluded.sent_at",(key,time.time()))
        c.commit()
        print(f"Discord paper signal sent: {key}",flush=True)
        return True
    return False


def db():
    c=sqlite3.connect(DB_PATH); c.row_factory=sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
    CREATE TABLE IF NOT EXISTS calls(
      id INTEGER PRIMARY KEY, market_id TEXT NOT NULL, slug TEXT NOT NULL, asset TEXT NOT NULL,
      timeframe INTEGER NOT NULL, side TEXT NOT NULL, token_id TEXT NOT NULL,
      entry REAL NOT NULL, stake REAL NOT NULL, qty REAL NOT NULL, score INTEGER NOT NULL,
      features TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
      remaining_qty REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
      partial_taken INTEGER NOT NULL DEFAULT 0, last_action TEXT NOT NULL DEFAULT '',
      last_mark REAL NOT NULL DEFAULT 0, peak_mark REAL NOT NULL DEFAULT 0,
      result TEXT, pnl REAL, resolved_at TEXT, UNIQUE(market_id,side));
    CREATE TABLE IF NOT EXISTS observations(
      id INTEGER PRIMARY KEY, asset TEXT NOT NULL, timeframe INTEGER NOT NULL,
      market_id TEXT NOT NULL, side TEXT NOT NULL, score INTEGER NOT NULL,
      features TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS bot_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS paper_ledger(
      id INTEGER PRIMARY KEY, call_id INTEGER, event TEXT NOT NULL, asset TEXT NOT NULL,
      side TEXT NOT NULL, amount REAL NOT NULL, price REAL NOT NULL DEFAULT 0,
      qty REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
      balance_after REAL NOT NULL, details TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS signal_alerts(
      alert_key TEXT PRIMARY KEY, sent_at REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS snipe_ticks(
      market_id TEXT NOT NULL, side TEXT NOT NULL, ask REAL NOT NULL, ts REAL NOT NULL,
      PRIMARY KEY(market_id,side));
    CREATE TABLE IF NOT EXISTS snipe_journal(
      id INTEGER PRIMARY KEY, market_id TEXT NOT NULL, asset TEXT NOT NULL,
      timeframe INTEGER NOT NULL, side TEXT NOT NULL, entry REAL NOT NULL,
      created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
      result TEXT, resolved_at TEXT, last_check REAL NOT NULL DEFAULT 0,
      features TEXT NOT NULL DEFAULT '{}', UNIQUE(market_id,asset,timeframe,side));
    CREATE TABLE IF NOT EXISTS brain_vote_journal(
      id INTEGER PRIMARY KEY, market_id TEXT NOT NULL, asset TEXT NOT NULL,
      timeframe INTEGER NOT NULL, side TEXT NOT NULL, brain TEXT NOT NULL,
      vote TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
      result TEXT, winning_side TEXT, created_at TEXT NOT NULL, resolved_at TEXT,
      UNIQUE(market_id,asset,timeframe,side,brain));
    CREATE TABLE IF NOT EXISTS forecast_journal(
      market_id TEXT NOT NULL, timeframe INTEGER NOT NULL, slug TEXT NOT NULL,
      asset TEXT NOT NULL, initial_side TEXT NOT NULL, current_side TEXT NOT NULL,
      flip_count INTEGER NOT NULL DEFAULT 0, side_history TEXT NOT NULL DEFAULT '[]',
      features TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'OPEN',
      outcome TEXT, winning_side TEXT, last_seen REAL NOT NULL,
      last_check REAL NOT NULL DEFAULT 0, resolved_at TEXT,
      PRIMARY KEY(market_id,timeframe));
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_brain_vote_status_market ON brain_vote_journal(status,market_id,asset,timeframe)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_forecast_status_market ON forecast_journal(status,market_id,asset,timeframe)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_calls_status_id ON calls(status,id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_calls_status_asset_resolved ON calls(status,asset,resolved_at,id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_calls_status_asset_timeframe ON calls(status,asset,timeframe)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_forecast_status_resolved ON forecast_journal(status,resolved_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_forecast_status_asset_tf_resolved ON forecast_journal(status,asset,timeframe,resolved_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_snipe_status_asset_tf_resolved ON snipe_journal(status,asset,timeframe,resolved_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_brain_vote_status_result_brain ON brain_vote_journal(status,result,brain)")
    try:
        c.execute("CREATE INDEX IF NOT EXISTS idx_calls_status_trade_mode ON calls(status,UPPER(COALESCE(json_extract(features,'$.trade_mode'),'HOLD')),resolved_at,id)")
    except sqlite3.OperationalError:
        pass
    # Safe additive migrations for databases created by an earlier draft.
    snipe_cols={r[1] for r in c.execute("PRAGMA table_info(snipe_journal)")}
    if "last_check" not in snipe_cols:
        c.execute("ALTER TABLE snipe_journal ADD COLUMN last_check REAL NOT NULL DEFAULT 0")
    if "features" not in snipe_cols:
        c.execute("ALTER TABLE snipe_journal ADD COLUMN features TEXT NOT NULL DEFAULT '{}'")
    forecast_cols={r[1] for r in c.execute("PRAGMA table_info(forecast_journal)")}
    if "pending_side" not in forecast_cols:
        c.execute("ALTER TABLE forecast_journal ADD COLUMN pending_side TEXT NOT NULL DEFAULT ''")
    if "pending_count" not in forecast_cols:
        c.execute("ALTER TABLE forecast_journal ADD COLUMN pending_count INTEGER NOT NULL DEFAULT 0")
    cols={r[1] for r in c.execute("PRAGMA table_info(calls)")}
    for name,decl in {
        "remaining_qty":"REAL NOT NULL DEFAULT 0", "realized_pnl":"REAL NOT NULL DEFAULT 0",
        "partial_taken":"INTEGER NOT NULL DEFAULT 0", "last_action":"TEXT NOT NULL DEFAULT ''",
        "last_mark":"REAL NOT NULL DEFAULT 0", "peak_mark":"REAL NOT NULL DEFAULT 0"
    }.items():
        if name not in cols: c.execute(f"ALTER TABLE calls ADD COLUMN {name} {decl}")
    c.execute("UPDATE calls SET remaining_qty=qty WHERE status='OPEN' AND remaining_qty=0 AND qty>0")
    c.commit()
    portfolio_init(c)
    return c


def bot_state_value(c, key, default="0"):
    row=c.execute("SELECT value FROM bot_state WHERE key=?",(key,)).fetchone()
    return row["value"] if row else default


def set_bot_state(c, key, value):
    c.execute("INSERT INTO bot_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key,str(value)))


def add_ledger(c, call_id, event, asset, side, amount, price, qty, realized_pnl, balance, details=""):
    c.execute("INSERT INTO paper_ledger(call_id,event,asset,side,amount,price,qty,realized_pnl,balance_after,details,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              (call_id,event,asset,side,float(amount),float(price or 0),float(qty or 0),
               float(realized_pnl or 0),float(balance),str(details)[:300],iso()))


def portfolio_init(c):
    """Create the persistent paper account once; never reset it on service restarts."""
    row=c.execute("SELECT value FROM bot_state WHERE key='paper_starting_bankroll'").fetchone()
    if row: return
    starting=float(PAPER_STARTING_BANKROLL)
    open_rows=c.execute("SELECT * FROM calls WHERE status='OPEN' ORDER BY id").fetchall()
    reserved=sum(float(x["stake"] or 0) for x in open_rows)
    cash=max(0.0,starting-reserved)
    set_bot_state(c,"paper_starting_bankroll",starting)
    set_bot_state(c,"paper_goal_usd",PAPER_GOAL_USD)
    set_bot_state(c,"paper_cash",cash)
    set_bot_state(c,"paper_account_created_at",iso())
    for x in open_rows:
        add_ledger(c,x["id"],"LEGACY_OPEN",x["asset"],x["side"],-float(x["stake"] or 0),
                   x["entry"],x["qty"],0,cash,"Existing paper position carried into account")
    c.commit()
    print(f"Paper account initialized: ${starting:,.2f} start · ${cash:,.2f} cash · ${PAPER_GOAL_USD:,.2f} goal",flush=True)


def portfolio_metrics(c):
    starting=float(bot_state_value(c,"paper_starting_bankroll",str(PAPER_STARTING_BANKROLL)))
    goal=float(bot_state_value(c,"paper_goal_usd",str(PAPER_GOAL_USD)))
    cash=float(bot_state_value(c,"paper_cash",str(starting)))
    rows=c.execute("SELECT entry,stake,remaining_qty,realized_pnl,last_mark,status FROM calls WHERE status='OPEN'").fetchall()
    invested=sum(float(x["entry"] or 0)*float(x["remaining_qty"] or 0) for x in rows)
    market_value=sum(float(x["last_mark"] or x["entry"] or 0)*float(x["remaining_qty"] or 0) for x in rows)
    unrealized=sum((float(x["last_mark"] or x["entry"] or 0)-float(x["entry"] or 0))*float(x["remaining_qty"] or 0) for x in rows)
    realized_account=float(c.execute("SELECT COALESCE(SUM(realized_pnl),0) n FROM paper_ledger WHERE event IN ('PARTIAL_EXIT','EXIT','SETTLEMENT')").fetchone()["n"])
    equity=cash+market_value
    total_pnl=equity-starting
    progress=max(0.0,min(100.0,(equity-starting)/max(1.0,goal-starting)*100))
    return {"starting":starting,"goal":goal,"cash":cash,"invested":invested,"market_value":market_value,
            "equity":equity,"realized_pnl":realized_account,"unrealized_pnl":unrealized,
            "total_pnl":total_pnl,"goal_progress":progress,"open_positions":len(rows)}


def daily_paper_pnl(c):
    today=now().date().isoformat()
    closed=float(c.execute("SELECT COALESCE(SUM(pnl),0) n FROM calls WHERE status='RESOLVED' AND substr(resolved_at,1,10)=?",(today,)).fetchone()["n"])
    open_rows=c.execute("SELECT entry,remaining_qty,realized_pnl,last_mark FROM calls WHERE status='OPEN' AND substr(created_at,1,10)=?",(today,)).fetchall()
    open_pnl=sum(float(x["realized_pnl"] or 0)+(float(x["last_mark"] or x["entry"])-float(x["entry"]))*float(x["remaining_qty"] or 0) for x in open_rows)
    return closed+open_pnl


def discover(asset, tf):
    """Find and verify the current (or nearest upcoming) crypto Up/Down market."""
    if asset not in TIMEFRAMES or tf not in (5, 15):
        return None

    prefix = asset.lower()
    seconds = tf * 60
    slot = int(time.time()) // seconds * seconds
    cache_key = (asset, tf, slot)
    cached = _DISCOVERY_CACHE.get(cache_key)
    # A verified contract is stable for its 5m/15m round. Reuse it across
    # scan cycles; the slot in cache_key changes automatically at rollover.
    # Negative results stay short-lived so newly listed markets are detected quickly.
    positive_ttl=max(1.0,seconds-(time.time()-slot)+1.0)
    if cached and time.time() - cached[0] < (positive_ttl if cached[1] else 3.0):
        return cached[1]

    now_ts = time.time()
    # Current round first, then the next round. The previous round is already
    # expired by construction and was wasting API calls on every discovery.
    for stamp in (slot, slot + seconds):
        slug = f"{prefix}-updown-{tf}m-{stamp}"
        records = []
        event_slug_verified = False

        def collect(payload, exact_event=False):
            nonlocal event_slug_verified
            if isinstance(payload, list):
                for item in payload:
                    collect(item, exact_event=exact_event)
            elif isinstance(payload, dict):
                if str(payload.get("slug", "")).lower() == slug:
                    event_slug_verified = True
                markets = payload.get("markets")
                if isinstance(markets, list):
                    for market in markets:
                        if isinstance(market, dict):
                            item = dict(market)
                            if not item.get("slug") and exact_event:
                                item["_verified_event_slug"] = slug
                            records.append(item)
                # A market endpoint may return a market directly.
                if payload.get("clobTokenIds") or payload.get("tokenIds"):
                    item = dict(payload)
                    if exact_event and not item.get("slug"):
                        item["_verified_event_slug"] = slug
                    records.append(item)

        # Try the exact event route first; use alternate Gamma routes only
        # when it didn't return a verifiable market.
        try:
            collect(get(f"{GAMMA}/events/slug/{slug}"), exact_event=True)
        except Exception as e:
            print(f"Gamma event-slug lookup {slug}: {type(e).__name__}: {str(e)[:100]}", flush=True)

        def verified_market():
            for market in records:
                market_slug = str(market.get("slug") or market.get("_verified_event_slug") or "").lower()
                if market_slug != slug:
                    continue
                active_value = market.get("active", True)
                closed_value = market.get("closed", False)
                active = str(active_value).strip().lower() not in ("false", "0", "no")
                closed = str(closed_value).strip().lower() in ("true", "1", "yes")
                token_ids = jlist(market.get("clobTokenIds") or market.get("tokenIds"))
                outcomes = jlist(market.get("outcomes"))
                normalized = [str(x).strip().lower() for x in outcomes]
                if not active or closed or len(token_ids) < 2 or len(outcomes) < 2:
                    continue
                if not (("up" in normalized or "yes" in normalized) and
                        ("down" in normalized or "no" in normalized)):
                    continue
                market["_tokens"] = token_ids
                market["_outcomes"] = outcomes
                market["_verified_slug"] = slug
                return market
            return None

        chosen = verified_market()
        if chosen is None:
            # Gamma sometimes returns an empty event-by-slug response while
            # the same event is available through its filtered collection.
            try:
                collect(get(f"{GAMMA}/events", {"slug": slug, "limit": 5}), exact_event=True)
            except Exception as e:
                print(f"Gamma events query {slug}: {type(e).__name__}: {str(e)[:100]}", flush=True)
            chosen = verified_market()

        if chosen is None:
            try:
                collect(get(f"{GAMMA}/markets/slug/{slug}"))
            except Exception as e:
                print(f"Gamma market-slug lookup {slug}: {type(e).__name__}: {str(e)[:100]}", flush=True)
            chosen = verified_market()

        if chosen is None:
            try:
                collect(get(f"{GAMMA}/markets", {"slug": slug, "limit": 5}))
            except Exception as e:
                print(f"Gamma markets query {slug}: {type(e).__name__}: {str(e)[:100]}", flush=True)
            chosen = verified_market()

        if chosen is not None:
            # The current round is preferred; the next round is only a safe
            # fallback if current metadata has not appeared yet.
            market_start = stamp
            if market_start <= now_ts < market_start + seconds:
                _DISCOVERY_CACHE[cache_key] = (time.time(), chosen)
                print(f"Market verified: {asset} {tf}m {slug}", flush=True)
                return chosen
            if market_start > now_ts:
                _DISCOVERY_CACHE[cache_key] = (time.time(), chosen)
                print(f"Upcoming market verified: {asset} {tf}m {slug}", flush=True)
                return chosen

    print(f"Market discovery failed verification: {asset} {tf}m current and next slug.", flush=True)
    _DISCOVERY_CACHE[cache_key] = (time.time(), None)
    return None

def tokens(m):
    out={}
    for label, tid in zip(m.get("_outcomes",jlist(m.get("outcomes"))), m.get("_tokens",jlist(m.get("clobTokenIds")))):
        x=str(label).strip().lower()
        if x in ("up","yes"): out["UP"]=str(tid)
        elif x in ("down","no"): out["DOWN"]=str(tid)
    return out


def reference_candles(asset):
    if asset in SYMBOLS:
        cached=_CANDLE_CACHE.get(asset)
        # 1m candles do not need a REST download on every full scanner pass.
        # Refresh periodically while the live Binance stream supplies faster ticks.
        if cached and time.time()-cached[0]<15: return cached[1]
        rows=get("https://data-api.binance.vision/api/v3/klines", {"symbol":SYMBOLS[asset],"interval":"1m","limit":100})
        candles=[(float(r[4]),float(r[5]),float(r[2]),float(r[3])) for r in rows[:-1]]
        _CANDLE_CACHE[asset]=(time.time(),candles)
        return candles
    # XAUUSD=X is an indicative public reference feed, not the Polymarket settlement oracle.
    data=get(f"{YAHOO}/XAUUSD=X", {"range":"1d","interval":"1m"})
    result=data["chart"]["result"][0]; q=result["indicators"]["quote"][0]
    closes=q.get("close") or []; volumes=q.get("volume") or [0]*len(closes)
    return [(float(p),float(v or 0)) for p,v in zip(closes,volumes) if p is not None]


def indicators(candles, timeframe=5, peer_context=None):
    """Independent horizon model: fast 5m structure vs broader 15m structure."""
    timeframe=15 if int(timeframe)==15 else 5
    closes=[x[0] for x in candles]; vols=[x[1] for x in candles]
    highs=[x[2] if len(x)>2 else x[0] for x in candles]
    lows=[x[3] if len(x)>3 else x[0] for x in candles]
    if len(closes)<55: raise RuntimeError(f"Reference feed only returned {len(closes)} completed candles")
    fast_n,mid_n,horizon_n=(1,3,5) if timeframe==5 else (3,5,15)
    ema_fast_n,ema_mid_n,ema_slow_n=(9,21,50) if timeframe==5 else (15,30,60)
    rsi_n=14 if timeframe==5 else 21
    recent_window=20 if timeframe==5 else 45
    recent_high=max(highs[-recent_window:]); recent_low=min(lows[-recent_window:])
    range_position=100*(closes[-1]-recent_low)/max(1e-12,recent_high-recent_low)
    range_pct=100*(recent_high-recent_low)/max(1e-12,closes[-1])
    def ema(vals,n):
        a=2/(n+1); out=[vals[0]]
        for x in vals[1:]: out.append(a*x+(1-a)*out[-1])
        return out
    changes=[closes[i]-closes[i-1] for i in range(1,len(closes))]
    gains=[max(x,0) for x in changes[-rsi_n:]]; losses=[max(-x,0) for x in changes[-rsi_n:]]
    ag=sum(gains)/rsi_n; al=sum(losses)/rsi_n; rsi=100-(100/(1+ag/al)) if al else (100 if ag else 50)
    e_fast,e_mid,e_slow=ema(closes,ema_fast_n),ema(closes,ema_mid_n),ema(closes,ema_slow_n)
    macd_fast_n,macd_slow_n=(12,26) if timeframe==5 else (18,39)
    macd_fast,macd_slow=ema(closes,macd_fast_n),ema(closes,macd_slow_n)
    macd=macd_fast[-1]-macd_slow[-1]; prev=macd_fast[-2]-macd_slow[-2]
    move1=(closes[-1]/closes[-2]-1)*100; move3=(closes[-1]/closes[-4]-1)*100; move10=(closes[-1]/closes[-11]-1)*100
    fast_move=(closes[-1]/closes[-1-fast_n]-1)*100; mid_move=(closes[-1]/closes[-1-mid_n]-1)*100
    horizon_move=(closes[-1]/closes[-1-horizon_n]-1)*100
    volume_window=10 if timeframe==5 else 20
    vavg=sum(vols[-(volume_window+1):-1])/max(1,len(vols[-(volume_window+1):-1])); vr=vols[-1]/vavg if vavg else 0
    floor=0.035 if timeframe==5 else 0.055
    votes=[1 if e_fast[-1]>e_mid[-1]>e_slow[-1] else -1 if e_fast[-1]<e_mid[-1]<e_slow[-1] else 0,
           1 if 52<=rsi<=68 else -1 if 32<=rsi<=48 else 0,
           1 if macd>prev else -1 if macd<prev else 0,
           1 if mid_move>=floor and horizon_move>0 else -1 if mid_move<=-floor and horizon_move<0 else 0,
           1 if vr>=1.1 and mid_move>0 else -1 if vr>=1.1 and mid_move<0 else 0]
    up_votes=votes.count(1); down_votes=votes.count(-1)
    chart_score=sum(votes)
    peer_context=peer_context or {}
    peer_score=int(peer_context.get("score",0) or 0)
    peer_side=str(peer_context.get("side","WAIT")).upper()
    majority_side="UP" if up_votes>=3 else "DOWN" if down_votes>=3 else ("UP" if chart_score>0 else "DOWN" if chart_score<0 else ("UP" if move1>=0 else "DOWN"))
    peer_conflict=peer_side in ("UP","DOWN") and peer_side!=majority_side
    return {"timeframe":timeframe,"score":chart_score,"side":majority_side,"up_votes":up_votes,"down_votes":down_votes,
            "peer_score":peer_score,"peer_side":peer_side,"peer_conflict":peer_conflict,
            "rsi":rsi,"move1":move1,"move3":move3,"move10":move10,"fast_move_pct":fast_move,
            "mid_move_pct":mid_move,"horizon_move_pct":horizon_move,"volume_ratio":vr,"price":closes[-1],
            "range_high":recent_high,"range_low":recent_low,"range_position":range_position,"range_pct":range_pct,"votes":votes}


def book_stats(token):
    """Prefer fresh WebSocket books; reuse only very recent REST fallbacks."""
    token=str(token or "")
    if not token: return None
    live=streamed_book_stats(token)
    if live: return live
    now_ts=time.time()
    with _BOOK_STATS_CACHE_LOCK:
        cached=_BOOK_STATS_CACHE.get(token)
        if cached and now_ts-cached[0] <= _BOOK_STATS_CACHE_TTL:
            result=dict(cached[1])
            result["snapshot_age_seconds"]=round(max(0.0,now_ts-cached[0]),2)
            return result
    try:
        b=get(f"{CLOB}/book",{"token_id":token})
        bids=sorted(b.get("bids",[]),key=lambda x:float(x["price"]),reverse=True)
        asks=sorted(b.get("asks",[]),key=lambda x:float(x["price"]))
        if not bids or not asks:return None
        bid=float(bids[0]["price"]); ask=float(asks[0]["price"])
        bd=sum(float(x["price"])*float(x["size"]) for x in bids[:10])
        ad=sum(float(x["price"])*float(x["size"]) for x in asks[:10])
        top3_bd=sum(float(x["price"])*float(x["size"]) for x in bids[:3])
        top3_ad=sum(float(x["price"])*float(x["size"]) for x in asks[:3])
        result={"bid":bid,"ask":ask,"spread":ask-bid,"depth":min(bd,ad),
                "imbalance":(bd-ad)/max(1,bd+ad),
                "top3_imbalance":(top3_bd-top3_ad)/max(1,top3_bd+top3_ad),
                "top3_bid_depth":top3_bd,"top3_ask_depth":top3_ad,
                "source":"REST snapshot","snapshot_age_seconds":0.0}
    except Exception:
        return None
    with _BOOK_STATS_CACHE_LOCK:
        _BOOK_STATS_CACHE[token]=(time.time(),result)
        if len(_BOOK_STATS_CACHE)>800:
            oldest=min(_BOOK_STATS_CACHE,key=lambda key:_BOOK_STATS_CACHE[key][0])
            _BOOK_STATS_CACHE.pop(oldest,None)
    return dict(result)


def book_stats_fresh(stats, max_age=5.0):
    """A REST book older than five seconds may inform context, never authorize entry."""
    if not stats:return False
    source=str(stats.get("source","")).lower()
    if source and "rest" not in source:return True
    try:return float(stats.get("snapshot_age_seconds",0) or 0)<=float(max_age)
    except (TypeError,ValueError):return False


def prefetch_book_stats(token_ids, max_workers=4):
    """Warm a small batch of outcome books concurrently before evaluating a market."""
    ids=list(dict.fromkeys(str(token) for token in token_ids if token))
    if not ids:return
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=min(max(1,int(max_workers)),len(ids)),
                            thread_name_prefix="book-prefetch") as pool:
        futures=[pool.submit(book_stats,token) for token in ids]
        for future in as_completed(futures):
            try: future.result()
            except Exception: pass
def shared_learning_data():
    try: return json.loads(Path("data/shared_learning.json").read_text(encoding="utf-8"))
    except Exception: return {}

def btc_peer_summary():
    """Use the original BTC bot's published results as a conservative peer signal."""
    try:
        data=json.loads(Path("docs/data_btc.json").read_text(encoding="utf-8"))
        updated=datetime.fromisoformat(str(data.get("updated_at","")).replace("Z","+00:00"))
        if (now()-updated).total_seconds()>14400: return {}
        s=data.get("summary",{}); n=int(s.get("resolved_sample",0) or 0); wr=s.get("win_rate")
        return {"sample":n,"win_rate":float(wr) if wr is not None else None,"source":"original BTC dashboard","updated_at":data.get("updated_at")}
    except Exception: return {}

def update_shared_learning(c, bot="multi"):
    rows=c.execute("SELECT pnl FROM calls WHERE status='RESOLVED' ORDER BY id DESC LIMIT 50").fetchall()
    n=len(rows); wins=sum(float(r["pnl"] or 0)>0 for r in rows); losses=sum(float(r["pnl"] or 0)<0 for r in rows)
    data=shared_learning_data()
    data[bot]={"sample":n,"wins":wins,"losses":losses,"win_rate":round(100*wins/n,1) if n else None,"updated_at":iso()}
    data["updated_at"]=iso()
    Path("data").mkdir(exist_ok=True)
    Path("data/shared_learning.json").write_text(json.dumps(data,indent=2),encoding="utf-8")

def learning_adjustment(c, asset, tf):
    """Use resolved outcomes and market churn to tighten, never loosen, entries."""
    rows=c.execute(
        "SELECT outcome,flip_count FROM forecast_journal WHERE asset=? AND timeframe=? "
        "AND status='RESOLVED' ORDER BY resolved_at DESC LIMIT 30",(asset,tf)
    ).fetchall()
    n=len(rows)
    flips=sum(r["outcome"]=="FLIP" or int(r["flip_count"] or 0)>0 for r in rows)
    flip_rate=flips/n if n else 0.0
    peer=btc_peer_summary() or shared_learning_data().get("btc",{})
    peer_pause=peer.get("sample",0)>=10 and peer.get("win_rate") is not None and peer.get("win_rate")<45
    if n>=12:
        wins=sum(r["outcome"]=="WIN" for r in rows)
        losses=sum(r["outcome"]=="LOSS" for r in rows)
        decisive=wins+losses
        wr=100*wins/decisive if decisive else None
        weak=wr is not None and wr<55
        caution=(wr is not None and wr<55) or flip_rate>=0.30
        # Risk-first: pause earlier when enough resolved calls show a weak edge.
        pause=(wr is not None and wr<48) or flip_rate>=0.40 or peer_pause
        return {"sample":n,"threshold":5 if weak or peer_pause or flip_rate>=0.35 else 4,
                "pause":pause,"caution":caution,"win_rate":wr,"flips":flips,
                "flip_rate":flip_rate,"peer":peer}
    old=c.execute(
        "SELECT pnl FROM calls WHERE asset=? AND timeframe=? AND status='RESOLVED' "
        "ORDER BY resolved_at DESC LIMIT 30",(asset,tf)
    ).fetchall()
    old_n=len(old); old_w=sum(float(r["pnl"] or 0)>0 for r in old)
    old_wr=100*old_w/old_n if old_n else None
    weak=old_n>=12 and old_wr<55
    caution=(n>=8 and flip_rate>=0.30) or weak
    # Pause earlier on weak historical paper performance or frequent flips.
    pause=peer_pause or (old_n>=12 and old_wr<48) or (n>=12 and flip_rate>=0.40)
    return {"sample":n,"threshold":5 if peer_pause or weak or (n>=8 and flip_rate>=0.35) else 4,
            "pause":pause,"caution":caution,"win_rate":old_wr,"flips":flips,
            "flip_rate":flip_rate,"peer":peer}

def adaptive_forecast_side(c, market_id, tf, tech, exchange):
    """Use fresh exchange flow/book/chart evidence to recognize a real reversal, not a single noisy tick."""
    base=str(tech.get("side","WAIT"))
    if base not in ("UP","DOWN"):
        return base,"technical vote is mixed",False
    row=c.execute("SELECT current_side FROM forecast_journal WHERE market_id=? AND timeframe=?",
                   (str(market_id),int(tf))).fetchone()
    current=row["current_side"] if row else None
    ex=exchange or {}
    n=int(ex.get("trade_count",0) or 0)
    net=float(ex.get("net_flow_pct",0) or 0)
    imbalance=float(ex.get("validated_imbalance",ex.get("imbalance",0)) or 0)
    age=ex.get("trade_age"); book_age=ex.get("book_age"); quote_age=ex.get("quote_age")
    fresh=bool(ex.get("stream_connected")) and n>=4 and age is not None and float(age)<=2.5 and book_age is not None and float(book_age)<=2.5 and quote_age is not None and float(quote_age)<=2.5
    move=ex.get("trade_move_pct"); c1=ex.get("candle_1m_pct"); c5=ex.get("candle_5m_pct")
    sign=1 if base=="UP" else -1
    aligned_flow=fresh and net*sign>=15
    aligned_book=fresh and imbalance*sign>=0.08
    aligned_chart=c1 is not None and c5 is not None and float(c1)*sign>=0.04 and float(c5)*sign>=0.06
    aligned_move=move is not None and float(move)*sign>=0.03
    tech_aligned=(float(tech.get("score",0))*sign>=3 and
                  float(tech.get("move1",0))*sign>0 and float(tech.get("move3",0))*sign>0)

    # If the existing forecast is opposite the indicator vote, don't bounce back
    # on a lone indicator change. Require fresh spot flow plus at least one
    # other exchange/price confirmation before accepting the new direction.
    if current in ("UP","DOWN") and current!=base:
        supports=sum((aligned_flow,aligned_book,aligned_chart,aligned_move))
        if fresh and aligned_flow and supports>=2 and tech_aligned:
            return base,"FAST REVERSAL CONFIRMED by fresh flow plus independent market evidence",True
        return current,"holding prior direction; waiting for reversal confirmation",False

    # Current direction is under pressure. Moderate reversals need two consecutive
    # scans; extreme, multi-source reversals can be acted on immediately.
    against_flow=fresh and net*sign<=-18
    against_book=fresh and imbalance*sign<=-0.08
    against_chart=c1 is not None and c5 is not None and float(c1)*sign<=-0.04 and float(c5)*sign<=-0.06
    against_move=move is not None and float(move)*sign<=-0.03
    evidence=sum((against_flow,against_book,against_chart,against_move))
    if fresh and against_flow and evidence>=2:
        opposite="DOWN" if base=="UP" else "UP"
        return opposite,"FAST REVERSAL: opposing spot flow plus independent book/chart evidence",True
    return base,"base direction; no confirmed exchange reversal",False


def record_forecast(c, market, asset, tf, side, features, flip_reason="", immediate=False):
    """Track each asset/timeframe forecast and debounce reversals to avoid flip-flopping."""
    market_id=str(market.get("id","")); slug=str(market.get("slug",""))
    if not market_id: return side,"NO MARKET ID"
    if side not in ("UP","DOWN"):
        # Missing/neutral votes are not a reversal. Preserve the active forecast
        # until fresh opposite-side evidence actually invalidates it.
        existing=c.execute("SELECT current_side FROM forecast_journal WHERE market_id=? AND timeframe=?",
                            (market_id,tf)).fetchone()
        existing_side=str(existing["current_side"] or "").upper() if existing else ""
        if existing_side in ("UP","DOWN"):
            c.execute("UPDATE forecast_journal SET pending_side='',pending_count=0,last_seen=? WHERE market_id=? AND timeframe=?",
                      (time.time(),market_id,tf))
            c.commit()
            return existing_side,"HOLDING CURRENT SIDE · no confirmed opposing signal; gathering more market evidence"
        return "WAIT","NO DIRECTIONAL CALL · gathering fresh market evidence"
    row=c.execute("SELECT * FROM forecast_journal WHERE market_id=? AND timeframe=?",(market_id,tf)).fetchone()
    stamp=time.time()
    if row is None:
        history=[{"side":side,"at":iso(),"reason":"initial forecast"}]
        c.execute("INSERT OR IGNORE INTO forecast_journal(market_id,timeframe,slug,asset,initial_side,current_side,flip_count,side_history,features,last_seen,pending_side,pending_count) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (market_id,tf,slug,asset,side,side,0,json.dumps(history),json.dumps(features),stamp,"",0))
        c.commit()
        return side,"INITIAL FORECAST"
    current=row["current_side"]; flips=int(row["flip_count"])
    try: history=json.loads(row["side_history"] or "[]")
    except Exception: history=[]
    pending=str(row["pending_side"] or ""); pending_count=int(row["pending_count"] or 0)
    note="STABLE · holding current call"
    if side!=current:
        # Never flip on a single scan. A genuinely strong, fresh adaptive reversal
        # may switch immediately; all other reversals must persist across two scans.
        strong_reversal=bool(immediate and "FAST REVERSAL" in str(flip_reason).upper())
        if strong_reversal:
            pending=""; pending_count=0
            history.append({"side":side,"at":iso(),"reason":flip_reason or "confirmed reversal","confirmed":"fresh multi-source reversal"})
            flips+=1
            current=side
            note=f"CONFIRMED FAST REVERSAL {history[-1]['side']} · {flip_reason}"
        else:
            if pending==side:
                pending_count+=1
            else:
                pending=side
                pending_count=1
            if pending_count>=2:
                history.append({"side":side,"at":iso(),"reason":flip_reason or "persistent opposing evidence","confirmed":"same opposite side persisted across two scans"})
                flips+=1
                current=side
                pending=""; pending_count=0
                note=f"REVERSAL CONFIRMED AFTER 2 SCANS · {current}"
            else:
                note=f"HOLDING {current} · opposite {side} appeared once; waiting for confirmation"
    else:
        pending=""; pending_count=0
        if flip_reason and "holding prior" in flip_reason:
            note="HOLDING CURRENT SIDE · "+flip_reason
    history=history[-30:]
    c.execute("UPDATE forecast_journal SET current_side=?,flip_count=?,side_history=?,features=?,last_seen=?,pending_side=?,pending_count=? WHERE market_id=? AND timeframe=?",
              (current,flips,json.dumps(history),json.dumps(features),stamp,pending,pending_count,market_id,tf))
    c.commit()
    return current,note

def resolve_forecasts(c):
    """Resolve expired forecasts with concurrent market lookups."""
    rows=c.execute("SELECT * FROM forecast_journal WHERE status='OPEN' ORDER BY last_seen DESC LIMIT 120").fetchall()
    stamp=time.time()
    due_rows=[]
    for row in rows:
        try:
            try: market_start=int(row["slug"].rsplit("-",1)[1])
            except Exception: continue
            if stamp < market_start+int(row["timeframe"])*60+15: continue
            if stamp-float(row["last_check"] or 0)<180: continue
            c.execute("UPDATE forecast_journal SET last_check=? WHERE market_id=? AND timeframe=?",
                      (stamp,row["market_id"],row["timeframe"]))
            due_rows.append(row)
        except Exception:
            continue
    if not due_rows:return
    c.commit()
    fetch_started=time.monotonic()
    market_data=fetch_gamma_markets([row["market_id"] for row in due_rows],max_workers=20)
    fetch_elapsed=time.monotonic()-fetch_started
    if fetch_elapsed>3:
        print(f"FORECAST RESOLUTION · {len(due_rows)} markets fetched in {fetch_elapsed:.2f}s",flush=True)
    for row in due_rows:
        try:
            data=market_data.get(str(row["market_id"])) or {}
            if data.get("_fetch_error") or not data.get("closed"): continue
            outcomes=jlist(data.get("outcomes")); prices=jlist(data.get("outcomePrices"))
            mapping={str(o).lower():float(p) for o,p in zip(outcomes,prices)}
            winning="UP" if mapping.get("up",mapping.get("yes",0))>=0.99 else "DOWN" if mapping.get("down",mapping.get("no",0))>=0.99 else None
            if not winning: continue
            correct=row["current_side"]==winning
            outcome="FLIP" if correct and int(row["flip_count"])>0 else "WIN" if correct else "LOSS"
            c.execute("UPDATE forecast_journal SET status='RESOLVED',outcome=?,winning_side=?,resolved_at=? WHERE market_id=? AND timeframe=?",
                      (outcome,winning,iso(),row["market_id"],row["timeframe"]))
            c.commit()
            print(f"Forecast resolved: {row['asset']} {row['timeframe']}m {outcome} · flips={row['flip_count']}",flush=True)
        except Exception as e:
            print(f"Forecast resolve {row['market_id']}: {type(e).__name__}: {e}",flush=True)


def save_observation(c, asset, tf, m, tech):
    c.execute("INSERT INTO observations(asset,timeframe,market_id,side,score,features,created_at) VALUES(?,?,?,?,?,?,?)",
              (asset,tf,str(m.get("id")),tech["side"],tech["score"],json.dumps(tech),iso())); c.commit()


def snipe_learning_adjustment(c, asset, tf):
    """Learn from settled snipes and identify recurring features in losing setups."""
    if c is None:
        return {"sample":0,"wins":0,"losses":0,"win_rate":None,"loss_streak":0,
                "caution":False,"pause":False,"patterns":{}}
    rows=c.execute(
        "SELECT result,side,features FROM snipe_journal WHERE asset=? AND timeframe=? "
        "AND status='RESOLVED' AND result IN ('WIN','LOSS') "
        "ORDER BY resolved_at DESC,id DESC LIMIT 20",(asset,tf)
    ).fetchall()
    n=len(rows); wins=sum(r["result"]=="WIN" for r in rows); losses=n-wins
    win_rate=100*wins/n if n else None
    loss_streak=0
    for row in rows:
        if row["result"]=="LOSS": loss_streak+=1
        else: break
    loss_rows=[r for r in rows if r["result"]=="LOSS"]
    patterns={"momentum_conflict_rate":0.0,"low_score_rate":0.0,
              "range_exhaustion_rate":0.0,"rsi_extreme_rate":0.0}
    if loss_rows:
        counts={key:0 for key in patterns}
        for row in loss_rows:
            try:
                feat=json.loads(row["features"] or "{}")
                sign=1 if row["side"]=="UP" else -1
                m1=float(feat.get("move1",0)); m3=float(feat.get("move3",0))
                score=abs(float(feat.get("score",0)))
                rsi=float(feat.get("rsi",50)); pos=float(feat.get("range_position",50))
                if m1*sign<=0 or m3*sign<=0: counts["momentum_conflict_rate"]+=1
                if score<4: counts["low_score_rate"]+=1
                if (row["side"]=="UP" and pos>=85) or (row["side"]=="DOWN" and pos<=15):
                    counts["range_exhaustion_rate"]+=1
                if (row["side"]=="UP" and rsi>=72) or (row["side"]=="DOWN" and rsi<=28):
                    counts["rsi_extreme_rate"]+=1
            except Exception:
                continue
        patterns={key:count/max(1,len(loss_rows)) for key,count in counts.items()}
    sessions={}
    for row in rows:
        try:
            feat=json.loads(row["features"] or "{}")
            bucket=str((feat.get("exchange_flow") or {}).get("session_bucket","UNKNOWN")).upper()
            if bucket=="UNKNOWN": continue
            item=sessions.setdefault(bucket,{"wins":0,"losses":0})
            item["wins" if row["result"]=="WIN" else "losses"]+=1
        except Exception:
            continue
    for bucket,item in sessions.items():
        sample=item["wins"]+item["losses"]
        item["sample"]=sample
        item["win_rate"]=100.0*item["wins"]/sample if sample else None
    caution=(n>=8 and win_rate is not None and win_rate<55) or loss_streak>=3
    pause=(n>=12 and win_rate is not None and win_rate<45) or loss_streak>=4
    return {"sample":n,"wins":wins,"losses":losses,"win_rate":win_rate,
            "loss_streak":loss_streak,"caution":caution,"pause":pause,
            "patterns":patterns,"sessions":sessions}


def second_brain(tech, stats, side, c=None, asset="BTC", tf=5, market_id=None, flow=None, exchange=None, coinbase=None, peer_context=None):
    """Challenge a directional call with current evidence and resolved flip memory."""
    if side not in ("UP","DOWN"):
        return {"agrees":False,"label":"NO VERDICT · WAIT","score":0,
                "flip_risk":95,"memory":None,"debate":"No directional case; WAIT."}
    sign=1 if side=="UP" else -1
    m1=float(tech.get("move1",0)); m3=float(tech.get("mid_move_pct",tech.get("move3",0))); m10=float(tech.get("horizon_move_pct",tech.get("move10",0)))
    rsi=float(tech.get("rsi",50)); vr=float(tech.get("volume_ratio",0))
    # Book stats belong to the selected outcome token; do not invert DOWN.
    imbalance=float(stats.get("top3_imbalance",stats.get("imbalance",0)))
    pos=tech.get("range_position"); support=[]; objections=[]
    if peer_context is None: peer_context=jarvis_peer_context(asset,tf)
    peer_side=str(peer_context.get("side","WAIT")).upper()
    peer_sources=list(peer_context.get("sources",[]))
    if peer_side in ("UP","DOWN"):
        if peer_side==side:support.append("peer Jarvis brain confirms "+peer_side+" from "+", ".join(peer_sources))
        else:objections.append("peer Jarvis brain disagrees: "+peer_side+" from "+", ".join(peer_sources))
    historical=(peer_context.get("history") or {}).get("multi_initial_majority") or {}
    if int(historical.get("sample",0) or 0)<30:
        historical=(peer_context.get("history") or {}).get("multi_archive") or historical
    historical_sample=int(historical.get("sample",0) or 0)
    historical_rate=historical.get("win_rate")
    if historical_sample>=30 and historical_rate is not None:
        if float(historical_rate)>=65:
            support.append(f"archived {tf}m majority history {float(historical_rate):.1f}% from {historical_sample} resolved calls")
        elif float(historical_rate)<50:
            objections.append(f"archived {tf}m majority history weak at {float(historical_rate):.1f}% from {historical_sample} calls")
    brain_records=[row for row in peer_context.get("brain_history",[]) if row.get("brain")!="INITIAL_MAJORITY" and int(row.get("sample",0) or 0)>=50 and row.get("win_rate") is not None]
    if brain_records:
        strongest=max(brain_records,key=lambda row:float(row.get("win_rate",0) or 0))
        weakest=min(brain_records,key=lambda row:float(row.get("win_rate",0) or 0))
        if float(strongest.get("win_rate",0) or 0)>=65:
            support.append(f"best archived sub-brain {strongest.get('brain')} {float(strongest['win_rate']):.1f}% ({int(strongest['sample'])} calls)")
        if float(weakest.get("win_rate",0) or 0)<45:
            objections.append(f"weak archived sub-brain {weakest.get('brain')} {float(weakest['win_rate']):.1f}% ({int(weakest['sample'])} calls)")
    if m1*sign>0 and m3*sign>0: support.append("1m/3m momentum aligned")
    else: objections.append("short momentum conflicts")
    if m10*sign>0: support.append("10m trend supports")
    else: objections.append("10m trend unconfirmed")
    if (38<=rsi<=68 if side=="UP" else 32<=rsi<=62): support.append("RSI in workable zone")
    elif (side=="UP" and rsi>=72) or (side=="DOWN" and rsi<=28): objections.append("RSI stretched")
    else: objections.append("RSI outside confirmation zone")
    if vr>=1.10 and m3*sign>0: support.append("volume confirms momentum")
    else: objections.append("volume confirmation missing")
    if imbalance>=0.05: support.append("order-book pressure supports")
    elif imbalance<=-0.10: objections.append("order-book pressure opposes")
    else: objections.append("book pressure weak/neutral")
    flow=flow or {}
    flow_n=int(flow.get("trade_count",0) or 0)
    flow_net=float(flow.get("net_flow_pct",0) or 0)
    flow_move=flow.get("trade_move_pct")
    if flow_n>=3 and flow_net>=15:
        support.append(f"live trade tape buy pressure +{flow_net:.0f}%")
    elif flow_n>=3 and flow_net<=-15:
        objections.append(f"live trade tape sell pressure {flow_net:.0f}%")
    if flow_n>=3 and flow_move is not None and float(flow_move)<=-0.50:        objections.append("recent selected-token trades are falling")
    # Independent Coinbase public order-flow evidence (Brain 1). Missing/stale feeds abstain.
    coinbase=coinbase or {}
    cb_fresh=bool(coinbase.get("available")) and bool(coinbase.get("fresh"))
    cb_n=int(coinbase.get("trade_count",0) or 0)
    cb_net=coinbase.get("net_flow_pct")
    cb_imb=coinbase.get("imbalance")
    cb_depth=coinbase.get("depth_usd")
    if cb_fresh and cb_n>=3 and cb_net is not None:
        cb_directional=float(cb_net)*sign
        if cb_directional>=15 and cb_imb is not None and float(cb_imb)*sign>=0.03:
            support.append(f"Coinbase independent order flow/book supports ({float(cb_net):+.0f}% net)")
        elif cb_directional<=-15:
            objections.append(f"Coinbase independent order flow opposes ({float(cb_net):+.0f}% net)")
        elif cb_imb is not None and float(cb_imb)*sign<=-0.08:
            objections.append("Coinbase independent order book is stacked against direction")
    # Independent Binance spot evidence: aggressor trades, top-of-book depth and completed candles.
    exchange=exchange or {}
    ex_n=int(exchange.get("trade_count",0) or 0)
    ex_net=float(exchange.get("net_flow_pct",0) or 0)
    ex_move=exchange.get("trade_move_pct")
    ex_imb=float(exchange.get("validated_imbalance",exchange.get("imbalance",0)) or 0)
    ex_age=exchange.get("trade_age"); ex_book_age=exchange.get("book_age"); ex_quote_age=exchange.get("quote_age")
    ex_fresh=bool(exchange.get("stream_connected")) and ex_age is not None and float(ex_age)<=3 and ex_book_age is not None and float(ex_book_age)<=3 and ex_quote_age is not None and float(ex_quote_age)<=3
    ex_directional_net=ex_net*sign
    ex_directional_book=ex_imb*sign
    if ex_fresh and ex_n>=4 and ex_directional_net>=12:
        support.append(f"Binance spot aggressor flow supports ({ex_net:+.0f}% net)")
    elif ex_fresh and ex_n>=4 and ex_directional_net<=-15:
        objections.append(f"Binance spot sellers oppose ({ex_net:+.0f}% net)")
    if ex_fresh and ex_directional_book>=0.04:
        support.append(f"Binance spot order book favors {side} ({ex_imb:+.2f} imbalance)")
    elif ex_fresh and ex_directional_book<=-0.10:
        objections.append("Binance spot order book is stacked against direction")
    if ex_fresh and ex_move is not None and float(ex_move)*sign<=-0.04:
        objections.append("Binance spot trades are moving against direction")
    ex_c1=exchange.get("candle_1m_pct"); ex_c5=exchange.get("candle_5m_pct")
    if ex_c1 is not None and float(ex_c1)*sign>0 and ex_c5 is not None and float(ex_c5)*sign>0:
        support.append("Binance 1m/5m candle structure aligned")
    elif ex_c1 is not None and ex_c5 is not None and float(ex_c1)*sign<0 and float(ex_c5)*sign<0:
        objections.append("Binance 1m/5m candles oppose direction")
    if pos is not None:
        p=float(pos)
        if (side=="UP" and p>=90) or (side=="DOWN" and p<=10): objections.append("price near range exhaustion")
        elif (side=="UP" and p<=25) or (side=="DOWN" and p>=75): support.append("price location leaves room")
    memory=learning_adjustment(c,asset,tf) if c is not None else {
        "sample":0,"flip_rate":0.0,"caution":False,"pause":False,"win_rate":None}
    snipe_memory=snipe_learning_adjustment(c,asset,tf) if c is not None else {
        "sample":0,"wins":0,"losses":0,"win_rate":None,"loss_streak":0,
        "caution":False,"pause":False,"patterns":{}}
    current_flips=0
    if c is not None and market_id:
        row=c.execute("SELECT flip_count FROM forecast_journal WHERE market_id=? AND timeframe=?",
                      (str(market_id),tf)).fetchone()
        current_flips=int(row["flip_count"] or 0) if row else 0
    if current_flips>=2: objections.append(f"this market has flipped {current_flips} times · choppy")
    if memory["sample"]>=8 and memory["flip_rate"]>=0.35:
        objections.append(f"resolved {tf}m windows flip often ({memory['flip_rate']*100:.0f}%)")
    if memory["caution"]: objections.append("recent resolved memory asks for stronger confirmation")
    if memory["pause"]: objections.append("resolved-paper safety pause is active")
    if snipe_memory["sample"]>=8 and snipe_memory["caution"]:
        objections.append(f"snipe memory weak ({snipe_memory['win_rate']:.0f}% from {snipe_memory['sample']})")
    if snipe_memory["pause"]:
        objections.append(f"snipe loss guard active ({snipe_memory['loss_streak']} losses in a row)")
    patterns=snipe_memory.get("patterns",{})
    if snipe_memory["losses"]>=4:
        current_conflict=(m1*sign<=0 or m3*sign<=0)
        current_low_score=abs(float(tech.get("score",0)))<4
        current_exhaustion=(side=="UP" and pos is not None and float(pos)>=85) or (side=="DOWN" and pos is not None and float(pos)<=15)
        current_rsi_extreme=(side=="UP" and rsi>=72) or (side=="DOWN" and rsi<=28)
        if current_conflict and patterns.get("momentum_conflict_rate",0)>=0.50:
            objections.append("past snipe losses often had conflicting momentum")
        if current_low_score and patterns.get("low_score_rate",0)>=0.50:
            objections.append("past snipe losses often had weak votes")
        if current_exhaustion and patterns.get("range_exhaustion_rate",0)>=0.50:
            objections.append("past snipe losses often entered near range exhaustion")
        if current_rsi_extreme and patterns.get("rsi_extreme_rate",0)>=0.50:
            objections.append("past snipe losses often had stretched RSI")
    score=len(support)-len(objections)
    required_score=3 if current_flips>=2 or memory["caution"] or snipe_memory["caution"] else 2
    agrees=(score>=required_score and len(support)>=3 and not memory["pause"] and
            not snipe_memory["pause"] and current_flips<3)
    risk=flip_risk(tech,side,float(stats.get("imbalance",0)))
    risk=min(95,risk+min(24,current_flips*8)+int(memory["flip_rate"]*20)+
             min(20,snipe_memory["loss_streak"]*5)+(8 if snipe_memory["caution"] else 0))
    verdict="DEFENSE WINS · CONFIRMED" if agrees else "PROSECUTION WINS · WAIT"
    snipe_wr=f"{snipe_memory['win_rate']:.0f}%" if snipe_memory["win_rate"] is not None else "—"
    cb_summary=(f"COINBASE: fresh · {cb_n} prints · net {float(cb_net):+.0f}%"
                if cb_fresh and cb_net is not None else
                f"COINBASE: {'stale' if not cb_fresh else 'fresh'} · abstain")
    debate=(f"FOR: {', '.join(support[:3]) or 'no strong evidence'} | "
            f"AGAINST: {', '.join(objections[:3]) or 'no strong objection'} | "
            f"FORECAST MEMORY: {memory['sample']} resolved, {memory['flip_rate']*100:.0f}% flip rate | "
            f"SNIPE MEMORY: {snipe_memory['sample']} settled, {snipe_wr}, loss streak {snipe_memory['loss_streak']} | "
            f"POLYMARKET TAPE: {flow_n} prints/10s, net {flow_net:+.0f}% | "
            f"{cb_summary} | "
            f"BINANCE SPOT: {ex_n} prints/10s, net {ex_net:+.0f}%, book {ex_imb:+.2f} | "
            f"CURRENT WINDOW: {current_flips} flips | VERDICT: {verdict}")
    return {"agrees":agrees,"label":"CONFIRMS" if agrees else "DISAGREES · SIT OUT",
            "score":score,"flip_risk":risk,"market_flips":current_flips,
            "memory":memory,"snipe_memory":snipe_memory,"exchange":exchange,"coinbase":coinbase,"debate":debate}

def _scalp_call_uncached(c, asset, tf, market, tech, peer_context=None):
    """Independent contract-ROI scalp. Evidence tiers are not win probabilities."""
    if tf not in (5, 15):
        return "SCALP: unsupported timeframe"
    side = str(tech.get("side", "WAIT")).upper()
    if side not in ("UP", "DOWN") or abs(int(tech.get("score", 0) or 0)) < 3:
        return "SCALP: WATCH · no clean initial direction yet"
    sign = 1 if side == "UP" else -1
    mapping = tokens(market)
    tid = mapping.get(side)
    if not tid:
        return "SCALP: WATCH · outcome token not verified"
    register_live_tokens(list(mapping.values()))
    stats = book_stats(tid)
    if not stats or not book_stats_fresh(stats):
        return "SCALP: WATCH · waiting for a fresh contract order book"
    ask = float(stats.get("ask", 0) or 0)
    if not (0.20 <= ask <= 0.85 and float(stats.get("spread", 1) or 1) <= 0.025
            and float(stats.get("depth", 0) or 0) >= 1000):
        return "SCALP: WATCH · contract price, spread, or liquidity is not suitable"

    flow = live_flow_snapshot(tid, seconds=5)
    exchange = exchange_snapshot(asset, seconds=5)
    coinbase = coinbase_snapshot(asset, seconds=10)
    brain = second_brain(tech, stats, side, c=c, asset=asset, tf=tf,
                         market_id=market.get("id"), flow=flow,
                         exchange=exchange, coinbase=coinbase,
                         peer_context=peer_context)

    flow_age, quote_age = flow.get("trade_age"), flow.get("quote_age")
    flow_n = int(flow.get("trade_count", 0) or 0)
    flow_net = float(flow.get("net_flow_pct", 0) or 0) * sign
    tape_move = flow.get("trade_move_pct")
    flow_fresh = (bool(flow.get("stream_connected")) and flow_age is not None
                  and float(flow_age) <= 3 and quote_age is not None
                  and float(quote_age) <= 5 and flow_n >= 2)
    if not flow_fresh:
        return "SCALP: WATCH · live contract trades/quotes are stale or too quiet"

    ex_age, book_age, ex_quote_age = (exchange.get("trade_age"),
                                      exchange.get("book_age"),
                                      exchange.get("quote_age"))
    ex_fresh = (bool(exchange.get("stream_connected"))
                and all(x is not None and float(x) <= 3
                        for x in (ex_age, book_age, ex_quote_age)))
    ex_n = int(exchange.get("trade_count", 0) or 0)
    ex_net = float(exchange.get("net_flow_pct", 0) or 0) * sign
    ex_imb = float(exchange.get("validated_imbalance",
                               exchange.get("imbalance", 0)) or 0) * sign
    ex_depth = float(exchange.get("depth_usd", 0) or 0)
    if not ex_fresh or ex_n < 3 or ex_depth < 5000:
        return "SCALP: WATCH · waiting for fresh exchange trades and usable depth"

    contract_move = None
    try:
        prior = c.execute(
            "SELECT ask,ts FROM snipe_ticks WHERE market_id=? AND side=?",
            (str(market.get("id")), side)
        ).fetchone()
        if prior and 1 <= time.time() - float(prior["ts"]) <= 90 and float(prior["ask"]) > 0:
            contract_move = (ask / float(prior["ask"]) - 1) * 100
    except Exception:
        contract_move = None
    move_candidates = [float(x) * sign for x in (tape_move, contract_move)
                       if x is not None]
    aligned_contract_move = max(move_candidates or [0.0])
    if flow_net < 10 or aligned_contract_move < 0.05 or ex_net < 8 or ex_imb < 0.02:
        return "SCALP: WATCH · early momentum is not aligned across contract tape and exchange book"

    spoof_side = str(exchange.get("spoof_side", "NONE")).upper()
    spoof_risk = float(exchange.get("spoof_risk", 0) or 0)
    if spoof_side == side and spoof_risk >= 60:
        return "SCALP: BLOCKED · possible spoof wall against the entry"
    if flow_net <= 0 or ex_net <= 0 or ex_imb <= 0:
        return "SCALP: BLOCKED · opposing live order flow"

    flip_risk_value = float(brain.get("flip_risk", 75) or 75)
    large_n = int(exchange.get("large_buy_count", 0) or 0) if side == "UP" else int(exchange.get("large_sell_count", 0) or 0)
    large_net = float(exchange.get("large_net_flow_pct", 0) or 0) * sign
    large_value = float(exchange.get("large_buy_notional", 0) or 0) if side == "UP" else float(exchange.get("large_sell_notional", 0) or 0)
    stack_ok = (exchange.get("stack_side") == side
                and float(exchange.get("stack_persistence_pct", 0) or 0) >= 60
                and int(exchange.get("stack_observations", 0) or 0) >= 3)
    ex_move = exchange.get("trade_move_pct")
    c1, c5 = exchange.get("candle_1m_pct"), exchange.get("candle_5m_pct")
    chart_ok = (c1 is not None and c5 is not None
                and float(c1) * sign > 0 and float(c5) * sign > 0)
    strong_flow = (flow_net >= 20 and tape_move is not None
                   and float(tape_move) * sign >= 0.20 and ex_net >= 15
                   and ex_imb >= 0.04 and large_n >= 1 and large_net >= 20
                   and large_value >= float(exchange.get("large_trade_threshold", 5000) or 5000)
                   and stack_ok and ex_move is not None
                   and float(ex_move) * sign >= 0.02 and chart_ok)
    good_setup = (bool(brain.get("agrees")) and flip_risk_value < 60
                  and strong_flow)
    risky_setup = (flip_risk_value < 75 and flow_net >= 10
                   and ex_net >= 8 and ex_imb >= 0.02
                   and aligned_contract_move >= 1.0)

    if good_setup:
        target_roi = 30 if (abs(int(tech.get("score", 0) or 0)) >= 4
                            and flip_risk_value < 40 and large_value >= 10000) else 20
        tier = "HIGH-CONVICTION GOOD SCALP" if target_roi >= 30 else "GOOD SCALP"
        stop_roi = 8
    elif risky_setup:
        target_roi = 10
        tier = "RISKY SCALP"
        stop_roi = 8
    else:
        return "SCALP: WATCH · confirmation is not strong enough for a classified scalp"

    target = min(0.99, ask * (1 + target_roi / 100))
    actual_target_roi = (target / ask - 1) * 100
    if actual_target_roi < 10:
        return "SCALP: WATCH · contract price leaves less than 10% upside before the payout ceiling"
    if actual_target_roi < 20 and tier != "RISKY SCALP":
        tier, target_roi, stop_roi = "RISKY SCALP", actual_target_roi, 5
    elif actual_target_roi < 30 and tier == "HIGH-CONVICTION GOOD SCALP":
        tier, target_roi = "GOOD SCALP", actual_target_roi
    stop = max(0.01, ask * (1 - stop_roi / 100))
    memory = entry_confidence(c, asset, tf, "SCALP")
    memory_note = (f" · learned sample {memory.get('rate', 0):.1f}%/{memory.get('sample', 0)}"
                   if memory.get("ready") else " · learning sample building")
    move_note = f" · contract momentum {aligned_contract_move:+.2f}%"
    extension = " · extension zone +20–50%" if tier == "RISKY SCALP" else " · extension zone +30–50%"
    return (f"SCALP CALL {side} · {tier} · entry {ask:.3f} · "
            f"target {target:.3f} (+{actual_target_roi:.1f}% position ROI) · "
            f"stop {stop:.3f} (-{stop_roi:.0f}% position ROI){extension} · "
            f"flip risk {flip_risk_value:.0f}/100 · evidence-gated{move_note}{memory_note}")


_SCALP_CALL_CACHE = {}

def scalp_call(c, asset, tf, market, tech, peer_context=None):
    """Cache expensive scalp validation briefly; the live directional scan remains independent."""
    key=(str(asset).upper(),int(tf),str(market.get("id") or market.get("slug") or ""),str(tech.get("side","WAIT")),str((peer_context or {}).get("side","WAIT")))
    cached=_SCALP_CALL_CACHE.get(key)
    now_ts=time.time()
    if cached and now_ts-cached[0]<15:
        return cached[1]
    result=_scalp_call_uncached(c,asset,tf,market,tech,peer_context=peer_context)
    _SCALP_CALL_CACHE[key]=(now_ts,result)
    return result


def snipe_update(c, market_id, side, stats, tech, brain, token=None, exchange=None, asset="BTC", tf=5):
    """Confirm a snipe only when fresh selected-token buying, movement and liquidity align."""
    ask=float(stats["ask"]); stamp=time.time()
    row=c.execute("SELECT ask,ts FROM snipe_ticks WHERE market_id=? AND side=?",
                  (str(market_id),side)).fetchone()
    ask_move=None
    if row and 1<=stamp-float(row["ts"])<=90 and float(row["ask"])>0:
        ask_move=(ask/float(row["ask"])-1)*100
    c.execute("INSERT INTO snipe_ticks(market_id,side,ask,ts) VALUES(?,?,?,?) "
              "ON CONFLICT(market_id,side) DO UPDATE SET ask=excluded.ask,ts=excluded.ts",
              (str(market_id),side,ask,stamp)); c.commit()
    # Short-window detection; multi-source persistence remains the anti-fake filter.
    flow=live_flow_snapshot(token,seconds=5)
    exchange=exchange_snapshot(asset,seconds=5)
    tape_move=flow.get("trade_move_pct" )
    flow_n=int(flow.get("trade_count",0) or 0)
    net=float(flow.get("net_flow_pct",0) or 0)
    trade_age=flow.get("trade_age")
    quote_age=flow.get("quote_age")
    tape_live=bool(flow.get("stream_connected")) and flow_n>=3 and trade_age is not None and float(trade_age)<=3
    quote_fresh=quote_age is not None and float(quote_age)<=5
    # Only favorable movement counts as snipe strength; a fast drop is sell pressure, not a strong snipe.
    favorable_moves=[float(x) for x in (ask_move,tape_move) if x is not None and float(x)>0]
    move_size=max(favorable_moves or [0.0])
    move_support=(ask_move is not None and ask_move>=0.75) or (
        tape_move is not None and float(tape_move)>=0.35 and flow_n>=3)
    book_ok=(float(stats.get("imbalance",0))>=0.05 and
             float(stats.get("spread",1))<=MAX_SPREAD and
             float(stats.get("depth",0))>=MIN_DEPTH)
    # No confirmation from stale/no-print data: the tape must show active net buying.
    flow_confirm=tape_live and quote_fresh and net>=20 and tape_move is not None and float(tape_move)>=0.20
    flow_conflict=flow_n>=2 and trade_age is not None and float(trade_age)<=5 and net<=-20
    ex_n=int(exchange.get("trade_count",0) or 0)
    ex_net=float(exchange.get("net_flow_pct",0) or 0)
    ex_move=exchange.get("trade_move_pct")
    ex_imb=float(exchange.get("validated_imbalance",exchange.get("imbalance",0)) or 0)
    ex_trade_age=exchange.get("trade_age"); ex_book_age=exchange.get("book_age"); ex_quote_age=exchange.get("quote_age")
    ex_fresh=bool(exchange.get("stream_connected")) and ex_trade_age is not None and float(ex_trade_age)<=2.5 and ex_book_age is not None and float(ex_book_age)<=2.5 and ex_quote_age is not None and float(ex_quote_age)<=2.5
    sign=1 if side=="UP" else -1
    large_buy_n=int(exchange.get("large_buy_count",0) or 0)
    large_sell_n=int(exchange.get("large_sell_count",0) or 0)
    large_net=float(exchange.get("large_net_flow_pct",0) or 0)*sign
    large_buy_value=float(exchange.get("large_buy_notional",0) or 0)
    large_sell_value=float(exchange.get("large_sell_notional",0) or 0)
    large_direction_value=large_buy_value if side=="UP" else large_sell_value
    stack_side=str(exchange.get("stack_side","NEUTRAL"))
    stack_persistence=float(exchange.get("stack_persistence_pct",0) or 0)
    stack_observations=int(exchange.get("stack_observations",0) or 0)
    ex_net_aligned=ex_net*sign
    ex_book_aligned=ex_imb*sign
    whale_book_side=str(exchange.get("whale_book_side","NONE")).upper()
    whale_wall_value=float(exchange.get("whale_bid_wall_usd",0) or 0) if side=="UP" else float(exchange.get("whale_ask_wall_usd",0) or 0)
    wall_persistence=float(exchange.get("bid_wall_persistence_pct" if side=="UP" else "ask_wall_persistence_pct",0) or 0)
    wall_confirmed=bool(exchange.get("bid_wall_confirmed" if side=="UP" else "ask_wall_confirmed",False))
    spoof_side=str(exchange.get("spoof_side","NONE")).upper()
    whale_book_confirm=(ex_fresh and whale_book_side==side and whale_wall_value>=25000
                        and wall_persistence>=60 and wall_confirmed and spoof_side!=side)
    top5_book_aligned=float(exchange.get("validated_top3_imbalance",exchange.get("top5_imbalance",ex_imb)) or 0)*sign
    volatility_regime=str(exchange.get("volatility_regime","NORMAL")).upper()
    volatility_ratio=max(0.5,min(2.5,float(exchange.get("volatility_ratio",1.0) or 1.0)))
    ex_flow_floor=18 if volatility_regime=="FAST" else 12 if volatility_regime=="QUIET" else 15
    ex_move_floor=max(0.015,min(0.05,0.02*volatility_ratio))
    ex_flow_confirm=ex_fresh and ex_n>=4 and ex_net_aligned>=ex_flow_floor
    ex_book_confirm=(ex_fresh and spoof_side!=side
                     and (ex_book_aligned>=0.04 or top5_book_aligned>=0.08)
                     and float(exchange.get("depth_usd",0) or 0)>=10000)
    # A large resting wall is not a whale confirmation until its price level persists
    # and direction-aligned aggressive trades actually print.
    large_buyer_confirm=(ex_fresh and (large_buy_n if side=="UP" else large_sell_n)>=1
                         and large_net>=20
                         and large_direction_value>=float(exchange.get("large_trade_threshold",5000) or 5000)
                         and ex_net_aligned>=15)
    stack_confirm=(ex_fresh and stack_side==side and stack_persistence>=60
                   and stack_observations>=3 and ex_book_aligned>=0.04 and spoof_side!=side)
    raw_book_aligned=float(exchange.get("imbalance",0) or 0)*sign
    possible_spoof=(spoof_side==side or
                    (ex_fresh and raw_book_aligned>=0.08 and stack_persistence<45 and not large_buyer_confirm))
    ex_move_confirm=ex_move is not None and float(ex_move)*sign>=ex_move_floor
    ex_c1=exchange.get("candle_1m_pct"); ex_c5=exchange.get("candle_5m_pct")
    chart_confirm=ex_c1 is not None and ex_c5 is not None and float(ex_c1)*sign>0 and float(ex_c5)*sign>0
    ex_flow_conflict=ex_fresh and ex_n>=4 and ex_net_aligned<=-15
    ex_book_conflict=ex_fresh and ex_book_aligned<=-0.10
    ex_chart_conflict=ex_c1 is not None and ex_c5 is not None and float(ex_c1)*sign<0 and float(ex_c5)*sign<0
    brain_ok=bool(brain.get("agrees")) and int(brain.get("flip_risk",95))<60
    # A confirmed snipe requires several independent, fresh sources and a minimum evidence score.
    evidence_count=sum((move_support,book_ok,brain_ok,flow_confirm,ex_flow_confirm,ex_book_confirm,ex_move_confirm,chart_confirm,large_buyer_confirm,stack_confirm))
    external_confirmations=sum((ex_flow_confirm,ex_book_confirm,ex_move_confirm,chart_confirm,large_buyer_confirm,stack_confirm))
    confirmed=(move_support and book_ok and brain_ok and flow_confirm and not flow_conflict
               and ex_flow_confirm and large_buyer_confirm and external_confirmations>=3
               and not ex_flow_conflict and not ex_book_conflict and not ex_chart_conflict and not possible_spoof)
    strength=max(0,min(100,round(move_size*4+(15 if book_ok else 0)+(15 if brain_ok else 0)+
                    min(12,max(0,net*sign)/5)+(8 if tape_live and quote_fresh else 0)+
                    (15 if ex_flow_confirm else 0)+(10 if ex_book_confirm else 0)+(10 if chart_confirm else 0)+
                    (8 if large_buyer_confirm else 0)+(8 if stack_confirm else 0)+(8 if whale_book_confirm else 0))))
    # Strength is an evidence meter, never a calibrated probability of winning.
    flip_risk_value=int(brain.get("flip_risk",95))
    flip_chance=flip_risk_value>=60
    review_level="🔎 REVIEW · 40+ evidence" if strength>=40 else "⚪ LOW EVIDENCE · below review threshold"
    if flip_chance:
        review_level=f"🟠 FLIP CHANCE · risk {flip_risk_value}/100 · possible {('DOWN' if side=='UP' else 'UP')} reversal"
    # Streak protection: never chase a record by taking weaker entries.
    # As the current streak approaches its record, raise the evidence bar and honor learned loss pauses.
    global_streak=all_snipe_stats(c)
    asset_streak=asset_paper_stats(c,asset,True)
    learn=snipe_learning_adjustment(c,asset,tf)
    global_current=int(global_streak.get("current_streak",0))
    global_best=int(global_streak.get("best_streak",0))
    asset_current=int(asset_streak.get("current_streak",0))
    asset_best=int(asset_streak.get("best_streak",0))
    streak_protect=max(global_current,asset_current)>=2
    record_chase=(global_best>0 and global_current>=max(0,global_best-2)) or (
        asset_best>0 and asset_current>=max(0,asset_best-2))
    required_strength=65
    # Aim to beat the live settled snipe baseline (currently 80% in 20
    # resolved samples) with an 85% rolling paper target. This is not a
    # promised win probability; never lower the evidence bar to chase volume.
    target_win_rate=85.0
    target_guard=(learn.get("sample",0)>=20 and learn.get("win_rate") is not None
                  and float(learn.get("win_rate"))<target_win_rate)
    if target_guard: required_strength+=5
    if learn.get("sample",0)>=20 and learn.get("win_rate") is not None and float(learn.get("win_rate"))<65:
        required_strength+=5
    session_bucket=str(exchange.get("session_bucket","UNKNOWN")).upper()
    session_stats=learn.get("sessions",{}).get(session_bucket,{})
    session_guard=(int(session_stats.get("sample",0) or 0)>=6
                   and session_stats.get("win_rate") is not None
                   and float(session_stats.get("win_rate"))<55)
    session_pause=(int(session_stats.get("sample",0) or 0)>=8
                   and session_stats.get("win_rate") is not None
                   and float(session_stats.get("win_rate"))<40)
    if session_guard: required_strength+=8
    if int(learn.get("loss_streak",0) or 0)>=2: required_strength+=5
    if streak_protect: required_strength+=8
    if record_chase: required_strength+=7
    if learn.get("caution"): required_strength+=5
    required_strength=min(85,required_strength)
    learning_pause=bool(learn.get("pause") or session_pause)
    streak_note=(f" · streak {global_current}/{global_best} global, {asset_current}/{asset_best} {asset}"
                 f" · next global record win {global_best+1}" if global_best else
                 " · first global snipe record target: 1 win")
    if target_guard:
        streak_note += f" · {target_win_rate:.0f}% snipe target active; current settled rate {float(learn.get('win_rate')):.0f}%/{learn.get('sample')} · selectivity raised"
    if session_guard or session_pause:
        rate=session_stats.get("win_rate")
        streak_note += f" · {session_bucket} session record {float(rate):.0f}%/{session_stats.get('sample',0)} · session filter active"
    if streak_protect or record_chase:
        review_level=f"🏆 STREAK PROTECTION · evidence threshold {required_strength}/100"
    confirmed=confirmed and strength>=max(65,required_strength) and evidence_count>=7 and flip_risk_value<60 and not learning_pause
    if learning_pause:
        status=f"SNIPE PAUSED · recent snipe learning safety stop (loss streak {learn.get('loss_streak',0)})"
    elif not tape_live or not quote_fresh:
        status="SNIPE WATCH · waiting for fresh Polymarket trades/quote"
    elif not ex_fresh:
        status="SNIPE WATCH · waiting for fresh Binance spot trades/order book"
    elif flow_conflict or ex_flow_conflict:
        status="SNIPE BLOCKED · live selling pressure outweighs buying"
    elif flip_chance:
        status=f"SNIPE FLIP CHANCE · {('DOWN' if side=='UP' else 'UP')} reversal watch · entry blocked"
    elif not flow_confirm:
        status="SNIPE WATCH · Polymarket contract buying not confirmed"
    elif possible_spoof:
        status="SNIPE WATCH · possible spoof/fake stack · no persistent aggressor prints"
    elif not large_buyer_confirm:
        status="SNIPE WATCH · waiting for large direction-aligned aggressor flow"
    elif not stack_confirm:
        status="SNIPE WATCH · buyer stack not persistent yet"
    elif not (ex_flow_confirm and ex_book_confirm and ex_move_confirm and chart_confirm):
        status="SNIPE WATCH · exchange flow, order book or candle chart not aligned"
    elif ex_book_conflict or ex_chart_conflict:
        status="SNIPE BLOCKED · Binance book/candle structure opposes entry"
    elif confirmed and record_chase:
        status="SNIPE CONFIRMED · record-chase setup passed stricter evidence"
    elif confirmed and streak_protect:
        status="SNIPE CONFIRMED · protecting active winning streak"
    elif confirmed:
        status=f"SNIPE CONFIRMED · {evidence_count} evidence checks · {required_strength}+ evidence threshold"
    else:
        status=f"SNIPE WATCH · evidence below {required_strength} streak-aware threshold"
    ask_text="—" if ask_move is None else f"{ask_move:+.2f}%"
    tape_text="—" if tape_move is None else f"{float(tape_move):+.2f}%"
    buy=float(flow.get("buy_notional",0)); sell=float(flow.get("sell_notional",0))
    flow_text=(f"5s BUY {buy:.0f} / SELL {sell:.0f} contract-notional · net {net:+.0f}% · {flow_n} prints"
               if flow_n else "5s tape awaiting trade prints")
    band="NO FAVORABLE MOVE" if move_size==0 else "MICRO <1%" if move_size<1 else "FAST 1–5%" if move_size<5 else "BURST 5%+"
    ex_buy=float(exchange.get("buy_notional",0) or 0); ex_sell=float(exchange.get("sell_notional",0) or 0)
    ex_price=exchange.get("last_price"); ex_spread=exchange.get("spread_pct")
    c1=exchange.get("candle_1m_pct"); c5=exchange.get("candle_5m_pct")
    ex_price_text=f"{float(ex_price):,.2f}" if ex_price is not None else "—"
    ex_spread_text=f"{float(ex_spread):.3f}%" if ex_spread is not None else "—"
    c1_text=f"{float(c1):+.3f}%" if c1 is not None else "—"
    c5_text=f"{float(c5):+.3f}%" if c5 is not None else "—"
    top5_bid=float(exchange.get("top5_bid_depth_usd",0) or 0); top5_ask=float(exchange.get("top5_ask_depth_usd",0) or 0)
    whale_book_text=(f" · WHALE-SIZE {whale_book_side} WALL ${whale_wall_value:,.0f} · price-level persistence {wall_persistence:.0f}% · +8 snipe evidence" if whale_book_confirm else
                     f" · no verified aligned whale wall (book flag {whale_book_side}) · persistence {wall_persistence:.0f}% · spoof guard {spoof_side}/{float(exchange.get('spoof_risk',0) or 0):.0f}")
    ex_summary=(f"EXCHANGE: {exchange.get('symbol',asset)} price {ex_price_text} · 5s buy {ex_buy:,.0f}/sell {ex_sell:,.0f} USD · net {ex_net:+.0f}% · large UP buys {large_buy_n} (${large_buy_value:,.0f}) / DOWN sells {large_sell_n} (${large_sell_value:,.0f}) · large net {large_net:+.0f}% · TOP-5 BID ${top5_bid:,.0f} / ASK ${top5_ask:,.0f} · stack {stack_side} {stack_persistence:.0f}% persistent · book {ex_imb:+.2f} · spread {ex_spread_text} · candles 1m {c1_text} / 5m {c5_text} · depth {float(exchange.get('depth_usd',0) or 0):,.0f} USD{whale_book_text}")
    ex_summary += f" · volatility {volatility_regime} ({volatility_ratio:.2f}x) · {session_bucket} session"
    chart=f"https://www.tradingview.com/chart/?symbol=BINANCE%3A{str(exchange.get('symbol',asset+'USDT')).upper()}"
    reason_bits=[]
    reason_bits.append("contract bid/ask movement supports direction" if ask_move is not None and ask_move>=0.75 else "contract price move not yet confirmed")
    reason_bits.append("fresh Polymarket buy tape supports direction" if flow_confirm else "Polymarket tape lacks fresh aligned buying")
    reason_bits.append("selected contract book supports direction" if book_ok else "contract book/spread/depth not strong enough")
    reason_bits.append(f"whale wall price-level persistence {wall_persistence:.0f}% and executed-flow confirmation" if whale_book_confirm else
                       (f"spoof guard rejected {side} wall · persistence {wall_persistence:.0f}%" if spoof_side==side else
                        "no verified aligned whale wall; resting liquidity alone is not a whale trade"))
    reason_bits.append("Binance flow/book/candles aligned" if ex_flow_confirm and ex_book_confirm and chart_confirm else "Binance flow/book/candle confirmation incomplete")
    reason_bits.append(f"adaptive {volatility_regime} volatility threshold {ex_move_floor:.3f}% · {session_bucket} session")
    reason_bits.append("second brain agrees" if brain_ok else "second brain does not fully agree")
    reason_text=" · REASONS: "+"; ".join(reason_bits)
    snipe_hold=max(0,min(100,round(0.55*strength+0.45*(100-flip_risk_value))))
    return (f"🎯 SNIPE DIRECTION: {side} · {status} · {review_level} · ask {ask_text} · contract trade {tape_text} · {band} · "
            f"{flow_text} · {ex_summary} · CHART {chart} · evidence {strength}/100 (not win probability) · "
            f"SNIPE HOLD METER {snipe_hold}/100 (separate evidence blend, not odds) · flip risk {flip_risk_value}/100{streak_note}{reason_text}")
def evaluate_two_sided_snipes(c, asset, tf, market, tech, exchange=None, coinbase=None):
    """Independently adjudicate UP and DOWN; never let the vote bypass legacy safety."""
    mapping=tokens(market)
    if not mapping.get("UP") or not mapping.get("DOWN"):
        return {"up":{"status":"NONE","label":"NO SNIPE","reasons":["both outcome tokens not verified"]},
                "down":{"status":"NONE","label":"NO SNIPE","reasons":["both outcome tokens not verified"]},
                "overall":"NO SNIPE · outcome tokens not verified"}
    register_live_tokens(list(mapping.values()))
    exchange=exchange or exchange_snapshot(asset,seconds=5)
    coinbase=coinbase or coinbase_snapshot(asset,seconds=10)
    learning=learning_adjustment(c,asset,tf)
    confidence=entry_confidence(c,asset,tf,"SCALP" if tf==5 else "HOLD")
    daily_block=daily_paper_pnl(c)<=-DAILY_LOSS_LIMIT
    open_n=c.execute("SELECT COUNT(*) n FROM calls WHERE status='OPEN'").fetchone()["n"]
    capacity_ok=open_n<MAX_OPEN and not daily_block
    # Brain 1: independent Coinbase spot aggressor flow and book pressure.
    cb_side=None; cb_conf=0.0
    cb_net=coinbase.get("net_flow_pct") if coinbase else None
    cb_imb=coinbase.get("top3_imbalance",coinbase.get("imbalance")) if coinbase else None
    cb_fresh=bool(coinbase and coinbase.get("available") and coinbase.get("fresh")
                  and int(coinbase.get("trade_count",0) or 0)>=3)
    if cb_fresh and cb_net is not None and cb_imb is not None:
        if float(cb_net)>=15 and float(cb_imb)>=0.03: cb_side="UP"
        elif float(cb_net)<=-15 and float(cb_imb)<=-0.03: cb_side="DOWN"
        if cb_side: cb_conf=min(95.0,60.0+min(25.0,abs(float(cb_net))*0.35)+min(10.0,abs(float(cb_imb))*100))
    orderflow={"available":cb_fresh,"fresh":cb_fresh,"side":cb_side,"confidence":cb_conf,
               "reasons":[f"Coinbase net flow {float(cb_net):+.1f}% / book {float(cb_imb):+.2f}"] if cb_fresh and cb_net is not None and cb_imb is not None else ["Coinbase feed unavailable, stale, or too few prints"]}
    # Brain 2: independent Binance candle/indicator vote. No directional majority means abstain.
    up_votes=int(tech.get("up_votes",0) or 0); down_votes=int(tech.get("down_votes",0) or 0)
    chart_side="UP" if up_votes>down_votes and up_votes>=3 else "DOWN" if down_votes>up_votes and down_votes>=3 else None
    chart_votes=max(up_votes,down_votes) if chart_side else 0
    ex_top3=float((exchange or {}).get("validated_top3_imbalance",(exchange or {}).get("top3_imbalance",0)) or 0)
    book_side="UP" if ex_top3>=0.06 else "DOWN" if ex_top3<=-0.06 else None
    chart_reasons=[f"Binance chart votes UP {up_votes}/5 · DOWN {down_votes}/5",
                   f"Binance top-3 book {ex_top3:+.2f} ({book_side or 'balanced'})"]
    if chart_side and book_side and chart_side!=book_side:
        chart_reasons.append("chart and top-3 order book disagree; CHART brain abstains")
        chart_side=None
    elif chart_side and book_side==chart_side:
        chart_reasons.append("top-3 order-book pressure confirms chart direction")
    chart={"available":chart_side is not None,"fresh":chart_side is not None,"side":chart_side,
           "confidence":min(95.0,55.0+chart_votes*8.0+(8.0 if book_side==chart_side and chart_side else 0.0)) if chart_side else 0.0,
           "reasons":chart_reasons}
    contracts={}; token_flows={}; side_stats={}; side_brains={}; side_risks={}
    for side in ("UP","DOWN"):
        token=mapping[side]
        stats=book_stats(token)
        flow=live_flow_snapshot(token,seconds=5)
        side_stats[side]=stats or {}
        token_flows[side]=flow or {}
        imbalance=float((stats or {}).get("top3_imbalance",(stats or {}).get("imbalance",0)) or 0)
        side_risks[side]=flip_risk(tech,side,imbalance)
        quote_age=flow.get("quote_age")
        book_age=float((stats or {}).get("snapshot_age_seconds",0) or 0)
        effective_quote_age=max(float(quote_age) if quote_age is not None else 999999,book_age)
        contracts[side.lower()]={"bid":(stats or {}).get("bid"),"ask":(stats or {}).get("ask"),
            "depth_usd":(stats or {}).get("depth",0),"quote_age_seconds":effective_quote_age,
            "min_depth_usd":MIN_DEPTH,"max_spread_pct":MAX_SPREAD*100,"max_quote_age_seconds":5}
        # Snipe confirmation uses its three independent live evidence sources below.
        # The separate Snipe Second Brain has been removed; the primary trade brain remains.
        side_brains[side]={"label":"three-source snipe evidence"}
        directional_votes=up_votes if side=="UP" else down_votes
        momentum_ok=(float(tech.get("move1",0))* (1 if side=="UP" else -1)>0
                     and float(tech.get("move3",0))* (1 if side=="UP" else -1)>0)
        contract_flow_ok=(bool(flow.get("stream_connected")) and int(flow.get("trade_count",0) or 0)>=3
                          and flow.get("trade_age") is not None and float(flow["trade_age"])<=3
                          and quote_age is not None and float(quote_age)<=5)
        # A rising UP contract and a rising DOWN contract each support their own outcome.
        contract_buying=(float(flow.get("net_flow_pct",0) or 0)>=20
                         and flow.get("trade_move_pct") is not None
                         and float(flow["trade_move_pct"])>=0.20)
        legacy_ok=bool(stats and book_stats_fresh(stats) and directional_votes==5 and momentum_ok
            and confidence.get("ready") and float(confidence.get("rate",0) or 0)>=MIN_ENTRY_CONFIDENCE
            and side_risks[side]<65 and float(stats.get("top3_imbalance",stats.get("imbalance",0)) or 0)>=-0.10
            and float(stats.get("spread",1))<=MAX_SPREAD and float(stats.get("depth",0))>=MIN_DEPTH
            and MIN_ASK<=float(stats.get("ask",0) or 0)<=MAX_ASK and not learning.get("pause")
            and capacity_ok and contract_flow_ok and contract_buying)
        side_brains[side]["legacy_gate_passed"]=legacy_ok
    # Brain 3 independently judges the relative UP/DOWN contract tape. It abstains
    # unless one side has fresh, materially stronger buying than the other.
    upf=token_flows["UP"]; dnf=token_flows["DOWN"]
    def directional_flow(flow, side):
        n=int(flow.get("trade_count",0) or 0)
        age=flow.get("trade_age")
        if not flow.get("stream_connected") or n<3 or age is None or float(age)>3: return None,0.0
        # Buying the DOWN token is bullish evidence for DOWN; do not invert its tape.
        net=float(flow.get("net_flow_pct",0) or 0)
        move=flow.get("trade_move_pct")
        if net<20 or move is None or float(move)<0.20: return None,0.0
        return side,min(95.0,60.0+min(25.0,net*0.35)+min(10.0,abs(float(move))*10))
    up_vote,up_conf=directional_flow(upf,"UP")
    down_vote,down_conf=directional_flow(dnf,"DOWN")
    contract_side=None
    if up_vote and not down_vote: contract_side=up_vote
    elif down_vote and not up_vote: contract_side=down_vote
    elif up_vote and down_vote:
        up_strength=up_conf; down_strength=down_conf
        if abs(up_strength-down_strength)>=8: contract_side="UP" if up_strength>down_strength else "DOWN"
    contract_brain={"available":contract_side is not None,"fresh":contract_side is not None,
        "side":contract_side,"confidence":max(up_conf,down_conf) if contract_side else 0.0,
        "reasons":[f"UP contract flow {float(upf.get('net_flow_pct',0) or 0):+.0f}% · DOWN contract flow {float(dnf.get('net_flow_pct',0) or 0):+.0f}%"]}
    result=adjudicate_snipes(orderflow,chart,contract_brain,up_contract=contracts["up"],
        down_contract=contracts["down"],up_flip_risk=side_risks["UP"],down_flip_risk=side_risks["DOWN"],
        legacy_gate_passed=False)
    # The legacy gate is side-specific; re-adjudicate each side so one side cannot
    # inherit the other's entry permission.
    from three_brain_intelligence import adjudicate_side, contract_quality
    for side,key in (("UP","up"),("DOWN","down")):
        ok,reason=contract_quality(contracts[key])
        result[key]=adjudicate_side(side,result["brains"],flip_risk=side_risks[side],
            contract_ok=ok,contract_reason=reason,legacy_gate_passed=bool(side_brains[side].get("legacy_gate_passed")))
        result[key]["legacy_gate_passed"]=bool(side_brains[side].get("legacy_gate_passed"))
        ask=float(contracts[key].get("ask") or 0)
        result[key]["entry_ask"]=ask if ask>0 else None
        target_roi=(0.10 if result[key]["status"]=="RISKY" else
                    max(0.20,adaptive_scalp_target(
                        {"score":result[key].get("evidence_score",0),
                         "flip_risk":result[key].get("flip_risk",100)},
                        confidence,tech,side)) if result[key]["status"]=="CONFIRMED" else 0.10)
        target_ask=min(0.99,ask*(1+target_roi)) if ask>0 else None
        actual_target_roi=((target_ask/ask)-1)*100 if ask>0 and target_ask is not None else None
        result[key]["target_roi_pct"]=round(actual_target_roi,1) if actual_target_roi is not None else None
        result[key]["target_ask"]=target_ask
        result[key]["stop_ask"]=max(0.01,ask*(1+SCALP_STOP_ROI)) if ask>0 else None
        if result[key]["status"]=="CONFIRMED":
            record_snipe_signal(c,asset,tf,market,side,float(side_stats[side]["ask"]),features={
                **tech,"three_brain":result,"coinbase_orderflow":coinbase,"binance_exchange":exchange,
                "contract_flow":token_flows[side]})
    record_brain_predictions(c,asset,tf,market,result)
    rank={"CONFIRMED":3,"RISKY":2,"NONE":1}
    best=max((result["up"],result["down"]),key=lambda x:(rank[x["status"]],x["votes"],x["confidence"],-x["flip_risk"]))
    selected_side="UP" if best is result["up"] else "DOWN"
    # Anchor snipe direction to the active forecast. Do not bounce between two
    # merely-RISKY sides; switching requires a genuinely confirmed opposing snipe.
    market_key=str(market.get("id",""))
    prior_side=bot_state_value(c,f"active_snipe:{market_key}:{tf}","").upper()
    if prior_side in ("UP","DOWN") and selected_side!=prior_side:
        held=result[prior_side.lower()]
        challenger=result[selected_side.lower()]
        if held["status"] in ("CONFIRMED","RISKY") and not (
            challenger["status"]=="CONFIRMED" and challenger["votes"]>=2 and challenger["flip_risk"]<60
        ):
            selected_side=prior_side
    active_side=selected_side if result[selected_side.lower()]["status"] in ("CONFIRMED","RISKY") else None
    result["selected_side"]=active_side
    if active_side:
        set_bot_state(c,f"active_snipe:{market_key}:{tf}",active_side)
        c.commit()
    result["overall"]=result[active_side.lower()]["label"] if active_side else "NO ACTIVE SNIPE · WAIT"
    result["evidence_is_probability"]=False
    return result


def format_two_sided_snipe(result):
    """Keep an early watch visibly separate from an approved directional snipe call."""
    side=result.get("selected_side")
    if side not in ("UP","DOWN"):
        return "🎯 NO ACTIVE SNIPE · waiting for fresh, independently confirmed evidence"
    item=result.get(side.lower(),{})
    status=str(item.get("status","NONE")).upper()
    source_confidence=max(0,min(100,int(round(float(item.get("confidence",0) or 0)))))
    flip_risk=max(0,min(100,int(round(float(item.get("flip_risk",100) or 0)))))
    direction_fill="🟩" if side=="UP" else "🟥"
    flip_color="🔴" if flip_risk>=60 else "🟡" if flip_risk>=35 else "🟢"
    votes=int(item.get("votes",0) or 0)
    evidence_build=int(item.get("evidence_score") or 0)
    if status=="CONFIRMED":
        headline=f"🎯 **SNIPE CALL: {side}** · CONFIRMED"
    else:
        headline=f"👀 **SNIPE WATCH: {side}** · NOT APPROVED"
    supporters=", ".join(item.get("supporting_brains") or []) or "no independent brain yet"
    reasons="; ".join((item.get("reasons") or [])[:2])
    entry=item.get("entry_ask"); target=item.get("target_ask"); stop=item.get("stop_ask")
    target_roi=item.get("target_roi_pct")
    roi_text=f" (+{float(target_roi):.1f}% position ROI)" if target_roi is not None else ""
    marks=(f" · ENTRY {float(entry):.3f} · SNIPE TILL {float(target):.3f}{roi_text} · INVALIDATE {float(stop):.3f}"
           if entry is not None and target is not None and stop is not None
           else " · target marks warming from fresh contract quote")
    return (f"{direction_fill} {headline} · SNIPE BUILD {evidence_build}/100 · {votes}/3 brains · source confidence {source_confidence}/100 (not win probability) · "
            f"flip-risk score {flip_color} {flip_risk}/100 · support {supporters}{marks}"
            +(f" · {reasons}" if reasons else ""))


def adaptive_scalp_target(brain, confidence, tech, side):
    """Choose a 20–50% contract ROI target from evidence quality, never a win probability."""
    score=float((brain or {}).get("score",0) or 0)
    risk=float((brain or {}).get("flip_risk",100) or 100)
    learned=float((confidence or {}).get("rate",0) or 0) if (confidence or {}).get("ready") else 60.0
    sign=1 if side=="UP" else -1
    momentum=sum((float(tech.get(key,0) or 0)*sign)>0 for key in ("move1","move3","move10"))/3.0
    support=max(0.0,min(1.0,(score-2.0)/4.0))
    history=max(0.0,min(1.0,(learned-60.0)/20.0))
    risk_quality=max(0.0,min(1.0,(65.0-risk)/40.0))
    quality=max(0.0,min(1.0,0.40*support+0.25*history+0.20*momentum+0.15*risk_quality))
    return round(SCALP_MIN_TARGET_ROI+(SCALP_MAX_TARGET_ROI-SCALP_MIN_TARGET_ROI)*quality,3)


def normalize_trade_controls(trade_type, target_roi, stop_roi):
    """Enforce the contract-ROI limits stored on every open paper position."""
    mode = str(trade_type or "HOLD").upper()
    try:
        target = float(target_roi)
    except (TypeError, ValueError):
        target = SCALP_MIN_TARGET_ROI if mode == "SCALP" else TARGET_PROFIT_ROI
    if not math.isfinite(target):
        target = SCALP_MIN_TARGET_ROI if mode == "SCALP" else TARGET_PROFIT_ROI
    if mode == "SCALP":
        target = max(SCALP_MIN_TARGET_ROI, min(SCALP_MAX_TARGET_ROI, target))
    try:
        stop = float(stop_roi)
    except (TypeError, ValueError):
        stop = SCALP_STOP_ROI if mode == "SCALP" else STOP_ROI
    if not math.isfinite(stop):
        stop = SCALP_STOP_ROI if mode == "SCALP" else STOP_ROI
    # Scalp/snipe trades allow a 10%+ profit target while keeping the planned
    # loss bounded; a target is never represented as a win-probability estimate.
    if mode == "SCALP":
        stop = -min(0.14, max(0.08, abs(stop)))
    else:
        stop = min(0.0, max(-0.14, stop))
    return round(target, 6), round(stop, 6)


def scalp_entry_price_supported(ask, target_roi):
    """Evaluate the full 1–99% contract range, but reject entries without 10%+ upside room."""
    try:
        price = float(ask)
        target = float(target_roi)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(price) or not math.isfinite(target):
        return False
    if not 0.01 <= price <= 0.99:
        return False
    # A binary contract must have room for both its target and its protective stop.
    _, stop = normalize_trade_controls("SCALP", target, SCALP_STOP_ROI)
    target_price = price * (1.0 + target)
    stop_price = price * (1.0 + stop)
    return target_price < 0.99 and stop_price >= 0.01


def scalp_profit_action(roi, target_roi, peak_price, bid, partial_taken,
                        giveback=TRAILING_GIVEBACK, recovery_confirmed=False):
    """Take half at the selected 10–50% scalp target; trail a 30–50% runner."""
    try:
        roi = float(roi)
        target = max(SCALP_MIN_TARGET_ROI, min(SCALP_MAX_TARGET_ROI, float(target_roi)))
        peak = float(peak_price or 0)
        current_bid = float(bid or 0)
        giveback = max(0.0, float(giveback))
    except (TypeError, ValueError):
        return "SCALP_HOLD", 0.0
    partial_target = target
    runner_target = min(SCALP_MAX_TARGET_ROI, max(TARGET_PROFIT_ROI, target * 1.5))
    if not partial_taken and roi >= partial_target:
        return "SCALP_TARGET_PARTIAL", 0.5
    if partial_taken and roi >= runner_target:
        return "SCALP_TARGET_EXIT", 1.0
    if partial_taken and recovery_confirmed:
        return "SCALP_RUNNER_HOLD", 0.0
    if partial_taken and peak > 0 and current_bid <= peak * (1.0 - giveback):
        return "SCALP_TRAILING_EXIT", 1.0
    if partial_taken:
        return "SCALP_RUNNER_HOLD", 0.0
    return "SCALP_HOLD", 0.0


def preliminary_candidate(asset, tf, market, tech, two_sided=None):
    """Cheap chart/book prefilter; full entry safeguards remain mandatory."""
    side=str((tech or {}).get("side","WAIT")).upper()
    score=abs(int((tech or {}).get("score",0) or 0))
    if side not in ("UP","DOWN") or score<4:
        return None,"WAIT · preliminary directional evidence below candidate floor"
    token=tokens(market).get(side)
    if not token:
        return None,"WAIT · preliminary outcome token not verified"
    stats=book_stats(token)
    if not stats:
        return None,"WAIT · preliminary order book unavailable"
    if not book_stats_fresh(stats):
        return None,"WAIT · preliminary order-book snapshot stale"
    ask=float(stats.get("ask",0) or 0)
    if not MIN_ASK<=ask<=MAX_ASK:
        return None,"WAIT · preliminary contract price outside safe band"
    if float(stats.get("spread",1) or 1)>MAX_SPREAD or float(stats.get("depth",0) or 0)<MIN_DEPTH:
        return None,"WAIT · preliminary spread/depth gate not met"
    risk=flip_risk(tech,side,float(stats.get("imbalance",0) or 0))
    snipe_item=(two_sided or {}).get(side.lower(),{})
    snipe_bonus=15 if str(snipe_item.get("status","")).upper()=="CONFIRMED" else 0
    rank=round(score*10+(100-int(risk))*0.5+snipe_bonus,1)
    return {"rank":rank,"side":side,"stats":stats},f"CANDIDATE FOR FINAL CHECK · priority {rank:.1f} · full safety review pending"


def maybe_enter(c, asset, tf, m, tech, defer_entry=False, peer_context=None, snipe_verdict=None):
    side=tech["side"]
    if side not in ("UP","DOWN"):return "WAIT · mixed indicators"
    mapping=tokens(m); tid=mapping.get(side)
    if not tid:return "WAIT · outcome tokens not mapped safely"
    register_live_tokens(list(tokens(m).values()))
    stats=book_stats(tid)
    if not stats:return "WAIT · order book unavailable"
    if not book_stats_fresh(stats):return "WAIT · order book snapshot stale; waiting for fresh confirmation"
    learn=learning_adjustment(c,asset,tf)
    required=learn["threshold"]
    signed_imb=float(stats["imbalance"])
    confirm=(tech["move1"]>0 and tech["move3"]>0) if side=="UP" else (tech["move1"]<0 and tech["move3"]<0)
    flow=live_flow_snapshot(tid,seconds=10)
    exchange=exchange_snapshot(asset,seconds=10)
    coinbase=coinbase_snapshot(asset,seconds=10)
    brain=second_brain(tech,stats,side,c=c,asset=asset,tf=tf,market_id=m.get('id'),flow=flow,exchange=exchange,coinbase=coinbase,peer_context=peer_context)
    snipe=snipe_update(c,m.get("id"),side,stats,tech,brain,token=tid,exchange=exchange,asset=asset,tf=tf)
    legacy_snipe_passed="SNIPE CONFIRMED" in str(snipe).upper()
    snipe_verdict=snipe_verdict if isinstance(snipe_verdict,dict) else {}
    verdict_status=str(snipe_verdict.get("status","")).upper()
    verdict_votes=int(snipe_verdict.get("votes",0) or 0)
    verdict_confidence=float(snipe_verdict.get("confidence",0) or 0)
    verdict_risk=float(snipe_verdict.get("flip_risk",100) or 100)
    risky_snipe=(verdict_status=="RISKY" and verdict_votes>=1
                 and verdict_confidence>=50 and verdict_risk<75)
    confirmed_snipe=(verdict_status=="CONFIRMED" and verdict_votes>=2
                     and verdict_confidence>=60 and verdict_risk<60)
    trade_type="SCALP" if tf==5 and (legacy_snipe_passed or risky_snipe or confirmed_snipe) else "HOLD"
    if legacy_snipe_passed:
        # This is only the legacy sub-check; the dashboard's three-brain verdict is authoritative.
        snipe=str(snipe).replace("SNIPE CONFIRMED","LEGACY FILTERS PASS · THREE-BRAIN VERDICT REQUIRED",1)
    confidence=entry_confidence(c,asset,tf,trade_type)
    # The three-brain adjudicator is the only path that records a confirmed snipe.
    current_risk=int(brain.get("flip_risk",95))
    pm_quote=(f"POLYMARKET {side} · bid {stats['bid']:.3f} / ask {stats['ask']:.3f} · buy-side implied {stats['ask']*100:.1f}% {pct_bar(round(stats['ask']*100))} (contract price, not bot win probability)")
    reasons=[]
    if abs(tech["score"])<required:reasons.append(f"signal votes {abs(tech['score'])}/5; need {required}")
    if not confirm:reasons.append("short momentum not aligned")
    if not brain["agrees"] and not risky_snipe:reasons.append("SECOND BRAIN: "+brain["label"])
    if not confidence["ready"] and not risky_snipe:reasons.append(confidence["reason"])
    elif confidence["ready"] and confidence["rate"]<(50.0 if risky_snipe else MIN_ENTRY_CONFIDENCE):
        reasons.append("LEARNED SUCCESS RATE "+str(round(confidence["rate"],1))+"% below the tier entry floor")
    if current_risk >= (75 if risky_snipe else 70):
        reasons.append(f"FLIP RISK {current_risk}/100 · no new entry")
    if risky_snipe:
        flow_age=flow.get("trade_age"); quote_age=flow.get("quote_age")
        exchange_age=exchange.get("trade_age"); book_age=exchange.get("book_age")
        risk_flow_ok=(bool(flow.get("stream_connected")) and flow_age is not None
                      and float(flow_age)<=3 and quote_age is not None and float(quote_age)<=5
                      and int(flow.get("trade_count",0) or 0)>=2
                      and float(flow.get("net_flow_pct",0) or 0)*(1 if side=="UP" else -1)>=10
                      and float(flow.get("trade_move_pct",0) or 0)*(1 if side=="UP" else -1)>=1.0)
        risk_exchange_ok=(bool(exchange.get("stream_connected")) and exchange_age is not None
                          and float(exchange_age)<=3 and book_age is not None and float(book_age)<=3
                          and float(exchange.get("depth_usd",0) or 0)>=5000)
        if not risk_flow_ok: reasons.append("RISKY SCALP BLOCKED · contract tape is not fresh/aligned")
        if not risk_exchange_ok: reasons.append("RISKY SCALP BLOCKED · exchange book/depth is not fresh")
    if signed_imb< -0.10:reasons.append("selected-token order book opposes signal")
    if stats["spread"]>MAX_SPREAD:reasons.append("spread too wide")
    if stats["depth"]<MIN_DEPTH:reasons.append("book too thin")
    scalp_target_roi=((0.10 if risky_snipe else
                       max(0.20,adaptive_scalp_target(brain,confidence,tech,side)))
                      if trade_type=="SCALP" else None)
    if trade_type=="SCALP":
        if not scalp_entry_price_supported(stats["ask"],scalp_target_roi):
            reasons.append("snipe price is outside 1–99% or lacks room for its 10–50% tier target")
    elif not MIN_ASK<=stats["ask"]<=MAX_ASK:
        reasons.append("hold contract price outside conservative entry band")
    if learn["pause"]:reasons.append("learning safety pause after weak recent results")
    day_pnl=daily_paper_pnl(c)
    if day_pnl<=-DAILY_LOSS_LIMIT:reasons.append(f"daily paper loss limit reached ({day_pnl:+.2f}/{-DAILY_LOSS_LIMIT:.2f} USD)")
    open_n=c.execute("SELECT COUNT(*) n FROM calls WHERE status='OPEN'").fetchone()["n"]
    if open_n>=MAX_OPEN:reasons.append("maximum open paper calls reached")
    if reasons:return "WAIT · "+"; ".join(dict.fromkeys(reasons))+" · "+pm_quote+" · "+snipe+" · COURT: "+brain["debate"]
    asset_stats=paper_trade_stats(c,asset=asset,mode=trade_type)
    forecast_stats=asset_paper_stats(c,asset,False)
    snipe_stats=asset_paper_stats(c,asset,True)
    rank=(abs(int(tech.get("score",0)))*10 + max(0,int(brain.get("score",0)))*5 +
          (100-current_risk)*0.5 + float(confidence["rate"])*0.25 +
          min(10,int(asset_stats["current_streak"]))*2 +
          min(10,int(forecast_stats["current_streak"]))*1.0 +
          min(10,int(snipe_stats["current_streak"]))*1.5)
    if defer_entry:
        return "QUALIFIED CANDIDATE · PRIORITY "+str(round(rank,1))+" · learned "+str(round(confidence["rate"],1))+"%/"+str(confidence["sample"])+" · streak "+str(asset_stats["current_streak"])
    portfolio=portfolio_metrics(c)
    exposure_cap=portfolio["starting"]*PAPER_TOTAL_EXPOSURE_FRACTION
    exposure_remaining=max(0.0,exposure_cap-portfolio["invested"])
    stake=min(portfolio["equity"]*PAPER_POSITION_FRACTION,portfolio["cash"],exposure_remaining)
    if stake<10.0:
        return (f"WAIT · 5% total paper exposure cap reached or too little room · "
                f"cap ${exposure_cap:,.2f} · currently invested ${portfolio['invested']:,.2f} · "
                f"remaining budget ${exposure_remaining:,.2f}")
    qty=stake/stats["ask"]
    # A confirmed 5m snipe is the quick in/out SCALP; sustained/15m entries are HOLDs.
    target_roi=TARGET_PROFIT_ROI if trade_type=="HOLD" else scalp_target_roi
    target_roi,stop_roi=normalize_trade_controls(trade_type,target_roi,SCALP_STOP_ROI if trade_type=="SCALP" else STOP_ROI)
    max_hold_minutes=int(tf)*(2 if trade_type=="HOLD" else 1)
    trade_features=dict(tech)
    trade_features.update({"trade_mode":trade_type,"trade_target_roi":target_roi,
                           "trade_stop_roi":stop_roi,"max_hold_minutes":max_hold_minutes})
    try:
        c.execute("INSERT INTO calls(market_id,slug,asset,timeframe,side,token_id,entry,stake,qty,remaining_qty,score,features,created_at,last_mark,peak_mark) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          (str(m.get("id")),str(m.get("slug","")),asset,tf,side,tid,stats["ask"],stake,qty,qty,tech["score"],json.dumps(trade_features),iso(),float(stats["bid"]),float(stats["ask"])))
        call_id=c.execute("SELECT last_insert_rowid() n").fetchone()["n"]
        cash=portfolio["cash"]-stake
        set_bot_state(c,"paper_cash",cash)
        add_ledger(c,call_id,"ENTRY",asset,side,-stake,stats["ask"],qty,0,cash,
                   f"Bought {qty:.4f} contracts at ask; position sizing {PAPER_POSITION_FRACTION*100:.2f}% of paper equity")
        c.commit()
        send("",
             embed=trade_event_embed(asset,tf,side,"ENTRY",trade_type,
                 float(stats["ask"]),float(stats["bid"]),0.0,tech,float(stats.get("imbalance",0)),
                 f"{trade_type} {side} · take profit {target_roi*100:+.1f}% · stop {stop_roi*100:+.1f}% · exit on signal invalidation or after {max_hold_minutes} minutes.",
                 min(0.99,float(stats["ask"])*(1+target_roi)),max(0.01,float(stats["ask"])*(1+stop_roi)),
                 target_roi,stop_roi,max_hold_minutes))
    except sqlite3.IntegrityError:return "Already paper-tracked this market/side"
    return f"PAPER ENTRY {side} @ ask {stats['ask']:.3f} · ${stake:,.2f} invested · {qty:.2f} contracts · cash ${cash:,.2f} · spread {stats['spread']:.3f} · {pm_quote} · {snipe} · COURT: {brain['debate']}"
def fetch_gamma_markets(market_ids, max_workers=12):
    """Fetch settlement status for unique open markets concurrently."""
    ids=list(dict.fromkeys(str(x) for x in market_ids if x))
    if not ids:return {}
    from concurrent.futures import ThreadPoolExecutor, as_completed
    results={}
    with ThreadPoolExecutor(max_workers=min(max(1,int(max_workers)),len(ids)),
                            thread_name_prefix="settlement-prefetch") as pool:
        futures={pool.submit(get,f"{GAMMA}/markets/{market_id}"):market_id for market_id in ids}
        for future in as_completed(futures):
            market_id=futures[future]
            try:results[market_id]=future.result()
            except Exception as exc:results[market_id]={"_fetch_error":str(exc)}
    return results


def resolve_calls(c):
    resolve_forecasts(c)
    # Score all pending brain votes with one join instead of N+1 database reads.
    pending_votes=c.execute("""
        SELECT b.id,b.market_id,b.asset,b.timeframe,b.vote,
               f.winning_side,f.initial_side,f.flip_count,f.outcome
        FROM brain_vote_journal b
        JOIN forecast_journal f
          ON f.market_id=b.market_id AND f.asset=b.asset AND f.timeframe=b.timeframe
        WHERE b.status='OPEN' AND f.status='RESOLVED'
        ORDER BY b.id
    """).fetchall()
    publish_by_market={}
    resolved_at=iso()
    for vote_row in pending_votes:
        winning=str(vote_row["winning_side"] or "").upper()
        if winning not in ("UP","DOWN"):continue
        scored=settled_brain_score(vote_row["vote"],winning)
        if scored.get("scored"):
            c.execute("UPDATE brain_vote_journal SET status='RESOLVED',result=?,winning_side=?,resolved_at=? WHERE id=?",
                      (scored["result"],winning,resolved_at,vote_row["id"]))
        key=(str(vote_row["market_id"]),str(vote_row["asset"]),int(vote_row["timeframe"]))
        if key not in publish_by_market:
            initial=str(vote_row["initial_side"] or winning)
            publish_by_market[key]={
                "bot":"multi","asset":str(vote_row["asset"]).upper(),"timeframe":int(vote_row["timeframe"]),
                "event_type":"settled_outcome","side":winning,"initial_side":initial,
                "score":0,"market_score":0,"flip_risk":50,
                "outcome":str(vote_row["outcome"] or ("WIN" if initial==winning else "LOSS")),
                "features":{"flip_count":int(vote_row["flip_count"] or 0)}
            }
    if pending_votes:
        c.commit()
        jarvis_publish_batch(publish_by_market.values(),max_workers=12)
    # Resolve saved snipe-direction calls separately from ordinary paper entries.
    snipe_rows=c.execute("SELECT * FROM snipe_journal WHERE status='OPEN' ORDER BY id").fetchall()
    stamp=time.time()
    due_snipe_rows=[]
    for sr in snipe_rows:
        try:
            if stamp-float(sr["last_check"] or 0)<180: continue
            c.execute("UPDATE snipe_journal SET last_check=? WHERE id=?",(stamp,sr["id"]))
            due_snipe_rows.append(sr)
        except Exception:
            continue
    if due_snipe_rows:c.commit()
    open_rows=c.execute("SELECT * FROM calls WHERE status='OPEN'").fetchall()
    market_ids=[row["market_id"] for row in due_snipe_rows]+[row["market_id"] for row in open_rows]
    market_data=fetch_gamma_markets(market_ids,max_workers=20)
    for sr in due_snipe_rows:
        try:
            data=market_data.get(str(sr["market_id"])) or {}
            if data.get("_fetch_error") or not data.get("closed"): continue
            outcomes=jlist(data.get("outcomes")); prices=jlist(data.get("outcomePrices"))
            mapping={str(o).lower():float(p) for o,p in zip(outcomes,prices)}
            winning="UP" if mapping.get("up",mapping.get("yes",0))>=0.99 else "DOWN" if mapping.get("down",mapping.get("no",0))>=0.99 else None
            if not winning: continue
            result="WIN" if winning==sr["side"] else "LOSS"
            resolved_at=iso()
            c.execute("UPDATE snipe_journal SET status='RESOLVED',result=?,resolved_at=? WHERE id=?",
                      (result,resolved_at,sr["id"]))
            c.commit()
        except Exception as e: print(f"Snipe resolve {sr['market_id']}: {type(e).__name__}: {e}",flush=True)
    for r in open_rows:
        try:
            data=market_data.get(str(r["market_id"])) or {}
            if data.get("_fetch_error") or not data.get("closed"):continue
            outs=jlist(data.get("outcomes")); prices=jlist(data.get("outcomePrices"))
            mapping={str(o).lower():float(p) for o,p in zip(outs,prices)}
            winning=None
            if mapping.get("up",0)>=0.99 or mapping.get("yes",0)>=0.99:winning="UP"
            elif mapping.get("down",0)>=0.99 or mapping.get("no",0)>=0.99:winning="DOWN"
            if winning is None:continue
            won=(winning==r["side"]); rem=float(r["remaining_qty"] or 0.0)
            payout=rem if won else 0.0
            pnl=float(r["realized_pnl"] or 0.0)+payout-(rem*float(r["entry"]))
            cash=float(bot_state_value(c,"paper_cash",str(PAPER_STARTING_BANKROLL)))+payout
            set_bot_state(c,"paper_cash",cash)
            add_ledger(c,r["id"],"SETTLEMENT",r["asset"],r["side"],payout,1.0 if won else 0.0,rem,
                       payout-rem*float(r["entry"]),cash,"Market settlement payout; remaining shares marked to $1 or $0")
            c.execute("UPDATE calls SET status='RESOLVED',result=?,pnl=?,remaining_qty=0,resolved_at=?,last_mark=? WHERE id=?",
                      ("WIN" if pnl>0 else "LOSS",pnl,iso(),1.0 if won else 0.0,r["id"]))
            c.commit()
            # Result is reflected in the single dashboard; no separate Discord alert.
        except Exception as e:print(f"Resolve check {r['market_id']}: {type(e).__name__}: {e}")



def manage_open_calls(c, asset, tech, timeframe=None, peer_context=None):
    if timeframe in (5,15):
        rows=c.execute("SELECT * FROM calls WHERE status='OPEN' AND asset=? AND timeframe=?",(asset,int(timeframe))).fetchall()
    else:
        rows=c.execute("SELECT * FROM calls WHERE status='OPEN' AND asset=?",(asset,)).fetchall()
    for r in rows:
        try:
            stats=book_stats(r["token_id"])
            if not stats or not book_stats_fresh(stats): continue
            entry=float(r["entry"]); bid=float(stats["bid"])
            if entry<=0: continue
            roi=bid/entry-1.0; rem=float(r["remaining_qty"] or 0.0)
            try: call_features=json.loads(r["features"] or "{}")
            except Exception: call_features={}
            trade_type="SCALP" if str(call_features.get("trade_mode","HOLD")).upper()=="SCALP" else "HOLD"
            target_roi,stop_roi=normalize_trade_controls(
                trade_type,
                call_features.get("trade_target_roi",SCALP_MIN_TARGET_ROI if trade_type=="SCALP" else TARGET_PROFIT_ROI),
                call_features.get("trade_stop_roi",SCALP_STOP_ROI if trade_type=="SCALP" else STOP_ROI),
            )
            call_features["trade_target_roi"]=target_roi
            call_features["trade_stop_roi"]=stop_roi
            try:
                max_hold_minutes=max(1,int(call_features.get("max_hold_minutes",int(r["timeframe"])*(1 if trade_type=="SCALP" else 2))))
            except (TypeError,ValueError):
                max_hold_minutes=max(1,int(r["timeframe"])*(1 if trade_type=="SCALP" else 2))
            try: elapsed_minutes=max(0.0,(now()-datetime.fromisoformat(str(r["created_at"]).replace("Z","+00:00"))).total_seconds()/60.0)
            except Exception: elapsed_minutes=0.0
            realized=float(r["realized_pnl"] or 0.0); partial=int(r["partial_taken"] or 0)
            sign=1 if r["side"]=="UP" else -1
            aligned=int(tech["score"])*sign
            peak=max(float(r["peak_mark"] or entry),bid)
            opposing=stats["imbalance"]*sign
            # Re-check open positions against independent live feeds on every scan.
            exchange=exchange_snapshot(asset,seconds=5)
            coinbase=coinbase_snapshot(asset,seconds=10)
            flow=live_flow_snapshot(r["token_id"],seconds=5)
            position_risk=flip_risk(tech,r["side"],float(stats.get("imbalance",0)))
            brain=second_brain(tech,stats,r["side"],c=c,asset=asset,tf=int(r["timeframe"]),
                               market_id=r["market_id"],flow=flow,exchange=exchange,coinbase=coinbase,peer_context=peer_context)
            ex_fresh=(bool(exchange.get("stream_connected")) and int(exchange.get("trade_count",0) or 0)>=4
                      and all(x is not None and float(x)<=3.0 for x in
                              (exchange.get("trade_age"),exchange.get("book_age"),exchange.get("quote_age"))))
            ex_net=float(exchange.get("net_flow_pct",0) or 0)*sign
            ex_book=float(exchange.get("imbalance",0) or 0)*sign
            ex_move=exchange.get("trade_move_pct")
            ex_c1=exchange.get("candle_1m_pct"); ex_c5=exchange.get("candle_5m_pct")
            binance_opposes=(ex_fresh and ex_net<=-15 and ex_book<=-0.04 and
                ((ex_move is not None and float(ex_move)*sign<=-0.02) or
                 (ex_c1 is not None and ex_c5 is not None and float(ex_c1)*sign<0 and float(ex_c5)*sign<0)))
            cb_fresh=(bool(coinbase.get("available")) and bool(coinbase.get("fresh"))
                      and int(coinbase.get("trade_count",0) or 0)>=3)
            cb_net=coinbase.get("net_flow_pct"); cb_book=coinbase.get("imbalance")
            coinbase_opposes=(cb_fresh and cb_net is not None and cb_book is not None
                and float(cb_net)*sign<=-15 and float(cb_book)*sign<=-0.03)
            flow_fresh=(bool(flow.get("stream_connected")) and int(flow.get("trade_count",0) or 0)>=3
                and flow.get("trade_age") is not None and float(flow.get("trade_age"))<=3
                and flow.get("quote_age") is not None and float(flow.get("quote_age"))<=5)
            poly_opposes=(flow_fresh and float(flow.get("net_flow_pct",0) or 0)<=-20
                and flow.get("trade_move_pct") is not None and float(flow.get("trade_move_pct"))<=-0.20)
            chart_opposes=(aligned<=-3 and float(tech.get("move1",0))*sign<0
                           and float(tech.get("move3",0))*sign<0)
            opposing_sources=sum((binance_opposes,coinbase_opposes,poly_opposes,chart_opposes))
            sign_chart=1 if r["side"]=="UP" else -1
            chart_recovery=(float(tech.get("move1",0) or 0)*sign_chart>0 and
                            float(tech.get("move3",0) or 0)*sign_chart>0 and
                            float(tech.get("move10",0) or 0)*sign_chart>=-0.02)
            exchange_recovery=(ex_fresh and ex_net*sign_chart>=12 and ex_book*sign_chart>=0.03 and
                               ((ex_move is not None and float(ex_move)*sign_chart>=0) or
                                (ex_c1 is not None and ex_c5 is not None and float(ex_c1)*sign_chart>0 and float(ex_c5)*sign_chart>0)))
            coinbase_recovery=(cb_fresh and cb_net is not None and cb_book is not None and
                               float(cb_net)*sign_chart>=10 and float(cb_book)*sign_chart>=0.02)
            contract_recovery=(flow_fresh and float(flow.get("net_flow_pct",0) or 0)>=10 and
                               flow.get("trade_move_pct") is not None and float(flow.get("trade_move_pct"))>=0.10)
            recovery_sources=sum((chart_recovery,exchange_recovery,coinbase_recovery,contract_recovery))
            recovery_confirmed=(recovery_sources>=2 and (brain.get("agrees") or recovery_sources>=3))
            call_features["recovery_confirmed"]=bool(recovery_confirmed)
            call_features["recovery_sources"]=int(recovery_sources)
            early_invalidation=((opposing_sources>=2 and not recovery_confirmed) or
                (opposing_sources>=1 and not brain.get("agrees") and position_risk>=78 and roi<=0 and not recovery_confirmed))
            exit_qty=0.0; action="HOLD"
            partial_threshold=target_roi if trade_type=="SCALP" else min(PARTIAL_PROFIT_ROI,target_roi*0.5)
            if roi<=stop_roi: action="FAST PROTECTIVE EXIT · HARD STOP"; exit_qty=rem
            elif early_invalidation: action="FAST SIGNAL INVALIDATION EXIT"; exit_qty=rem
            elif elapsed_minutes>=max_hold_minutes and not (recovery_confirmed and roi<target_roi): action="TIME LIMIT EXIT"; exit_qty=rem
            elif trade_type=="SCALP":
                scalp_action,exit_fraction=scalp_profit_action(roi,target_roi,peak,bid,partial,recovery_confirmed=recovery_confirmed)
                if exit_fraction>0:
                    runner_target_roi=min(SCALP_MAX_TARGET_ROI,max(TARGET_PROFIT_ROI,target_roi*1.5))
                    action=(f"SCALP TARGET PARTIAL · SELL 50% AT +{target_roi*100:.0f}% / TRAIL RUNNER"
                            if scalp_action=="SCALP_TARGET_PARTIAL" else
                            f"SCALP TARGET EXIT · CLOSE RUNNER AT +{runner_target_roi*100:.0f}% ROI"
                            if scalp_action=="SCALP_TARGET_EXIT" else
                            "SCALP TRAILING EXIT · PROFIT GIVEBACK")
                    exit_qty=rem*exit_fraction
                elif scalp_action=="SCALP_RUNNER_HOLD":
                    action="SCALP RUNNER HOLD · TRAILING PROFIT PROTECTED"
            elif roi>=target_roi: action="TARGET EXIT · PROFIT CAP"; exit_qty=rem
            elif partial and bid<=peak*(1.0-TRAILING_GIVEBACK) and not recovery_confirmed: action="TRAILING PROFIT EXIT · MOMENTUM FADED"; exit_qty=rem
            elif roi>=0.02 and (position_risk>=70 or opposing<-0.12 or aligned<=-2) and not recovery_confirmed:
                action="PROTECT OPEN PROFIT · MARKET TURNING"; exit_qty=rem
            elif aligned<=-2 and opposing<-0.08 and not recovery_confirmed: action="EARLY SIGNAL BREAK EXIT"; exit_qty=rem
            elif roi<0 and recovery_confirmed:
                action="RECOVERY WATCH · HOLD WITH 14% HARD STOP"
            elif roi>=partial_threshold and not partial and rem>0:
                action="PARTIAL PROFIT · SELL 50%"; exit_qty=rem/2
            cash=float(bot_state_value(c,"paper_cash",str(PAPER_STARTING_BANKROLL)))
            if exit_qty>0:
                proceeds=bid*exit_qty
                realized+=(bid-entry)*exit_qty; rem-=exit_qty; cash+=proceeds
                set_bot_state(c,"paper_cash",cash)
                closed=rem<=0.000001
                result=("WIN" if realized>0 else "LOSS" if realized<0 else "BREAKEVEN") if closed else None
                c.execute("UPDATE calls SET remaining_qty=?,realized_pnl=?,partial_taken=?,last_action=?,status=?,pnl=?,result=?,resolved_at=?,last_mark=?,peak_mark=? WHERE id=?",
                  (max(0,rem),realized,1 if "PARTIAL" in action else partial,action,
                   "RESOLVED" if closed else "OPEN",realized if closed else None,
                   result,iso() if closed else None,bid,peak,r["id"]))
                add_ledger(c,r["id"],"PARTIAL_EXIT" if not closed else "EXIT",r["asset"],r["side"],
                           proceeds,bid,exit_qty,(bid-entry)*exit_qty,cash,
                           f"{action}; sold {exit_qty:.4f} contracts at executable bid")
                c.commit()
            else:
                c.execute("UPDATE calls SET last_mark=?,peak_mark=?,features=? WHERE id=?",
                           (bid,peak,json.dumps(call_features),r["id"]))
                c.commit()
            if action!=r["last_action"]:
                # Trade actions are displayed inside the matching asset/timeframe
                # dashboard column. Do not emit standalone Discord messages.
                c.execute("UPDATE calls SET last_action=? WHERE id=?",(action,r["id"])); c.commit()
        except Exception as e: print(f"Position manager {r['id']}: {type(e).__name__}: {e}")


def flip_risk(tech, side, imbalance=0.0):
    """Heuristic flip-risk score; higher means more reversal warning, not probability."""
    score=int(tech.get('score',0)); m1=float(tech.get('fast_move_pct',tech.get('move1',0))); m3=float(tech.get('mid_move_pct',tech.get('move3',0))); rsi=float(tech.get('rsi',50))
    risk=48-abs(score)*6
    against=(side=='UP' and (m1<0 or m3<0)) or (side=='DOWN' and (m1>0 or m3>0))
    strongly_against=(side=='UP' and m1<0 and m3<0) or (side=='DOWN' and m1>0 and m3>0)
    if against: risk+=14
    if strongly_against: risk+=12
    if (side=='UP' and rsi>=72) or (side=='DOWN' and rsi<=28): risk+=12
    # Positive imbalance supports the selected outcome token, UP or DOWN.
    opposing=-float(imbalance)
    if opposing>0.10: risk+=min(18,int((opposing-0.10)*60))
    range_pos=tech.get("range_position")
    if range_pos is not None and ((side=="UP" and float(range_pos)>=90) or (side=="DOWN" and float(range_pos)<=10)): risk+=8
    return max(5,min(95,int(round(risk))))

def market_outlook(tech, exchange=None, coinbase=None, two_sided=None):
    """Describe plausible market paths without turning a weak read into a trade call."""
    tech=tech or {}; exchange=exchange or {}; coinbase=coinbase or {}; two_sided=two_sided or {}
    up=0.0; down=0.0; evidence=[]
    up_votes=int(tech.get("up_votes",0) or 0); down_votes=int(tech.get("down_votes",0) or 0)
    up+=up_votes; down+=down_votes
    if up_votes or down_votes:
        evidence.append("chart votes UP {}/5, DOWN {}/5".format(up_votes,down_votes))
    try:
        fresh=(bool(exchange.get("stream_connected")) and int(exchange.get("trade_count",0) or 0)>=3
               and exchange.get("trade_age") is not None and float(exchange.get("trade_age"))<=3
               and exchange.get("book_age") is not None and float(exchange.get("book_age"))<=3)
        flow=float(exchange.get("net_flow_pct",0) or 0)
        imbalance=float(exchange.get("validated_imbalance",exchange.get("imbalance",0)) or 0)
        if fresh and flow>=12 and imbalance>=0.04:
            up+=2; evidence.append("fresh Binance spot flow and book lean UP")
        elif fresh and flow<=-12 and imbalance<=-0.04:
            down+=2; evidence.append("fresh Binance spot flow and book lean DOWN")
    except (TypeError,ValueError):
        pass
    try:
        if bool(coinbase.get("available")) and bool(coinbase.get("fresh")) and int(coinbase.get("trade_count",0) or 0)>=3:
            cb_flow=float(coinbase.get("net_flow_pct") or 0)
            cb_imb=float(coinbase.get("imbalance") or 0)
            if cb_flow>=12 and cb_imb>=0.03:
                up+=1.5; evidence.append("fresh Coinbase flow leans UP")
            elif cb_flow<=-12 and cb_imb<=-0.03:
                down+=1.5; evidence.append("fresh Coinbase flow leans DOWN")
    except (TypeError,ValueError):
        pass
    for key in ("up","down"):
        votes=int((two_sided.get(key) or {}).get("votes",0) or 0)
        if votes>=2:
            if key=="up": up+=1.0
            else: down+=1.0
            evidence.append("Polymarket {} contract has {} supporting votes".format(key.upper(),votes))
    m1=float(tech.get("move1",0) or 0)
    m3=float(tech.get("mid_move_pct",tech.get("move3",0)) or 0)
    if m1>0.02 and m3>0.02:
        up+=1; evidence.append("1m and 3m momentum are rising")
    elif m1< -0.02 and m3< -0.02:
        down+=1; evidence.append("1m and 3m momentum are falling")
    if up-down>=2.0: bias="UPWARD LEAN"
    elif down-up>=2.0: bias="DOWNWARD LEAN"
    else: bias="MIXED / RANGE"
    high=float(tech.get("range_high",0) or 0); low=float(tech.get("range_low",0) or 0)
    def px(value):
        return "$"+format(value,",.6g") if value>0 else "the recent range boundary"
    up_path="buyers break and hold above {} with fresh volume and positive spot flow".format(px(high))
    down_path="sellers break below {} with fresh volume and negative spot flow".format(px(low))
    range_path="neither boundary breaks; momentum and order flow remain mixed"
    if bias=="UPWARD LEAN":
        watch="watch for acceptance above {}; the lean weakens if price loses near-term support".format(px(high))
    elif bias=="DOWNWARD LEAN":
        watch="watch for acceptance below {}; the lean weakens if price reclaims near-term resistance".format(px(low))
    else:
        watch="wait for a confirmed break of {} or {}; until then, a range is plausible".format(px(high),px(low))
    evidence_text="; ".join(evidence[:4]) if evidence else "no fresh directional confirmation yet"
    return {"bias":bias,"up_scenario":up_path,"down_scenario":down_path,
            "sideways_scenario":range_path,"watch":watch,"evidence":evidence_text,
            "up_score":round(up,1),"down_score":round(down,1)}


def live_hold_outlook(tech, side, three_brain):
    """Live hold-support meter from three-brain evidence and current chart alignment; never odds."""
    if side not in ("UP","DOWN"):
        return 0, "NO DIRECTIONAL HOLD · review MARKET OUTLOOK scenarios; no entry until evidence confirms a side"
    review=(three_brain or {}).get(side.lower(),{})
    confidence=float(review.get("confidence",0) or 0)
    risk=float(review.get("flip_risk",100) or 100)
    votes=int(review.get("votes",0) or 0)
    score=0.65*confidence+0.35*(100-risk)
    sign=1 if side=="UP" else -1
    m1=float(tech.get("fast_move_pct",tech.get("move1",0)) or 0)*sign
    m3=float(tech.get("mid_move_pct",tech.get("move3",0)) or 0)*sign
    m10=float(tech.get("horizon_move_pct",tech.get("move10",0)) or 0)*sign
    if m1>0 and m3>0 and m10>0: score+=6
    elif m1<=0 and m3<=0: score-=12
    elif m1<=0 or m3<=0: score-=6
    if votes<2: score-=12
    score=max(5,min(95,int(round(score))))
    price=float(tech.get("price",0) or 0)
    tf=int(tech.get("timeframe",5) or 5)
    range_pct=max(0.0,float(tech.get("range_pct",0) or 0))
    target_pct=max(0.15,min(0.60 if tf==5 else 1.20,range_pct*(0.18 if tf==5 else 0.22)))
    stop_pct=max(0.08,target_pct*0.55)
    target=price*(1+sign*target_pct/100) if price>0 else 0
    invalid=price*(1-sign*stop_pct/100) if price>0 else 0
    marks=(f" · HOLD TILL ${target:,.6g} · invalidate ${invalid:,.6g}" if target>0 and invalid>0 else " · hold target warming")
    if risk>=70 or score<45:
        plan="WEAK HOLD · protect / wait for fresh agreement; do not hold blindly"+marks
    elif score>=75 and risk<45:
        plan="HOLD while evidence stays aligned; reassess each scan"+marks
    else:
        plan="CAUTIOUS HOLD · reassess next scan"+marks
    return score, plan


def pct_bar(value, width=12):
    value=max(0,min(100,int(value))); filled=round(value*width/100)
    return '█'*filled+'░'*(width-filled)

def color_pct_bar(value, fill='🟩', width=10):
    value=max(0,min(100,int(value)))
    filled=round(value*width/100)
    return fill*filled+'⬜'*(width-filled)

def score_bar(score, width=10):
    filled=round(abs(int(score))*width/5)
    return '▰'*filled+'▱'*(width-filled)

def line_asset(raw):
    import re
    m=re.search(r"\*\*([A-Z0-9]{2,12}) (?:5|15)m\*\*",raw)
    return m.group(1) if m else None

def select_top_assets(lines):
    """Show every configured crypto asset consistently, not whichever score is highest."""
    return set(TOP_ASSETS)


def write_site_data(c, lines):
    import re
    markets=[]
    for raw in lines:
        clean=raw.replace('**','').replace('`','')
        match=re.search(r'([A-Z0-9]{2,12})\s+(5|15)m\s*[·|]',clean)
        if not match: continue
        asset,tf=match.group(1),int(match.group(2))
        sm=re.search(r'·\s*(UP|DOWN|WAIT)\s*\(([+-]?\d+)/5\)',clean)
        score=int(sm.group(2)) if sm else 0; side=sm.group(1) if sm else '—'
        rsi_m=re.search(r'RSI\s+(\d+)',clean); rsi=float(rsi_m.group(1)) if rsi_m else 50
        m1=re.search(r'1m\s+([+-]?\d+\.\d+)%',clean); move1=float(m1.group(1)) if m1 else 0
        m3=re.search(r'3m\s+([+-]?\d+\.\d+)%',clean); move3=float(m3.group(1)) if m3 else 0
        m10=re.search(r'10m\s+([+-]?\d+\.\d+)%',clean); move10=float(m10.group(1)) if m10 else 0
        rangem=re.search(r'RANGE 20m\s+(\d+)%',clean); range_position=float(rangem.group(1)) if rangem else None
        risk=flip_risk({'score':score,'move1':move1,'move3':move3,'rsi':rsi,'range_position':range_position},side)
        scalp_m=re.search(r'⚡ SCALP:\s*(.+)',clean)
        scalp=scalp_m.group(1).strip() if scalp_m else 'No scalp call yet'
        status='MARKET NOT FOUND' if 'MARKET NOT FOUND' in clean else 'SCANNED'
        action='NO TRADE' if status!='SCANNED' else ('PAPER ENTRY' if 'PAPER ENTRY' in clean else ('WAIT' if 'WAIT' in clean else 'CHECK SIGNAL'))
        if status!='SCANNED': risk=None
        outlook_m=re.search(r"MARKET OUTLOOK:\s*(.*)",clean)
        markets.append({'asset':asset,'timeframe':tf,'side':side,'score':score,'score_bar':score_bar(score),'rsi':rsi,'range_position':range_position,'move1_pct':move1,'move3_pct':move3,'move10_pct':move10,'risk':risk,'risk_bar':pct_bar(risk) if risk is not None else '', 'risk_label':'HIGH' if risk is not None and risk>=70 else ('MODERATE' if risk is not None and risk>=45 else 'LOW'), 'status':status,'action':action,'scalp':scalp,'market_outlook':outlook_m.group(1) if outlook_m else 'Awaiting fresh market evidence','details':clean[:700]})
    rr=c.execute("SELECT pnl FROM calls WHERE status='RESOLVED' ORDER BY id DESC LIMIT 50").fetchall()
    wins=sum(float(x['pnl'] or 0)>0 for x in rr); n=len(rr); pnl=sum(float(x['pnl'] or 0) for x in rr)
    fr=c.execute("SELECT outcome FROM forecast_journal WHERE status='RESOLVED' ORDER BY resolved_at DESC LIMIT 100").fetchall()
    forecast_wins=sum(x["outcome"]=="WIN" for x in fr); forecast_flips=sum(x["outcome"]=="FLIP" for x in fr); forecast_losses=sum(x["outcome"]=="LOSS" for x in fr)
    positions=[]
    for r in c.execute("SELECT * FROM calls WHERE status='OPEN' ORDER BY id DESC").fetchall():
        try:
            b=book_stats(r['token_id']); bid=float(b['bid']) if b and book_stats_fresh(b) else None; entry=float(r['entry'])
            roi=(bid/entry-1)*100 if bid is not None and entry else None
            feat=json.loads(r['features'] or '{}'); aligned=int(feat.get('score',0))*(1 if r['side']=='UP' else -1)
            risk=flip_risk(feat,r['side'],float(b.get('imbalance',0)) if b else 0)
            if roi is not None and roi<=-8: action='PROTECT / EXIT'; explanation='Down 8% or more from entry: review the protective exit.'
            elif roi is not None and roi>=10: action='TAKE PROFIT'; explanation='The +10% paper target has been reached.'
            elif roi is not None and roi>=5 and not r['partial_taken']: action='SELL 50%'; explanation='The +5% partial-profit level has been reached.'
            elif risk>=70: action='EXIT RISK'; explanation='Flip-risk estimate is elevated; review the position.'
            else: action='HOLD'; explanation='No paper exit threshold is currently triggered.'
            positions.append({'asset':r['asset'],'timeframe':r['timeframe'],'side':r['side'],'entry':entry,'bid':bid,'roi_pct':round(roi,2) if roi is not None else None,'risk':risk,'action':action,'explanation':explanation,'paper_only':True})
        except Exception as e: positions.append({'asset':r['asset'],'timeframe':r['timeframe'],'side':r['side'],'action':'CHECK DATA','explanation':str(e)[:120],'paper_only':True})
    data={'updated_at':iso(),'source':'multi_currency_bot','paper_only':True,'summary':{'resolved_sample':n,'wins':wins,'losses':n-wins,'win_rate':round(100*wins/n,1) if n else None,'loss_rate':round(100*(n-wins)/n,1) if n else None,'realized_pnl':round(pnl,2),'open_positions':len(positions),'forecast_score':{'resolved_sample':len(fr),'wins':forecast_wins,'flips':forecast_flips,'losses':forecast_losses,'flip_is_tie':True}},'markets':markets,'positions':positions,'disclaimer':'Signal and flip-risk scores are heuristic, not probabilities or guarantees. Forecast WIN/FLIP/LOSS uses resolved paper forecasts; FLIP is neutral. Paper trading only.'}
    forecast_all=c.execute("SELECT outcome FROM forecast_journal WHERE status='RESOLVED' AND outcome IN ('WIN','FLIP','LOSS') ORDER BY resolved_at DESC,market_id DESC,timeframe DESC").fetchall()
    current=0; best=0
    for item in reversed(forecast_all):
        if item['outcome'] in ('WIN','FLIP'):
            current+=1; best=max(best,current)
        else: current=0
    saved_record=c.execute("SELECT value FROM bot_state WHERE key='forecast_win_streak_record'").fetchone()
    best=max(best,int(saved_record['value']) if saved_record else 0)
    data['current_streak']=current; data['best_streak']=best
    data['forecast_performance']={'sample':forecast_wins+forecast_flips+forecast_losses,'wins':forecast_wins+forecast_flips,'losses':forecast_losses,'win_rate':round(100*(forecast_wins+forecast_flips)/(forecast_wins+forecast_flips+forecast_losses),1) if (forecast_wins+forecast_flips+forecast_losses) else None}
    sn=all_snipe_stats(c)
    data['snipe']={'label':'SNIPE PERFORMANCE · SETTLED ONLY','sample':sn.get('sample',0),'wins':sn.get('wins',0),'losses':sn.get('losses',0),'win_rate':sn.get('win_rate'),'current_streak':sn.get('current_streak',0),'best_streak':sn.get('best_streak',0)}
    Path('docs').mkdir(exist_ok=True)
    Path('docs/data.json').write_text(json.dumps(data,indent=2),encoding='utf-8')
def market_embeds(lines):
    import re
    result=[]
    pattern=re.compile(r'\*\*([A-Z0-9]{2,12}) (5|15)m\*\* · \*\*(UP|DOWN|WAIT)\*\* \(([+-]?\d+)/5(?: net)?\) · .*?RSI (\d+) · 1m ([+-]?\d+\.\d+)% · 3m ([+-]?\d+\.\d+)% · RANGE 20m (\d+)%')
    missing=re.compile(r'\*\*([A-Z0-9]{2,12}) (5|15)m\*\* · MARKET NOT FOUND')
    for raw in lines:
        first=raw.split('\n',1)[0]
        no_market=missing.search(first)
        if no_market:
            asset,tf=no_market.groups()
            result.append({'title':f'{asset} · {tf} MIN · NO VERIFIED MARKET','description':'**NO TRADE**\nThe scanner could not verify an active market for this timeframe. It will check again next scan.','color':0x8794a8,'fields':[{'name':'STATUS','value':'Market unavailable','inline':True},{'name':'FLIP RISK','value':'— · no market data','inline':True}],'footer':{'text':'No signal issued · paper only'}})
            continue
        match=pattern.search(first)
        if not match: continue
        asset,tf,side,score,rsi,m1,m3,range_position=match.groups()
        tech={'score':int(score),'move1':float(m1),'move3':float(m3),'rsi':float(rsi),'range_position':float(range_position)}
        risk=flip_risk(tech,side)
        # Directional strength is a display score from indicator agreement,
        # not a calibrated chance of winning.
        # The live three-brain hold outlook supersedes this fallback when present.
        hold=max(5,min(95,50+abs(int(score))*8+(6 if float(m1)*int(score)>0 else -8)))
        if risk>=70: hold=max(5,hold-10)
        body=raw.split('\n',1)[1] if '\n' in raw else 'No action detail'
        hold_match=re.search(r'HOLD OUTLOOK:\s*(\d+)/100\s*·\s*([^\n]+)',body)
        hold_plan=hold_match.group(2).strip() if hold_match else "Reassess with each fresh scan; exit on invalidation or market close"
        if hold_match: hold=int(hold_match.group(1))
        body_lines=body.splitlines()
        two_sided_idx=next((i for i,line in enumerate(body_lines) if "TWO-SIDED SNIPE" in line),None)
        two_sided_display="\n".join(body_lines[two_sided_idx:two_sided_idx+5]) if two_sided_idx is not None else "Two-sided snipe review warming up"
        # Explain the call in everyday language, using the same measured inputs.
        momentum_words = "short moves are going up" if float(m1)>0 and float(m3)>0 else "short moves are going down" if float(m1)<0 and float(m3)<0 else "short moves disagree"
        if side == "UP":
            plain_reason = f"{abs(int(score))} of 5 checks lean UP. {momentum_words}. RSI is {rsi}/100."
        elif side == "DOWN":
            plain_reason = f"{abs(int(score))} of 5 checks lean DOWN. {momentum_words}. RSI is {rsi}/100."
        else:
            plain_reason = f"Checks are mixed ({int(score):+d}/5). {momentum_words}. WAIT is safer than guessing."
        plain_reason += f" Price is {float(range_position):.0f}% from the recent low toward the recent high."
        if float(range_position)>=85:
            plain_reason += " Near the recent high: an UP entry may be late."
        elif float(range_position)<=15:
            plain_reason += " Near the recent low: a DOWN entry may be late."
        plain_reason += " The second brain and market checks can still block the entry."
        flip_target="DOWN" if side=="UP" else "UP"
        flip_color="🔴" if flip_target=="DOWN" else "🟢"
        plain_reason += f" FLIP RISK TO {flip_target}: {flip_color} {risk}% · {color_pct_bar(risk,flip_color,8)}. Fresh independent evidence can correct the call on the next scan."
        flip_rate_match=re.search(r'\bflips\s+(\d+)%',body)
        flip_sample_match=re.search(r'(?:recent \d+%/|learning sample )(\d+)',body)
        flip_rate=int(flip_rate_match.group(1)) if flip_rate_match else None
        flip_sample=int(flip_sample_match.group(1)) if flip_sample_match else 0
        pm_match=re.search(r'(POLYMARKET (?:UP|DOWN) · bid [^·]+ · buy-side implied [^·]+)',body)
        if pm_match:
            pm_value=pm_match.group(1)
            odds_match=re.search(r'buy-side implied ([0-9.]+)%',pm_value)
            if odds_match:
                odds=max(0,min(100,round(float(odds_match.group(1)))))
                pm_value=f'{pm_value} {color_pct_bar(odds,"🟩")} **{odds}%**'
        else:
            pm_value='Live Polymarket bid/ask unavailable this scan'
        snipe_line=next((line.strip() for line in body.splitlines()
                         if 'SNIPE DIRECTION:' in line or re.search(r'(?:🟩|🟥)\s*(?:UP|DOWN)\s+SNIPE',line)),
                        'SNIPE WATCH · no confirmed contract move yet')
        snipe_direction_match=re.search(r'SNIPE DIRECTION:\s*(UP|DOWN)|(?:🟩|🟥)\s*(UP|DOWN)\s+SNIPE',snipe_line,re.I)
        snipe_direction=next((g.upper() for g in snipe_direction_match.groups() if g),side) if snipe_direction_match else side
        snipe_strength_match=re.search(r'🎯\s*(\d+)%|(?:strength|evidence)\s*(\d+)(?:/100|%)',snipe_line,re.I)
        # Parse the snipe meters robustly from the full diagnostic.
        snipe_hold_match=re.search(r'SNIPE HOLD METER (\d+)/100',body,re.I)
        snipe_hold=int(snipe_hold_match.group(1)) if snipe_hold_match else None
        snipe_flip_match=re.search(r'FLIP RISK(?: TO (?:UP|DOWN))?\s*:?\s*(?:🔴|🟢)?\s*(\d+)%',snipe_line,re.I)
        snipe_flip_risk=int(snipe_flip_match.group(1)) if snipe_flip_match else None
        snipe_status_match=re.search(r'\b(CONFIRMED|RISKY|WATCH|BLOCKED|NO SNIPE)\b',snipe_line,re.I)
        snipe_status=snipe_status_match.group(0) if snipe_status_match else 'SNIPE WATCH'
        snipe_strength=int(next((g for g in snipe_strength_match.groups() if g is not None),0)) if snipe_strength_match else 0
        snipe_move_match=re.search(r'contract (?:move|trade) ([+-]?\d+\.\d+)%',snipe_line)
        snipe_move=float(snipe_move_match.group(1)) if snipe_move_match else None
        snipe_bar=color_pct_bar(snipe_strength,'🎯')
        snipe_hold_bar=color_pct_bar(snipe_hold,'🟪') if snipe_hold is not None else '—'
        snipe_flip_bar=color_pct_bar(snipe_flip_risk,'🟥') if snipe_flip_risk is not None else '—'
        snipe_meter_lines=(f'**SNIPE HOLD METER: {snipe_hold}%** {snipe_hold_bar}\n'
                           f'**{snipe_direction} SNIPE FLIP-RISK METER: {snipe_flip_risk}%** {snipe_flip_bar}'
                           if snipe_hold is not None and snipe_flip_risk is not None else
                           f'**SNIPE HOLD METER:** {snipe_hold if snipe_hold is not None else "warming up"} · '
                           f'**{snipe_direction} SNIPE FLIP-RISK METER:** {snipe_flip_risk if snipe_flip_risk is not None else "warming up"}')
        exchange_match=re.search(r'EXCHANGE: (.*?)(?: · CHART | · evidence )',snipe_line)
        exchange_display=exchange_match.group(1)[:850] if exchange_match else 'Binance spot trades/order book/candles warming up'
        chart_url=snipe_line.split('CHART ',1)[1].split(' ',1)[0] if 'CHART ' in snipe_line else ''
        chart_display=f'\n[OPEN LIVE CANDLE CHART]({chart_url})' if chart_url.startswith('https://') else ''
        snipe_display=(f'**SNIPE DIRECTION: {snipe_direction}** · **{snipe_status}** · **SNIPE EVIDENCE {snipe_strength}%** {snipe_bar}\n'
                       f'**CONTRACT MOVE {snipe_move:+.2f}%**\n{snipe_meter_lines}\n**LIVE EXCHANGE:** {exchange_display}{chart_display}' if snipe_move is not None else
                       f'**SNIPE DIRECTION: {snipe_direction}** · **{snipe_status}** · **SNIPE EVIDENCE {snipe_strength}%** {snipe_bar}\n{snipe_meter_lines}\n**LIVE EXCHANGE:** {exchange_display}{chart_display}\nBuilding live price baseline')
        outlook_match=re.search(r"MARKET OUTLOOK:\s*([^\n]+)",body)
        outlook_display=outlook_match.group(1).strip() if outlook_match else "No directional edge yet; monitor upside break, downside break, or continued range."
        scalp_line=next((line.replace('⚡ SCALP:','').strip() for line in raw.splitlines() if '⚡ SCALP:' in line),'SCALP: no scalp details')
        up_count=int(re.search(r'SECONDARY 3-OF-4 CONFIRMATION: UP (\d)/4',raw).group(1)) if re.search(r'SECONDARY 3-OF-4 CONFIRMATION: UP (\d)/4',raw) else 0
        down_count=int(re.search(r'SECONDARY 3-OF-4 CONFIRMATION: DOWN (\d)/4',raw).group(1)) if re.search(r'SECONDARY 3-OF-4 CONFIRMATION: DOWN (\d)/4',raw) else 0
        early_call_match=re.search(r'EARLY TECHNICAL CALL: (UP|DOWN)',raw,re.I)
        majority_line=(f'**EARLY DIRECTIONAL CALL: {early_call_match.group(1).upper()} · provisional chart evidence**' if early_call_match else
                       f'**ACTIVE-BRAIN MAJORITY: UP · {up_count}/4 FRESH BRAINS**' if up_count>=2 and up_count>down_count else
                       f'**ACTIVE-BRAIN MAJORITY: DOWN · {down_count}/4 FRESH BRAINS**' if down_count>=2 and down_count>up_count else
                       '**NO CLEAR DIRECTIONAL EDGE · WAIT / STAY OUT**')
        plain_reason=majority_line + " · " + plain_reason
        scalp_active='SCALP CALL' in scalp_line
        snipe_direction_match=re.search(r'SNIPE DIRECTION:\s*(UP|DOWN)|(?:🟩|🟥)\s*(UP|DOWN)\s+SNIPE',snipe_line,re.I)
        scalp_direction_match=re.search(r'SCALP CALL (UP|DOWN)',scalp_line)
        scalp_direction=scalp_direction_match.group(1) if scalp_direction_match else 'NONE · WAIT'
        if risk>=70: level='HIGH · reversal warning'
        elif risk>=45: level='MODERATE · stay alert'
        else: level='LOWER · signal currently aligned'
        if side=='UP': color=0x19C37D
        elif side=='DOWN': color=0xEF4444
        else: color=0x8794A8
        if snipe_direction_match:
            scalp_direction=next((g.upper() for g in snipe_direction_match.groups() if g),side)
            status_match=re.search(r'\b(CONFIRMED|RISKY|NO SNIPE|WATCH|BLOCKED)\b',snipe_line,re.I)
            snipe_status=status_match.group(1).upper() if status_match else 'BIAS'
            scalp_value=f'🎯 **TWO-SIDED SNIPE METERS**\n{two_sided_display}'
        else:
            scalp_direction=scalp_direction_match.group(1) if scalp_direction_match else 'NO VERIFIED SIDE'
            scalp_value=f'🎯 **TWO-SIDED SNIPE METERS**\n{two_sided_display}\n{scalp_line[:180]}'
        scalp_value += '\nDirectional evidence scores are not win probabilities.'
        result.append({'title':f'{"🟢" if side=="UP" else "🔴" if side=="DOWN" else "⚪"}  ✦  {asset}  /  {tf}M  /  {side}','description':f'╭━━━━━━━━━━━━━━━━━━━━╮\n  **{asset}  ·  {tf} MIN MARKET**\n  **{("🟢 UP BIAS" if side=="UP" else "🔴 DOWN BIAS" if side=="DOWN" else "⚪ WAIT / MIXED")}**\n╰━━━━━━━━━━━━━━━━━━━━╯\n\n{body[:780]}','color':color,'fields':[{'name':'🧭  MARKET OUTLOOK · WHAT COULD HAPPEN','value':outlook_display[:1024],'inline':False},{'name':'💡  THE CALL · PLAIN ENGLISH','value':plain_reason[:1024],'inline':False},{'name':'🎯  SNIPE METER · BOTH SIDES / ENTRY','value':scalp_value[:1024],'inline':False},{'name':'💎  INITIAL CALL · HOLD METER','value':f'{color_pct_bar(hold,"🩵")} **{hold}%**\\n{hold_plan} · evidence meter, not odds','inline':False},{'name':'💎  SNIPE · HOLD METER','value':f'{snipe_hold_bar} **{snipe_hold}%**\\nIndependent fast-snipe hold evidence · not odds' if snipe_hold is not None else 'Awaiting snipe evidence','inline':False},{'name':'⚠️  INITIAL CALL · FLIP-RISK METER','value':f'{color_pct_bar(risk,"🟧")} **{risk}%**\\n{level} · initial call only','inline':False},{'name':'🟥  SNIPE · FLIP-RISK METER','value':f'{snipe_flip_bar} **{snipe_flip_risk}%**\\nIndependent fast-snipe reversal risk · not odds' if snipe_flip_risk is not None else 'Awaiting snipe flip-risk evidence','inline':False},{'name':'🟣  POLYMARKET LIVE ODDS','value':pm_value[:220],'inline':False},{'name':'🚀  LIVE SNIPE · CONTRACT MOVE','value':snipe_display[:900],'inline':False},{'name':'📈  MOMENTUM','value':f'1m **{float(m1):+.3f}%**\n3m **{float(m3):+.3f}%**\n20m range **{float(range_position):.0f}% from low**','inline':True},{'name':'🧭  RSI','value':f'**{rsi}** / 100','inline':True}],'footer':{'text':'✦ SIGNALFORGE  /  forecast ≠ certainty  /  heuristic meters  /  PAPER TRADING ONLY'}})
    return result

def position_embeds(c):
    """Return concise position cards with live return, hold and exit meters."""
    result=[]
    rows=c.execute("SELECT * FROM calls WHERE status='OPEN' ORDER BY id DESC").fetchall()
    for r in rows:
        try:
            b=book_stats(r['token_id']); bid=float(b['bid']) if b and book_stats_fresh(b) else None; entry=float(r['entry'])
            roi=(bid/entry-1)*100 if bid is not None and entry>0 else None
            feat=json.loads(r['features'] or '{}')
            aligned=int(feat.get('score',0))*(1 if r['side']=='UP' else -1)
            risk=flip_risk(feat,r['side'],float(b.get('imbalance',0)) if b else 0)
            hold=max(0,min(100,100-risk))
            if roi is not None and roi<=-5: action='FAST EXIT / PROTECT'; reason='5% contract-price stop threshold reached'
            elif roi is not None and roi>=10: action='TAKE PROFIT'; reason='Full profit target reached'
            elif int(r['partial_taken'] or 0) and bid is not None and bid<=float(r['peak_mark'] or entry)*0.96: action='TRAILING EXIT'; reason='Protecting gains after a 4% peak giveback'
            elif roi is not None and roi>=4 and not r['partial_taken']: action='SELL 50%'; reason='Partial-profit threshold reached'
            elif risk>=70 or aligned<=-2: action='EXIT RISK'; reason='Signal is turning against the position'
            else: action='HOLD'; reason='No exit trigger detected'
            if 'EXIT' in action: color,emoji=0xEF4444,'🔴'
            elif 'SELL' in action or 'PROFIT' in action: color,emoji=0xF59E0B,'🟠'
            elif action=='HOLD': color,emoji=0x14B8A6,'🩵'
            else: color,emoji=0x8794A8,'⚪'
            roi_text='—' if roi is None else f'{roi:+.2f}%'
            roi_meter=max(0,min(100,50+(roi or 0)*5))
            result.append({
                'title':f'{emoji} {action} · {r["asset"]} {r["timeframe"]}M {r["side"]}',
                'description':f'**{reason}** · PAPER',
                'color':color,
                'fields':[
                    {'name':'RETURN','value':f'**{roi_text}**\n{color_pct_bar(roi_meter,"🟦")}','inline':True},
                    {'name':'🩵 HOLD','value':f'**{hold}%**\n{color_pct_bar(hold,"🩵")}','inline':True},
                    {'name':'FLIP / EXIT RISK','value':f'**{risk}%**\n{pct_bar(risk)}','inline':False},
                    {'name':'ENTRY → BID','value':f'{entry:.3f} → {bid:.3f}' if bid is not None else f'{entry:.3f} → —','inline':True},
                    {'name':'PAPER POSITION','value':f'Invested ${float(r["entry"])*float(r["remaining_qty"] or 0):,.2f} · {float(r["remaining_qty"] or 0):,.2f} contracts','inline':False},
                    {'name':'IF SOLD NOW','value':f'Value ${float(bid or 0)*float(r["remaining_qty"] or 0):,.2f} · P/L {(float(bid or entry)-entry)*float(r["remaining_qty"] or 0)+float(r["realized_pnl"] or 0):+,.2f}' if bid is not None else 'Waiting for a fresh bid','inline':False}
                ],
                'footer':{'text':'Paper position · meters are live indicators, not guarantees'}
            })
        except Exception as e: print(f'Position embed error {r["id"]}: {type(e).__name__}: {e}')
    return result


def live_position_embed(c):
    """One continuously refreshed mark-to-market card for every open paper market."""
    rows=c.execute("SELECT * FROM calls WHERE status='OPEN' ORDER BY id DESC LIMIT 10").fetchall()
    lines=[]
    total_value=0.0
    total_unrealized=0.0
    total_realized=0.0
    for r in rows:
        entry=float(r["entry"] or 0)
        qty=float(r["remaining_qty"] or 0)
        realized=float(r["realized_pnl"] or 0)
        try:
            quote=book_stats(r["token_id"])
        except Exception as e:
            quote=None
            print(f"Live paper mark {r['id']}: {type(e).__name__}: {e}",flush=True)
        quote_is_fresh=book_stats_fresh(quote)
        bid=float(quote["bid"]) if quote_is_fresh and quote.get("bid") is not None else None
        ask=float(quote["ask"]) if quote_is_fresh and quote.get("ask") is not None else None
        mark=bid if bid is not None else float(r["last_mark"] or entry)
        value=mark*qty
        unrealized=(mark-entry)*qty
        total_value+=value
        total_unrealized+=unrealized
        total_realized+=realized
        if bid is not None:
            peak=max(float(r["peak_mark"] or entry),bid)
            c.execute("UPDATE calls SET last_mark=?,peak_mark=? WHERE id=?",(bid,peak,r["id"]))
            quote_text=f"**LIVE BID / ASK:** {bid:.3f} / {ask:.3f}" if ask is not None else f"**LIVE BID:** {bid:.3f}"
            freshness="🟢 LIVE QUOTE"
        else:
            quote_text=f"**LAST MARK:** {mark:.3f} · current quote unavailable"
            freshness="🟠 STALE / WAITING FOR QUOTE"
        roi=(mark/entry-1)*100 if entry>0 else 0.0
        market=str(r["slug"] or ("Market ID "+str(r["market_id"])))
        lines.append({
            "name":f"{r['asset']} {r['timeframe']}m · {r['side']} · {freshness}"[:256],
            "value":(
                f"**Market:** {market[:220]}\n{quote_text}\n"
                f"Entry {entry:.3f} · Contracts {qty:.4f} · Entry cost ${entry*qty:,.2f}\n"
                f"**Current value ${value:,.2f} · Unrealized {unrealized:+,.2f} USD ({roi:+.2f}%)**\n"
                f"Realized on this position {realized:+,.2f} USD · P/L if closed now {realized+unrealized:+,.2f} USD"
            )[:1024],
            "inline":False
        })
    if rows:
        c.commit()
        color=0x19C37D if total_unrealized>0 else 0xEF4444 if total_unrealized<0 else 0x8794A8
        desc=(f"**Open markets:** {len(rows)} · **Live marked value:** ${total_value:,.2f}\n"
              f"**Unrealized P/L:** {total_unrealized:+,.2f} USD · **Realized on open positions:** {total_realized:+,.2f} USD\n"
              "Values update from the latest available Polymarket contract bid; stale quotes are labeled.")
    else:
        color=0x8794A8
        desc="No open paper positions right now. New entries will appear here and update with market prices."
        lines=[{"name":"STATUS","value":"WAITING FOR A PAPER ENTRY","inline":False}]
    return {
        "title":"📈 LIVE PAPER POSITIONS · MARKET VALUE",
        "description":desc[:4096],
        "color":color,
        "fields":lines[:10],
        "footer":{"text":"Live mark-to-market simulation · paper only · quotes can be delayed or unavailable"},
        "timestamp":iso()
    }


def compact_discord_board(embeds):
    """Keep the complete multi-embed board below Discord's 6,000-char message limit."""
    def clip(value, limit):
        value=str(value or "")
        return value if len(value)<=limit else value[:max(0,limit-1)]+"…"

    compact=[]
    for original in embeds[:10]:
        embed=dict(original)
        title=str(embed.get("title",""))
        if title.startswith("SIGNALFORGE"):
            kind="summary"; budget=1000
        elif "LIVE PAPER POSITIONS" in title:
            kind="live"; budget=850
        elif "MARKET RESULT" in title:
            kind="result"; budget=250
        elif "LIVE RADAR" in title:
            kind="asset"; budget=700
        else:
            kind="other"; budget=300

        out={}
        if title:
            out["title"]=clip(title,256)
        used=len(out.get("title",""))
        desc_limits={"summary":100,"asset":65,"result":120,"live":150,"other":80}
        description=clip(embed.get("description",""),desc_limits[kind])
        if description:
            out["description"]=description
            used+=len(description)
        footer=embed.get("footer")
        footer_text=clip(footer.get("text",""),{"summary":80,"asset":45,"result":45,"live":70,"other":40}[kind]) if isinstance(footer,dict) else ""
        if footer_text:
            out["footer"]={"text":footer_text}
            used+=len(footer_text)

        fields=list(embed.get("fields",[]) or [])
        if kind=="summary":
            priorities=("DAILY PAPER GOAL","FOUR-BRAIN INITIAL ACCURACY","STREAK-FIRST","PER-CURRENCY FORECAST RECORD",
                        "ALL-CURRENCY SNIPE W/L","GLOBAL SNIPE STREAK","PER-CURRENCY SNIPE RECORD",
                        "PAPER WIN / LOSS","FORECAST RECORD","OPEN PAPER POSITIONS")
            fields.sort(key=lambda f: next((i for i,p in enumerate(priorities) if p in str(f.get("name",""))),len(priorities)))
            field_limit=6
        elif kind=="live":
            field_limit=3
        elif kind=="asset":
            asset_priorities=("⏱","SNIPE METER","PAPER W/L + STREAK","MARKET-BY-MARKET")
            fields.sort(key=lambda f: next((i for i,p in enumerate(asset_priorities) if p in str(f.get("name",""))),len(asset_priorities)))
            field_limit=3
        else:
            field_limit=1 if kind=="result" else 2

        fitted=[]
        for index,field in enumerate(fields[:field_limit]):
            name=clip(field.get("name",""),80 if kind=="summary" else 45)
            if kind=="asset":
                label=str(field.get("name",""))
                value_limit=520 if "SNIPE METER" in label else 270 if "⏱" in label else 120 if "MARKET-BY-MARKET" in label else 160
            elif kind=="live":
                value_limit=220
            elif kind=="summary":
                label=str(field.get("name",""))
                value_limit=230 if "STREAK-FIRST" in label else 180 if "DAILY PAPER GOAL" in label else 180 if any(p in label for p in ("PER-CURRENCY FORECAST RECORD","PER-CURRENCY SNIPE RECORD")) else 160 if any(p in label for p in ("PAPER WIN / LOSS","SNIPE SCORE","THREE-BRAIN ACCURACY","FOUR-BRAIN INITIAL ACCURACY")) else 120
            elif kind=="result":
                value_limit=170
            else:
                value_limit=120
            remaining=max(0,budget-used-len(name)-4)
            value=clip(field.get("value",""),min(value_limit,remaining))
            if not name or not value:
                continue
            fitted_field={"name":name,"value":value}
            if field.get("inline") is not None:
                fitted_field["inline"]=field.get("inline")
            fitted.append(fitted_field)
            used+=len(name)+len(value)
        if fitted:
            out["fields"]=fitted
        for key in ("color","timestamp"):
            if key in embed:
                out[key]=embed[key]
        compact.append(out)

    # The chosen card budgets total 5,900 characters for the current board layout.
    # Keep a final safety trim in case a future card type is added.
    total=sum(len(str(e.get("title","")))+len(str(e.get("description","")))+
              len(str(e.get("footer",{}).get("text","")))+
              sum(len(str(f.get("name","")))+len(str(f.get("value",""))) for f in e.get("fields",[]))
              for e in compact)
    while total>5900 and compact:
        target=compact[-1]
        fields=target.get("fields",[])
        if fields and fields[-1].get("value"):
            excess=total-5900
            old=fields[-1]["value"]
            fields[-1]["value"]=clip(old,max(1,len(old)-excess-2))
        elif target.get("description"):
            old=target["description"]
            target["description"]=clip(old,max(1,len(old)-(total-5900)-2))
        else:
            break
        total=sum(len(str(e.get("title","")))+len(str(e.get("description","")))+
                  len(str(e.get("footer",{}).get("text","")))+
                  sum(len(str(f.get("name","")))+len(str(f.get("value",""))) for f in e.get("fields",[]))
                  for e in compact)
    return compact


def publish_board(c, embeds):
    """Post once, then edit the same Discord message on a calm cadence."""
    last=c.execute("SELECT value FROM bot_state WHERE key='multi_dashboard_last_update'").fetchone()
    try:
        if last and time.time()-float(last["value"]) < DISCORD_BOARD_UPDATE_SECONDS:
            return
    except (TypeError,ValueError):
        pass
    webhook=verified_jarvis_calls_webhook()
    if not webhook:
        print("Multi-bot Discord board blocked by Jarvis channel routing guard.")
        return
    row=c.execute("SELECT value FROM bot_state WHERE key='multi_dashboard_message_id'").fetchone()
    message_id=str(row["value"]) if row else ""
    payload={"embeds":compact_discord_board(embeds),"allowed_mentions":{"parse":[]}}
    try:
        if message_id:
            response=S.patch(webhook.rstrip("/")+"/messages/"+message_id,json=payload,timeout=12)
            if response.status_code!=404:
                if not response.ok:
                    print(f"Discord board PATCH rejected: HTTP {response.status_code}: {response.text[:1200]}",flush=True)
                    response.raise_for_status()
                c.execute("INSERT INTO bot_state(key,value) VALUES('multi_dashboard_last_update',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(time.time()),)); c.commit()
                print("Discord multi-bot board updated successfully.",flush=True)
                return
        response=S.post(webhook+"?wait=true",json=payload,timeout=12)
        if not response.ok:
            print(f"Discord board POST rejected: HTTP {response.status_code}: {response.text[:1200]}",flush=True)
            response.raise_for_status()
        new_id=str(response.json().get("id",""))
        c.execute("INSERT INTO bot_state(key,value) VALUES('multi_dashboard_last_update',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(time.time()),)); c.commit()
        print("Discord multi-bot board posted successfully.",flush=True)
        if new_id:
            c.execute("INSERT INTO bot_state(key,value) VALUES('multi_dashboard_message_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(new_id,))
            c.commit()
    except Exception as e:
        print(f"Multi-bot Discord board update failed: {type(e).__name__}: {e}")

def record_brain_predictions(c, asset, tf, market, adjudication):
    """Persist each directional brain/majority call once per market and side."""
    market_id=str(market.get("id",""))
    if not market_id: return
    for brain in adjudication.get("brains",[]):
        vote=str(brain.get("side") or "").upper()
        name=str(brain.get("name") or "").upper()
        if name and vote in ("UP","DOWN"):
            c.execute("INSERT OR IGNORE INTO brain_vote_journal(market_id,asset,timeframe,side,brain,vote,created_at) VALUES(?,?,?,?,?,?,?)",
                      (market_id,asset,int(tf),vote,name,vote,iso()))
    for side,key in (("UP","up"),("DOWN","down")):
        side_result=adjudication.get(key,{})
        if int(side_result.get("votes",0) or 0)>=2:
            c.execute("INSERT OR IGNORE INTO brain_vote_journal(market_id,asset,timeframe,side,brain,vote,created_at) VALUES(?,?,?,?,?,?,?)",
                      (market_id,asset,int(tf),side,"MAJORITY",side,iso()))
    c.commit()


def record_initial_brain_predictions(c, asset, tf, market, adjudication):
    """Journal the four independent initial-call brains and their 3-of-4 majority."""
    market_id = str(market.get("id", ""))
    if not market_id:
        return
    for brain in adjudication.get("brains", []):
        name = "INITIAL_" + str(brain.get("name") or "").upper()
        vote = str(brain.get("side") or "").upper()
        if vote in ("UP", "DOWN"):
            seen = c.execute(
                "SELECT 1 FROM brain_vote_journal WHERE market_id=? AND asset=? AND timeframe=? AND brain=? LIMIT 1",
                (market_id, asset, int(tf), name)).fetchone()
            if not seen:
                c.execute(
                    "INSERT OR IGNORE INTO brain_vote_journal(market_id,asset,timeframe,side,brain,vote,created_at) VALUES(?,?,?,?,?,?,?)",
                    (market_id, asset, int(tf), vote, name, vote, iso()))
    majority = str(adjudication.get("side") or "").upper()
    if majority in ("UP", "DOWN"):
        seen = c.execute(
            "SELECT 1 FROM brain_vote_journal WHERE market_id=? AND asset=? AND timeframe=? AND brain='INITIAL_MAJORITY' LIMIT 1",
            (market_id, asset, int(tf))).fetchone()
        if not seen:
            c.execute(
                "INSERT OR IGNORE INTO brain_vote_journal(market_id,asset,timeframe,side,brain,vote,created_at) VALUES(?,?,?,?,?,?,?)",
                (market_id, asset, int(tf), majority, "INITIAL_MAJORITY", majority, iso()))
    c.commit()


def record_snipe_signal(c, asset, tf, market, side, entry, features=None):
    """Journal each snipe with technical and live-flow evidence."""
    market_id=str(market.get("id",""))
    if not market_id or side not in ("UP","DOWN"): return
    captured=dict(features or {})
    token=tokens(market).get(side)
    if token:
        captured["live_flow"]=live_flow_snapshot(token,seconds=10)
    captured["exchange_flow"]=exchange_snapshot(asset,seconds=10)
    captured["snipe_recorded_at"]=iso()
    c.execute(
        "INSERT OR IGNORE INTO snipe_journal(market_id,asset,timeframe,side,entry,created_at,features) VALUES(?,?,?,?,?,?,?)",
        (market_id,asset,int(tf),side,float(entry),iso(),json.dumps(captured)))
    c.commit()
def brain_accuracy_stats(c):
    """Settlement-only accuracy for each independent brain and the 2+ vote majority."""
    rows=c.execute("SELECT brain,result FROM brain_vote_journal WHERE status='RESOLVED' AND result IN ('WIN','LOSS')").fetchall()
    grouped={}
    for row in rows:
        item=grouped.setdefault(row["brain"],{"wins":0,"losses":0})
        item["wins" if row["result"]=="WIN" else "losses"]+=1
    result={}
    for name in ("ORDERFLOW","CHART","CONTRACT","MAJORITY",
                 "INITIAL_CHART","INITIAL_BINANCE","INITIAL_COINBASE","INITIAL_POLYMARKET","INITIAL_MAJORITY"):
        item=grouped.get(name,{"wins":0,"losses":0})
        n=item["wins"]+item["losses"]
        result[name]={**item,"sample":n,"accuracy":100*item["wins"]/n if n else None}
    return result


def all_snipe_stats(c):
    """Global settled snipe scoreboard and persistent all-time win streak."""
    rows=c.execute("SELECT result FROM snipe_journal WHERE status='RESOLVED' "
                   "AND result IN ('WIN','LOSS') ORDER BY resolved_at ASC,id ASC").fetchall()
    wins=sum(r["result"]=="WIN" for r in rows)
    losses=sum(r["result"]=="LOSS" for r in rows)
    current=0; best=0
    for r in rows:
        if r["result"]=="WIN":
            current+=1; best=max(best,current)
        else:
            current=0
    saved=c.execute("SELECT value FROM bot_state WHERE key='global_snipe_best_streak'").fetchone()
    best=max(best,int(saved["value"]) if saved else 0)
    c.execute("INSERT INTO bot_state(key,value) VALUES('global_snipe_best_streak',?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(best),))
    c.commit()
    n=wins+losses
    return {"wins":wins,"losses":losses,"sample":n,
            "win_rate":100*wins/n if n else None,
            "current_streak":current,"best_streak":best}


def entry_confidence(c, asset, tf, trade_type):
    """Observed recent success rate; require enough settled outcomes to calibrate."""
    if trade_type == "SCALP":
        rows=c.execute(
            "SELECT result AS outcome FROM snipe_journal WHERE asset=? AND timeframe=? "
            "AND status='RESOLVED' AND result IN ('WIN','LOSS') ORDER BY resolved_at DESC,id DESC LIMIT 30",
            (asset,int(tf))).fetchall()
    else:
        rows=c.execute(
            "SELECT outcome FROM forecast_journal WHERE asset=? AND timeframe=? "
            "AND status='RESOLVED' AND outcome IN ('WIN','LOSS') ORDER BY resolved_at DESC,market_id DESC LIMIT 30",
            (asset,int(tf))).fetchall()
    sample=len(rows)
    wins=sum(r["outcome"]=="WIN" for r in rows)
    rate=100.0*wins/sample if sample else 0.0
    if sample < MIN_CONFIDENCE_SAMPLE:
        return {"ready":False,"sample":sample,"rate":rate,
                "reason":"LEARNING CALIBRATION "+str(sample)+"/"+str(MIN_CONFIDENCE_SAMPLE)+" settled "+trade_type+" results · WAIT"}
    return {"ready":True,"sample":sample,"rate":rate,
            "reason":"LEARNED "+trade_type+" success rate "+str(round(rate,1))+"% from "+str(sample)+" settled results"}


def paper_trade_stats(c, asset=None, mode=None):
    """Settled paper-entry win/loss and streak, filtered in SQL where supported."""
    where=["status='RESOLVED'","pnl IS NOT NULL"]
    params=[]
    if asset:
        where.append("asset=?"); params.append(asset)
    base="SELECT asset,pnl,features,resolved_at,id FROM calls WHERE "+" AND ".join(where)
    mode_in_sql=False
    if mode:
        try:
            rows=c.execute(
                base+" AND UPPER(COALESCE(json_extract(features,'$.trade_mode'),'HOLD'))=? ORDER BY resolved_at ASC,id ASC",
                tuple(params+[str(mode).upper()])
            ).fetchall()
            mode_in_sql=True
        except sqlite3.OperationalError:
            rows=c.execute(base+" ORDER BY resolved_at ASC,id ASC",tuple(params)).fetchall()
    else:
        rows=c.execute(base+" ORDER BY resolved_at ASC,id ASC",tuple(params)).fetchall()
    outcomes=[]
    for row in rows:
        if mode and not mode_in_sql:
            try: features=json.loads(row["features"] or "{}")
            except Exception: features={}
            if str(features.get("trade_mode","HOLD")).upper()!=str(mode).upper():continue
        value=float(row["pnl"] or 0)
        if value>0: outcomes.append("WIN")
        elif value<0: outcomes.append("LOSS")
    wins=outcomes.count("WIN"); losses=outcomes.count("LOSS")
    current=0; best=0
    for outcome in outcomes:
        if outcome=="WIN":
            current+=1; best=max(best,current)
        else: current=0
    return {"wins":wins,"losses":losses,"sample":len(outcomes),
            "win_rate":100*wins/len(outcomes) if outcomes else None,
            "loss_rate":100*losses/len(outcomes) if outcomes else None,
            "current_streak":current,"best_streak":best}


def asset_paper_stats(c, asset, snipe=False, timeframe=None):
    """Settled outcomes and independent streak for one asset, optionally one timeframe."""
    params=[asset]
    tf_clause=""
    if timeframe is not None:
        tf_clause=" AND timeframe=?"
        params.append(int(timeframe))
    if snipe:
        rows=c.execute(
            "SELECT result AS outcome,resolved_at FROM snipe_journal "
            "WHERE asset=? AND status='RESOLVED'"+tf_clause+" ORDER BY resolved_at ASC,id ASC",tuple(params)).fetchall()
        key=f"asset_snipe_best_streak_{asset}_{timeframe if timeframe is not None else 'ALL'}"
        positive=("WIN",)
    else:
        rows=c.execute(
            "SELECT outcome,resolved_at FROM forecast_journal "
            "WHERE asset=? AND status='RESOLVED' AND outcome IN ('WIN','FLIP','LOSS')"+tf_clause+" "
            "ORDER BY resolved_at ASC,market_id ASC,timeframe ASC",tuple(params)).fetchall()
        key=f"asset_forecast_best_streak_{asset}_{timeframe if timeframe is not None else 'ALL'}"
        positive=("WIN","FLIP")
    wins=sum(r["outcome"]=="WIN" for r in rows)
    flips=sum(r["outcome"]=="FLIP" for r in rows)
    losses=sum(r["outcome"]=="LOSS" for r in rows)
    current=0; best=0
    for r in rows:
        if r["outcome"] in positive:
            current+=1; best=max(best,current)
        elif r["outcome"]=="LOSS":
            current=0
    saved=c.execute("SELECT value FROM bot_state WHERE key=?",(key,)).fetchone()
    best=max(best,int(saved["value"]) if saved else 0)
    c.execute("INSERT INTO bot_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key,str(best)))
    n=wins+flips+losses
    return {"wins":wins,"flips":flips,"losses":losses,"sample":n,
            "win_rate":100*(wins+flips)/n if n else None,
            "loss_rate":100*losses/n if n else None,
            "current_streak":current,"best_streak":best}


def per_asset_tracker_field(c, asset):
    stats=asset_paper_stats(c,asset,False)
    sn=asset_paper_stats(c,asset,True)
    rate=f"{stats['win_rate']:.1f}%" if stats["win_rate"] is not None else "—"
    loss_rate=f"{stats['loss_rate']:.1f}%" if stats["loss_rate"] is not None else "—"
    srate=f"{sn['win_rate']:.1f}%" if sn["win_rate"] is not None else "—"
    sloss=f"{sn['loss_rate']:.1f}%" if sn["loss_rate"] is not None else "—"
    paper=c.execute("SELECT COUNT(*) n,COALESCE(SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),0) wins,COALESCE(SUM(CASE WHEN pnl<0 THEN 1 ELSE 0 END),0) losses,COALESCE(SUM(pnl),0) net FROM calls WHERE asset=? AND status='RESOLVED'",(asset,)).fetchone()
    market_rollup=c.execute("SELECT market_id,slug,COALESCE(SUM(pnl),0) net FROM calls WHERE asset=? AND status='RESOLVED' GROUP BY market_id,slug ORDER BY net DESC",(asset,)).fetchall()
    best=market_rollup[0] if market_rollup else None
    worst=market_rollup[-1] if market_rollup else None
    best_label=(best["slug"] or best["market_id"])[:35] if best else "—"
    worst_label=(worst["slug"] or worst["market_id"])[:35] if worst else "—"
    market_summary=(
        f"🏆 Best market: {best_label} · {float(best['net']):+,.2f} USD\n"
        f"⚠️ Weakest market: {worst_label} · {float(worst['net']):+,.2f} USD"
    ) if best and worst else "No resolved paper markets yet."
    return (
        f"📊 **{asset} FORECAST RECORD (5m + 15m)**\n"
        f"WIN **{stats['wins']}** · FLIP **{stats['flips']}** · LOSS **{stats['losses']}** · Resolved **{stats['sample']}**\n"
        f"Correct incl. flips **{rate}** · Loss rate **{loss_rate}**\n"
        f"🔥 Current streak **{stats['current_streak']}** · 🏆 Best **{stats['best_streak']}**\n"
        f"🎯 **SNIPE** W/L **{sn['wins']}/{sn['losses']}** · Win {srate} / Loss {sloss} "
        f"(n={sn['sample']}) · Current {sn['current_streak']} / Best {sn['best_streak']}\n"
        f"💵 **PAPER W/L:** {int(paper['wins'])}/{int(paper['losses'])} · {int(paper['n'])} settled · NET **{float(paper['net']):+,.2f} USD**\n"
        f"{market_summary}"
    )




def asset_snipe_meter(windows):
    """Show an unmistakable WATCH or actual approved UP/DOWN snipe with its evidence meter."""
    lines=[]
    for tf in ("5","15"):
        item=windows.get(tf)
        if not item:
            lines.append(f"{tf}m · 👀 SNIPE WATCH · data unavailable")
            continue
        raw=str(item.get("snipe") or "")
        call_match=re.search(r"\bSCALP CALL\s+(UP|DOWN)\b",raw,re.I)
        strength_match=re.search(r"(?:SCALP|SNIPE )?(?:STRENGTH|EVIDENCE)\s*(\d+)(?:/100|%)|\b(?:strength|evidence)\s*(\d+)/100",raw,re.I)
        move_match=re.search(r"CONTRACT MOVE\s*([+-]?\d+(?:\.\d+)?)%",raw,re.I)
        strength=max(0,min(100,int(strength_match.group(1) or strength_match.group(2)))) if strength_match else 0
        bar=color_pct_bar(strength,"🎯")
        move=f" · contract {float(move_match.group(1)):+.2f}%" if move_match else ""
        if call_match:
            status=f"🎯 **SNIPE CALL: {call_match.group(1).upper()}**"
        else:
            status="👀 **SNIPE WATCH** · no entry approved"
        lines.append(f"{tf}m {status} · evidence **{strength}%** {bar}{move}")
    return "\n".join(lines)[:1024]

def per_asset_market_results(c, asset, limit=5):
    """Show gross paper winnings and losses for each settled market on this asset card."""
    rows=c.execute(
        "SELECT market_id,slug,"
        "COALESCE(SUM(CASE WHEN pnl>0 THEN pnl ELSE 0 END),0) won,"
        "COALESCE(SUM(CASE WHEN pnl<0 THEN -pnl ELSE 0 END),0) lost,"
        "COALESCE(SUM(pnl),0) net,"
        "SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END) wins,"
        "SUM(CASE WHEN pnl<0 THEN 1 ELSE 0 END) losses,"
        "MAX(resolved_at) latest "
        "FROM calls WHERE asset=? AND status='RESOLVED' "
        "GROUP BY market_id,slug ORDER BY latest DESC LIMIT ?",
        (asset,max(1,int(limit)))
    ).fetchall()
    if not rows:
        return "No resolved market P/L recorded yet."
    lines=[]
    for row in rows:
        label=(row["slug"] or row["market_id"] or "market")[:42]
        lines.append(
            f"**{label}**\n"
            f"🟢 Won ${float(row['won']):,.2f} ({int(row['wins'] or 0)} W) · "
            f"🔴 Lost ${float(row['lost']):,.2f} ({int(row['losses'] or 0)} L) · "
            f"NET {float(row['net']):+,.2f} USD"
        )
    return "\n".join(lines)[:1024]


def recent_market_result_embeds(c, limit=2):
    """Show settled paper outcomes grouped by the exact market entered."""
    rows=c.execute(
        "SELECT market_id,slug,asset,timeframe,side,result,pnl,entry,stake,resolved_at "
        "FROM calls WHERE status='RESOLVED' ORDER BY resolved_at DESC,id DESC LIMIT 24"
    ).fetchall()
    grouped={}
    for row in rows:
        key=(str(row["market_id"]),str(row["asset"]),int(row["timeframe"]),str(row["slug"] or ""))
        grouped.setdefault(key,[]).append(row)
    cards=[]
    for (market_id,asset,tf,slug),items in list(grouped.items())[:max(1,int(limit))]:
        wins=sum(float(x["pnl"] or 0)>0 for x in items)
        losses=sum(float(x["pnl"] or 0)<0 for x in items)
        net=sum(float(x["pnl"] or 0) for x in items)
        market_name=slug or ("market ID "+market_id)
        lines=[]
        for x in items[:8]:
            pnl=float(x["pnl"] or 0)
            outcome=str(x["result"] or ("WIN" if pnl>0 else "LOSS" if pnl<0 else "BREAKEVEN"))
            icon="🟢" if pnl>0 else "🔴" if pnl<0 else "⚪"
            lines.append(
                f"{icon} **{x['side']} · {outcome} · P/L {pnl:+,.2f} USD**\n"
                f"Entry {float(x['entry'] or 0):.3f} · stake {float(x['stake'] or 0):,.2f} USD · "
                f"settled {str(x['resolved_at'] or '—')[:16]}"
            )
        cards.append({
            "title":f"📋 MARKET RESULT · {asset} {tf}m",
            "description":f"**Market:** {market_name[:180]}\n**Market paper total:** {wins} W · {losses} L · **NET {net:+,.2f} USD**\n"
                         f"**Paper calls resolved under this market:**",
            "color":0x19C37D if net>0 else 0xEF4444 if net<0 else 0x8794A8,
            "fields":[{"name":"CALL RESULTS · SIDE / OUTCOME / P&L","value":"\n\n".join(lines)[:1024] or "No resolved entries yet","inline":False}],
            "footer":{"text":"Market-specific simulated trade results · paper only"}
        })
    return cards


def dashboard(c, lines):
    dashboard_total_started=time.monotonic()
    shared_learning_started=time.monotonic()
    update_shared_learning(c)
    shared_learning_elapsed=time.monotonic()-shared_learning_started
    if shared_learning_elapsed>1:print(f"DASHBOARD SHARED LEARNING · {shared_learning_elapsed:.2f}s",flush=True)
    position_prefetch_started=time.monotonic()
    open_book_rows=c.execute("SELECT token_id FROM calls WHERE status='OPEN'").fetchall()
    prefetch_book_stats([row["token_id"] for row in open_book_rows],max_workers=14)
    live_position_card=live_position_embed(c)
    position_prefetch_elapsed=time.monotonic()-position_prefetch_started
    if position_prefetch_elapsed>1:print(f"DASHBOARD OPEN-POSITION PREFETCH · {position_prefetch_elapsed:.2f}s",flush=True)
    rows=c.execute('SELECT score FROM observations ORDER BY id DESC LIMIT 24').fetchall()
    wins_rows=c.execute("SELECT pnl FROM calls WHERE status='RESOLVED' AND pnl IS NOT NULL ORDER BY id DESC LIMIT 50").fetchall()
    paper_outcomes=["WIN" if float(x["pnl"])>0 else "LOSS" for x in wins_rows if float(x["pnl"])!=0]
    wins=paper_outcomes.count("WIN"); losses=paper_outcomes.count("LOSS"); n=len(paper_outcomes)
    pnl=sum(float(x["pnl"]) for x in wins_rows)
    opens=c.execute('SELECT COUNT(*) n FROM calls WHERE status=\'OPEN\'').fetchone()['n']
    snipe_stats=all_snipe_stats(c)
    paper_all=paper_trade_stats(c)
    paper_scalp=paper_trade_stats(c,mode="SCALP")
    paper_hold=paper_trade_stats(c,mode="HOLD")
    paper_all_rate=(f"{paper_all['win_rate']:.1f}%" if paper_all["win_rate"] is not None else "—")
    top_assets=select_top_assets(lines)
    display_lines=[raw for raw in lines if line_asset(raw) in top_assets]
    desc='\n'.join(display_lines)[:2500] or 'No matching active markets found.'
    scores=[max(-5,min(5,int(r['score']))) for r in reversed(rows)]
    bars='▁▂▃▄▅▆▇█'; spark=''.join(bars[round((s+5)/10*7)] for s in scores) or 'No signal history yet'
    site_data_started=time.monotonic()
    write_site_data(c,display_lines)
    site_data_elapsed=time.monotonic()-site_data_started
    if site_data_elapsed>1:print(f"DASHBOARD SITE DATA · {site_data_elapsed:.2f}s",flush=True)
    print('\n=== PAPER SCANNER SIGNALS ===',flush=True); print(desc,flush=True); print(f'Signal trend (-5 to +5): {spark}',flush=True); print('=== END PAPER SCANNER SIGNALS ===\n',flush=True)
    frows=c.execute("SELECT outcome FROM forecast_journal WHERE status='RESOLVED' ORDER BY resolved_at ASC").fetchall()
    fw=sum(x["outcome"]=="WIN" for x in frows)
    ff=sum(x["outcome"]=="FLIP" for x in frows)
    fl=sum(x["outcome"]=="LOSS" for x in frows)
    forecast_n=fw+ff+fl
    forecast_correct_rate=100*(fw+ff)/forecast_n if forecast_n else None
    forecast_loss_rate=100*fl/forecast_n if forecast_n else None
    current_streak=0; best_streak=0
    for item in frows:
        if item["outcome"] in ("WIN","FLIP"):
            current_streak+=1; best_streak=max(best_streak,current_streak)
        else:
            current_streak=0
    # Persist the all-time record so it survives restarts and remains visible.
    saved=c.execute("SELECT value FROM bot_state WHERE key='forecast_win_streak_record'").fetchone()
    best_streak=max(best_streak,int(saved["value"]) if saved else 0)
    c.execute("INSERT INTO bot_state(key,value) VALUES('forecast_win_streak_record',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(best_streak),))
    c.commit()
    portfolio=portfolio_metrics(c)
    daily_target=200.0
    daily_pnl=daily_paper_pnl(c)
    daily_progress=max(0.0,min(100.0,daily_pnl/daily_target*100))
    daily_status=("TARGET HIT" if daily_pnl>=daily_target else f"${daily_target-daily_pnl:,.2f} to target")
    daily_target_field={'name':'🎯 DAILY PAPER GOAL · $200','value':(
        f"Today P/L **{daily_pnl:+,.2f} USD** · {daily_progress:.0f}% {color_pct_bar(daily_progress,'🟩')}\n"
        f"{daily_status} · performance target only; never forces trades")[:1024],'inline':False}
    portfolio_field={'name':'💵 PAPER ACCOUNT · $100K → $1M GOAL','value':f"Start ${portfolio['starting']:,.0f} · Goal ${portfolio['goal']:,.0f}\nCash ${portfolio['cash']:,.2f} · Invested ${portfolio['invested']:,.2f}\nEquity ${portfolio['equity']:,.2f} · Total P/L {portfolio['total_pnl']:+,.2f}\nRealized {portfolio['realized_pnl']:+,.2f} · Unrealized {portfolio['unrealized_pnl']:+,.2f}\nGoal progress {portfolio['goal_progress']:.2f}%",'inline':False}
    recent_rows=c.execute("SELECT event,asset,side,amount,realized_pnl FROM paper_ledger ORDER BY id DESC LIMIT 5").fetchall()
    recent_text="\n".join(f"{x['event']} · {x['asset']} {x['side']} · cash {x['amount']:+,.2f} · P/L {x['realized_pnl']:+,.2f}" for x in recent_rows) or "No paper transactions recorded yet."
    ledger_field={'name':'🧾 RECENT PAPER CASH MOVES','value':recent_text[:1024],'inline':False}
    asset_snipe_lines=[]
    for asset_name in TOP_ASSETS:
        ast=asset_paper_stats(c,asset_name,True)
        asset_snipe_lines.append(f"{asset_name} {ast['wins']}W/{ast['losses']}L · {ast['current_streak']}/{ast['best_streak']}")
    c.commit()
    streak_lines=[]
    currency_forecast_lines=[]
    for asset_name in TOP_ASSETS:
        forecast_asset=asset_paper_stats(c,asset_name,False)
        trade_asset=paper_trade_stats(c,asset=asset_name)
        f_rate=(f"{forecast_asset['win_rate']:.1f}%" if forecast_asset["win_rate"] is not None else "—")
        f_loss=(f"{forecast_asset['loss_rate']:.1f}%" if forecast_asset["loss_rate"] is not None else "—")
        p_rate=(f"{trade_asset['win_rate']:.1f}%" if trade_asset["win_rate"] is not None else "—")
        streak_lines.append(
            f"{asset_name}: FORECAST {forecast_asset['wins']}W/{forecast_asset['flips']}F/{forecast_asset['losses']}L · "
            f"correct {f_rate} / loss {f_loss} / PAPER {trade_asset['wins']}W/{trade_asset['losses']}L · "
            f"streak {forecast_asset['current_streak']}/{forecast_asset['best_streak']}"
        )
        currency_forecast_lines.append(
            f"{asset_name} {forecast_asset['wins']}/{forecast_asset['flips']}/{forecast_asset['losses']} · "
            f"P {trade_asset['wins']}/{trade_asset['losses']}"
        )
    brain_stats_started=time.monotonic()
    brain_stats=brain_accuracy_stats(c)
    brain_stats_elapsed=time.monotonic()-brain_stats_started
    if brain_stats_elapsed>1:print(f"DASHBOARD BRAIN STATS · {brain_stats_elapsed:.2f}s",flush=True)
    brain_lines=[]
    for brain_name in ("INITIAL_CHART","INITIAL_BINANCE","INITIAL_COINBASE","INITIAL_POLYMARKET","INITIAL_MAJORITY",
                       "ORDERFLOW","CHART","CONTRACT","MAJORITY"):
        item=brain_stats[brain_name]
        accuracy=f"{item['accuracy']:.1f}%" if item["accuracy"] is not None else "warming up"
        brain_lines.append(f"{brain_name} {item['wins']}W/{item['losses']}L · {accuracy} · n={item['sample']}")
    brain_summary=" · ".join(
        f"{name.removeprefix('INITIAL_')} {brain_stats[name]['wins']}W/{brain_stats[name]['losses']}L "
        +(f"{brain_stats[name]['accuracy']:.1f}%" if brain_stats[name]["accuracy"] is not None else "warming up")
        for name in ("INITIAL_CHART","INITIAL_BINANCE","INITIAL_COINBASE","INITIAL_POLYMARKET","INITIAL_MAJORITY"))
    brain_field={"name":"🧠 FOUR-BRAIN INITIAL ACCURACY · SETTLED","value":brain_summary[:220],"inline":False}
    currency_forecast_field={"name":"📈 PER-CURRENCY FORECAST W/F/L · PAPER W/L","value":" · ".join(currency_forecast_lines)[:180],"inline":False}
    forecast_correct_text=f"{forecast_correct_rate:.1f}%" if forecast_correct_rate is not None else "—"
    forecast_loss_text=f"{forecast_loss_rate:.1f}%" if forecast_loss_rate is not None else "—"
    streak_field={"name":"🔥 STREAK-FIRST · CROSS-CURRENCY","value":(
        f"GLOBAL FORECAST {fw}W/{ff}F/{fl}L · correct {forecast_correct_text} · loss {forecast_loss_text}\n"
        f"GLOBAL PAPER {paper_all['wins']}W/{paper_all['losses']}L · {paper_all_rate} win · current {paper_all['current_streak']} / best {paper_all['best_streak']}\n"
        f"SCALP {paper_scalp['wins']}W/{paper_scalp['losses']}L · HOLD {paper_hold['wins']}W/{paper_hold['losses']}L")[:1024],"inline":False}
    summary={'title':'SIGNALFORGE · PAPER TRADING DESK','description':'**MARKET SCAN COMPLETE**\nMulti-crypto · courtroom review · 5m / 15m\nNo real orders are placed.','color':0x4bd9ff,'fields':[brain_field,daily_target_field,streak_field,currency_forecast_field,{'name':'PAPER WIN / LOSS','value':f'**{wins} WINS · {losses} LOSSES**\nWin rate {100*wins/n:.1f}% · loss rate {100*losses/n:.1f}%' if n else 'Collecting resolved calls','inline':True},{'name':'🎯 ALL-CURRENCY SNIPE W/L','value':f'**{snipe_stats["wins"]} WINS · {snipe_stats["losses"]} LOSSES** · {snipe_stats["win_rate"]:.1f}% win rate' if snipe_stats['sample'] else 'No settled snipes yet','inline':True},{'name':'🔥 GLOBAL SNIPE STREAK','value':f'**{snipe_stats["current_streak"]}** current · **{snipe_stats["best_streak"]}** best','inline':True},{'name':'🪙 PER-CURRENCY SNIPE RECORD','value':'\n'.join(asset_snipe_lines)[:1024],'inline':False},{'name':'📈 FORECAST RECORD','value':f'**{fw} W · {ff} FLIP · {fl} L** · correct {forecast_correct_rate:.1f}% · loss {forecast_loss_rate:.1f}% · streak {current_streak} · best {best_streak}' if forecast_n else 'No settled forecasts yet','inline':False},{'name':'OPEN PAPER POSITIONS','value':str(opens),'inline':True}],'footer':{'text':'UP/DOWN forecast scored at market settlement · FLIP = correct after direction changed · PAPER ONLY'},'timestamp':iso()}
    cards=market_embeds(display_lines)
    position_cards_started=time.monotonic()
    position_rows=c.execute("SELECT token_id FROM calls WHERE status='OPEN'").fetchall()
    prefetch_book_stats([row["token_id"] for row in position_rows],max_workers=14)
    positions=position_embeds(c)
    position_cards_elapsed=time.monotonic()-position_cards_started
    if position_cards_elapsed>1:print(f"DASHBOARD POSITION CARDS · {position_cards_elapsed:.2f}s",flush=True)
    # One editable message per multi-bot channel: summary, organized crypto radar, and positions.
    # Seven concise coin cards, refreshed with the latest scan values.
    import re
    by_asset={}
    for card in cards:
        title=card.get('title','')
        # Accept both the original card title and the newer premium title.
        # PR #7 decorates titles as: 🟢 ✦ BTC / 5M / UP; the old parser
        # silently rejected every card, leaving only the WAITING fallback.
        clean_title=re.sub(r'^[🟢🔴⚪🟠]\s*✦\s*','',title).strip()
        mt=re.match(r'([A-Z0-9]{2,12})\s*(?:·\s*(5|15)\s*MIN\s*·\s*|/\s*(5|15)M\s*/\s*)(.+)$',clean_title)
        if not mt: continue
        asset=mt.group(1); tf=mt.group(2) or mt.group(3); side_text=mt.group(4).strip()
        side=side_text if side_text in ('UP','DOWN','WAIT') else 'WAIT'
        missing='NO VERIFIED MARKET' in side_text
        fields=card.get('fields',[])
        get_field=lambda label: next((x.get('value','') for x in fields if label in x.get('name','')),'')
        odds_source=get_field('POLYMARKET LIVE ODDS')
        odds_match=re.search(r'buy-side implied\s*([0-9]+(?:\.[0-9]+)?)%',odds_source,re.I)
        if not odds_match:
            odds_match=re.search(r'(\d+(?:\.\d+)?)%',odds_source)
        odds=int(round(float(odds_match.group(1)))) if odds_match else None
        hold_source=get_field('HOLD METER')
        flip_source=get_field('FLIP-RISK METER')
        hm=re.search(r'\*\*(\d+(?:\.\d+)?)%\*\*',hold_source)
        fm=re.search(r'\*\*(\d+(?:\.\d+)?)%\*\*',flip_source)
        snipe_setup=get_field('🎯  SNIPE METER · BOTH SIDES / ENTRY')
        contract_move=get_field('LIVE SNIPE · CONTRACT MOVE')
        snipe_text=snipe_setup or 'SNIPE WATCH · no entry approved'
        if contract_move:
            snipe_text += '\n' + contract_move
        by_asset.setdefault(asset,{})[tf]={
            'side':side,'missing':missing,'odds':odds,
            'hold':int(float(hm.group(1))) if hm else None,
            'flip':int(float(fm.group(1))) if fm else None,
            'snipe':snipe_text,
        }
    asset_embeds=[]
    for asset in TOP_ASSETS:
        windows=by_asset.get(asset,{})
        if not windows: continue
        primary=windows.get('5',windows.get('15',{}))
        side=primary.get('side','WAIT'); risk=primary.get('flip') or 0
        if primary.get('missing'): color,emoji=0x8794a8,'⚪'
        elif risk>=70: color,emoji=0xF59E0B,'🟠'
        elif side=='UP': color,emoji=0x19C37D,'🟢'
        elif side=='DOWN': color,emoji=0xEF4444,'🔴'
        else: color,emoji=0x8794A8,'⚪'
        desc=[]; card_fields=[]
        for tf in ('5','15'):
            item=windows.get(tf)
            if not item:
                desc.append(f'{tf}M ⏳'); continue
            sig='🟠' if (item.get('flip') or 0)>=70 else '🟢' if item['side']=='UP' else '🔴' if item['side']=='DOWN' else '⚪'
            desc.append(f'{tf}M {sig} **{item["side"]}**')
            if item['missing']:
                value='⚪ NO VERIFIED MARKET'
            else:
                odds=item['odds']; h=item['hold']; f=item['flip']
                oddsline=f'🟩 **{odds}% CONTRACT PRICE** {color_pct_bar(odds,"🟩")}' if odds is not None else '🟩 **CONTRACT PRICE —**'
                holdline=f'🩵 **HOLD METER {h}%** {color_pct_bar(h,"🩵")}' if h is not None else '🩵 **HOLD METER —**'
                flip_icon='🔴' if f is not None and f>=70 else '🟠' if f is not None and f>=45 else '🟢'
                flipline=f'{flip_icon} **FLIP RISK {f}%** {color_pct_bar(f,flip_icon)}' if f is not None else '🟠 **FLIP RISK —**'
                value=f'{sig} **{item["side"]}** · MKT {oddsline}\n{holdline}\n{flipline}'
            snipe_text=str(item.get('snipe') or '')
            call_match=re.search(r'\bSCALP CALL\s+(UP|DOWN)\b',snipe_text,re.I)
            direction_match=re.search(r'SNIPE DIRECTION:\s*(UP|DOWN)',snipe_text,re.I)
            strength_match=re.search(r'(?:SCALP|SNIPE )?(?:STRENGTH|EVIDENCE)\s*(\d+)(?:/100|%)|\b(?:strength|evidence)\s*(\d+)/100',snipe_text,re.I)
            strength=int(strength_match.group(1) or strength_match.group(2)) if strength_match else 0
            move_match=re.search(r'CONTRACT MOVE\s*([+-]?\d+(?:\.\d+)?)%',snipe_text,re.I)
            move_text=f' · contract {float(move_match.group(1)):+.2f}%' if move_match else ''
            status_match=re.search(r'\b(CONFIRMED|RISKY|NO SNIPE|WATCH|BLOCKED)\b',snipe_text,re.I)
            snipe_status=status_match.group(1).upper() if status_match else "WATCH"
            entry_match=re.search(r'\bask\s+([0-9]+(?:\.[0-9]+)?)',snipe_text,re.I)
            if call_match or (direction_match and "CONFIRMED" in snipe_status):
                snipe_side=(call_match.group(1).upper() if call_match else direction_match.group(1).upper())
                entry_text=f' · ask {float(entry_match.group(1)):.3f}' if entry_match else ''
                call_kind="SCALP" if call_match else "SNIPE"
                snipe_bar=color_pct_bar(strength,'🎯')
                snipe_label=f'🎯 **{call_kind} {snipe_side}** · **{snipe_status}**{entry_text} · **EVIDENCE {strength}/100** {snipe_bar}'
            else:
                bias=(direction_match.group(1).upper() if direction_match else item.get("side","WAIT"))
                snipe_label=f'👀 **SNIPE WATCH · {bias} BIAS** · **EVIDENCE {strength}/100** {color_pct_bar(strength,"🎯")} · WAIT FOR CONFIRMATION'
            two_sided_lines=snipe_text.splitlines()
            up_index=next((i for i,line in enumerate(two_sided_lines)
                           if "SNIPE DIRECTION: UP" in line or re.search(r"🟩\s*UP SNIPE",line)),None)
            down_index=next((i for i,line in enumerate(two_sided_lines)
                             if "SNIPE DIRECTION: DOWN" in line or re.search(r"🟥\s*DOWN SNIPE",line)),None)
            if up_index is not None or down_index is not None:
                compact_reviews=[]
                for index in (up_index,down_index):
                    if index is not None:
                        compact_reviews.append(two_sided_lines[index])
                snipe_label="🎯 TWO-SIDED SNIPE REVIEW · LIVE\n"+"\n".join(compact_reviews)
            if not item.get('missing') and item.get('side') in ('UP','DOWN'):
                # Show actual paper entry when open; otherwise clearly label the sizing idea.
                total_cap=float(portfolio["starting"])*PAPER_TOTAL_EXPOSURE_FRACTION
                exposure_left=max(0.0,total_cap-float(portfolio["invested"]))
                paper_size=max(0.0,min(float(portfolio["equity"])*PAPER_POSITION_FRACTION,float(portfolio["cash"]),exposure_left))
                open_call=c.execute(
                    "SELECT stake,entry,remaining_qty,token_id,partial_taken,realized_pnl,side,features FROM calls "
                    "WHERE asset=? AND timeframe=? AND status='OPEN' "
                    "ORDER BY id DESC LIMIT 1",
                    (asset,int(tf))
                ).fetchone()
                position_line="🟡 BUY / SELL: WAIT · no open paper position"
                if open_call:
                    actual_stake=float(open_call["stake"] or 0)
                    remaining_cost=float(open_call["entry"] or 0)*float(open_call["remaining_qty"] or 0)
                    plan_base=max(0.0,remaining_cost)
                    amount_line=(f"🧾 PAPER IN: ${actual_stake:,.0f} · LEFT ${remaining_cost:,.0f}")
                    position_side=str(open_call["side"])
                    live_quote=book_stats(open_call["token_id"])
                    if live_quote:
                        live_bid=float(live_quote["bid"]); live_ask=float(live_quote["ask"])
                        live_entry=float(open_call["entry"] or 0)
                        live_roi=(live_bid/live_entry-1)*100 if live_entry>0 else 0.0
                        try: position_features=json.loads(open_call["features"] or "{}")
                        except Exception: position_features={}
                        position_risk=flip_risk(position_features,position_side,float(live_quote.get("imbalance",0)))
                        position_hold=max(0,min(100,100-position_risk))
                        if live_roi<=-5 or position_risk>=70:
                            buy_sell=f"🔴 SELL / EXIT {position_side}"
                        elif live_roi>=10:
                            buy_sell=f"🟢 SELL / TAKE PROFIT {position_side}"
                        elif live_roi>=4 and not int(open_call["partial_taken"] or 0):
                            buy_sell=f"🟠 SELL 50% {position_side}"
                        else:
                            buy_sell=f"🩵 HOLD {position_side}"
                        position_line=(f"**{buy_sell}** · BUY {position_side} originally\n"
                                       f"Contract bid/ask {live_bid:.3f}/{live_ask:.3f} · entry {live_entry:.3f}\n"
                                       f"Contract P&L {live_roi:+.2f}% · HOLD {position_hold}% · EXIT risk {position_risk}%")
                    else:
                        position_line=f"🟠 HOLD / SELL {position_side} · live contract quote unavailable"
                else:
                    plan_base=paper_size
                    amount_line=(f"🧾 SIZE IDEA ${paper_size:,.0f} · not entered\n"
                                 f"🛡️ CAP ${total_cap:,.0f} · open ${float(portfolio['invested']):,.0f} · left ${exposure_left:,.0f}")
                risk_usd=plan_base*0.05
                target_usd=plan_base*0.10
                partial_usd=plan_base*0.04
                forecast_stats=asset_paper_stats(c,asset,False)
                forecast_rate=f"{forecast_stats['win_rate']:.1f}%" if forecast_stats['win_rate'] is not None else '—'
                rateline=(f"📈 FORECAST {forecast_stats['wins']}W/{forecast_stats['flips']}F/{forecast_stats['losses']}L · {forecast_rate}")
                sn=asset_paper_stats(c,asset,True)
                sn_rate=f"{sn['win_rate']:.1f}%" if sn['win_rate'] is not None else '—'
                snipe_record=(f"📊 SNIPE {sn['wins']}W/{sn['losses']}L · {sn_rate} · streak {sn['current_streak']} (best {sn['best_streak']})")
                # Keep each timeframe column scannable: forecast, call, meters,
                # paper sizing and a concise contract-based risk plan.
                value=(f'📍 **FORECAST: {item["side"]}** · {oddsline}\n'
                       f'{holdline}\n{flipline}\n{rateline}\n'
                       f'{snipe_label}\n{snipe_record}\n{position_line}\n{amount_line}\n'
                       f'PLAN +4% / +10% / -5% · +${partial_usd:,.0f} / +${target_usd:,.0f} / -${risk_usd:,.0f}\n'
                       f'{tf}m · exit at target, stop or reversal')
            else:
                value=f'{value}\n{snipe_label}\n🧾 No paper entry · wait for verified market and confirmed setup'
            card_fields.append({'name':f'⏱ {tf}M','value':value[:700],'inline':True})
        # Paper P/L remains in the ledger/history; it is not featured on the snipe board.
        asset_embeds.append({
            'title':f'{emoji} {asset} · LIVE RADAR',
            'description':'  |  '.join(desc)+' · LIVE',
            'color':color,'fields':card_fields,
            'footer':{'text':'Market % = contract price · hold/flip = indicator meters'},
            'timestamp':iso()
        })
    if not asset_embeds:
        asset_embeds=[{'title':'⚪ CRYPTO RADAR · WAITING','description':'No verified markets this scan.','color':0x8794a8}]
    discord_publish_started=time.monotonic()
    publish_board(c,[summary]+asset_embeds[:7])
    discord_publish_elapsed=time.monotonic()-discord_publish_started
    if discord_publish_elapsed>1:print(f"DASHBOARD DISCORD UPDATE · {discord_publish_elapsed:.2f}s",flush=True)
    dashboard_total_elapsed=time.monotonic()-dashboard_total_started
    if dashboard_total_elapsed>3:print(f"DASHBOARD INTERNAL TOTAL · {dashboard_total_elapsed:.2f}s",flush=True)
def cycle(c):
    global _ASSET_CYCLE
    register_exchange_assets(TOP_ASSETS)
    register_coinbase_assets(TOP_ASSETS)
    resolution_started=time.monotonic()
    resolve_calls(c)
    resolution_elapsed=time.monotonic()-resolution_started
    if resolution_elapsed>3:print(f"SETTLEMENT CHECKS · {resolution_elapsed:.2f}s",flush=True)
    lines=[]
    # Fetch independent inputs concurrently. The previous serial pass could
    # spend seconds per upstream request and starve later assets/timeframes.
    selected=list(TOP_ASSETS)
    _ASSET_CYCLE+=1
    candidate_pool=[]
    from concurrent.futures import ThreadPoolExecutor, as_completed
    prefetched={"candles":{},"peers":{},"markets":{}}
    jobs={}
    market_inputs_started=time.monotonic()
    with ThreadPoolExecutor(max_workers=8,thread_name_prefix="market-prefetch") as pool:
        for asset in selected:
            jobs[pool.submit(reference_candles,asset)]=("candles",asset)
            for tf in TIMEFRAMES[asset]:
                jobs[pool.submit(jarvis_peer_context,asset,tf)]=("peers",(asset,tf))
                jobs[pool.submit(discover,asset,tf)]=("markets",(asset,tf))
        for future in as_completed(jobs):
            kind,key=jobs[future]
            try:
                prefetched[kind][key]=future.result()
            except Exception as exc:
                prefetched[kind][key]=exc
    market_inputs_elapsed=time.monotonic()-market_inputs_started
    if market_inputs_elapsed>3:print(f"MARKET INPUT PREFETCH · {market_inputs_elapsed:.2f}s",flush=True)
    # Warm all verified UP/DOWN books in one concurrent batch instead of
    # serially pausing once per asset. Stale REST snapshots are never entry-grade.
    all_book_tokens=[]
    for market_obj in prefetched["markets"].values():
        if isinstance(market_obj,dict):
            all_book_tokens.extend(tokens(market_obj).values())
    open_book_rows=c.execute("SELECT token_id FROM calls WHERE status='OPEN'").fetchall()
    all_book_tokens.extend(row["token_id"] for row in open_book_rows)
    all_book_tokens=list(dict.fromkeys(str(x) for x in all_book_tokens if x))
    book_prefetch_started=time.monotonic()
    if all_book_tokens:
        register_live_tokens(all_book_tokens)
        prefetch_book_stats(all_book_tokens,max_workers=14)
    book_prefetch_elapsed=time.monotonic()-book_prefetch_started
    if book_prefetch_elapsed>3:print(f"ORDER BOOK PREFETCH · {len(all_book_tokens)} tokens · {book_prefetch_elapsed:.2f}s",flush=True)
    asset_scan_started=time.monotonic()
    for asset in selected:
        tfs=TIMEFRAMES[asset]
        try:
            candles=prefetched["candles"].get(asset)
            if isinstance(candles,Exception): raise candles
            if not candles: raise RuntimeError("reference candles unavailable")
            peer_by_timeframe={tf:prefetched["peers"].get((asset,tf),{}) for tf in tfs}
            for tf,peer in peer_by_timeframe.items():
                if isinstance(peer,Exception): peer_by_timeframe[tf]={}
            tech_by_timeframe={tf:indicators(candles,tf,peer_by_timeframe[tf]) for tf in tfs}
        except Exception as e:
            msg=f"**{asset}** · FEED ERROR · {type(e).__name__}: {str(e)[:100]}"; print(msg); lines.append(msg); continue
        # Market-wide feeds are shared by both horizons for the same asset.
        # Read each live snapshot once per asset per cycle instead of repeating
        # the same websocket aggregation for 5m and 15m.
        exchange_cycle=exchange_snapshot(asset,seconds=5)
        coinbase_cycle=coinbase_snapshot(asset,seconds=10)
        for tf in tfs:
            market_analysis_started=time.monotonic()
            tech=tech_by_timeframe[tf]
            manage_open_calls(c,asset,tech,timeframe=tf,peer_context=peer_by_timeframe[tf])
            try:
                m=prefetched["markets"].get((asset,tf))
                if isinstance(m,Exception): raise m
                if not m:
                    lines.append(f"**{asset} {tf}m** · MARKET NOT FOUND · no call"); continue
                register_live_tokens(list(tokens(m).values()))
                save_observation(c,asset,tf,m,tech)
                exchange=exchange_cycle
                coinbase=coinbase_cycle
                adaptive_side,adaptive_reason,adaptive_immediate=adaptive_forecast_side(c,m.get("id"),tf,tech,exchange)
                two_sided=evaluate_two_sided_snipes(c,asset,tf,m,tech,exchange=exchange,coinbase=coinbase)
                initial_call=adjudicate_initial_call(tech,exchange,two_sided)
                record_initial_brain_predictions(c,asset,tf,m,initial_call)
                candidate_side=initial_call.get("side") or "WAIT"
                flip_reason=initial_call.get("label","NO FOUR-BRAIN MAJORITY")
                if tech.get("peer_conflict") and max(int(tech.get("up_votes",0) or 0),int(tech.get("down_votes",0) or 0))<4:
                    candidate_side="WAIT"
                    flip_reason="JARVIS PEER DISAGREEMENT · chart plurality not strong enough to overrule the other bot"
                # Keep the settlement forecast separate from short-window trades.
                # If the independent four-brain adjudicator has no valid direction,
                # do not manufacture a call from a chart plurality or price-drift tie.
                provisional_chart_call=False
                tech_side=str(tech.get("side","WAIT")).upper()
                chart_votes=int((tech.get("up_votes",0) if tech_side=="UP" else tech.get("down_votes",0)) or 0)
                initial_standpoint=("MIXED" if tech.get("peer_conflict") else
                                    tech_side if tech_side in ("UP","DOWN") else "NEUTRAL")
                initial_standpoint_reason=(
                    f"chart lean {tech_side} · {chart_votes}/5 chart votes; 3-of-4 confirmation remains separate"
                    if initial_standpoint in ("UP","DOWN") else
                    "peer sources conflict" if initial_standpoint=="MIXED" else
                    "no clean directional chart edge yet"
                )
                # A fresh, multi-source adaptive reversal takes priority over the
                # initial snapshot so the forecast can correct itself immediately.
                if adaptive_immediate and adaptive_side in ("UP","DOWN") and adaptive_side!=candidate_side:
                    previous_candidate=candidate_side
                    candidate_side=adaptive_side
                    provisional_chart_call=False
                    flip_reason=f"FAST REVERSAL TO {adaptive_side} · {adaptive_reason}"
                if adaptive_reason and not adaptive_immediate:
                    flip_reason += " · adaptive context: " + str(adaptive_reason)
                flip_immediate=bool(adaptive_immediate and adaptive_side==candidate_side)
                forecast_features=dict(tech)
                forecast_features["exchange_flow"]=exchange
                forecast_features["coinbase_orderflow"]=coinbase
                forecast_features["chart_source"]="Binance 1m candles · locally computed EMA9/21/50, RSI, MACD, momentum, volume ratio and range position"
                forecast_features["four_brain_initial_call"]=initial_call
                forecast_features["adaptive_forecast"]={"candidate":adaptive_side,"reason":adaptive_reason}
                forecast_side,forecast_note=record_forecast(
                    c,m,asset,tf,candidate_side,forecast_features,
                    flip_reason=flip_reason,immediate=flip_immediate)
                decision_tech=dict(tech)
                if forecast_side not in ("UP","DOWN"):
                    decision_tech["side"]="WAIT"
                    decision_tech["score"]=0
                    decision_tech["initial_call_wait"]=initial_call.get("label","NO FOUR-BRAIN MAJORITY")
                elif tech.get("side") in ("UP","DOWN") and forecast_side!=tech["side"]:
                    decision_tech["side"]=forecast_side
                    decision_tech["score"]=-int(tech.get("score",0))
                    decision_tech["up_votes"],decision_tech["down_votes"]=tech.get("down_votes",0),tech.get("up_votes",0)
                    decision_tech["adaptive_flip"]=forecast_note
                jarvis_publish({
                    "bot":"multi","asset":asset,"timeframe":tf,"event_type":"market_snapshot",
                    "side":forecast_side if forecast_side in ("UP","DOWN") else candidate_side,
                    "initial_side":candidate_side if candidate_side in ("UP","DOWN") else "WAIT",
                    "score":tech.get("score",0),"market_score":tech.get("peer_score",0),
                    "flip_risk":flip_risk(decision_tech,forecast_side,float(exchange.get("imbalance",0) or 0)) if forecast_side in ("UP","DOWN") else 50,
                    "features":{"rsi":tech.get("rsi"),"move1":tech.get("move1"),
                        "move3":tech.get("mid_move_pct",tech.get("move3")),
                        "horizon_move_pct":tech.get("horizon_move_pct"),
                        "market_score":tech.get("peer_score",0),"combined_score":tech.get("score",0),
                        "binance_net_flow_pct":exchange.get("net_flow_pct"),
                        "binance_imbalance":exchange.get("imbalance"),
                        "coinbase_net_flow_pct":coinbase.get("net_flow_pct"),
                        "coinbase_imbalance":coinbase.get("imbalance"),
                        "volatility_regime":exchange.get("volatility_regime"),
                        "source_freshness":"checked",
                        "discord_channel":"btc-bot",
                        "discord_summary":(
                            f"Multi-asset BTC bot {asset} {tf}m market update: "
                            f"{forecast_side if forecast_side in ('UP','DOWN') else 'WAIT'}; "
                            f"chart score {tech.get('score',0)}; RSI {tech.get('rsi')}; "
                            f"flow imbalance {exchange.get('imbalance')}; "
                            f"flip risk {flip_risk(decision_tech,forecast_side,float(exchange.get('imbalance',0) or 0)) if forecast_side in ('UP','DOWN') else 50}. "
                            "Market evidence; verify against live venues."
                        )}
                })
                preliminary,action=preliminary_candidate(asset,tf,m,decision_tech,two_sided)
                # Attach the currently managed paper position to its own asset/timeframe
                # card so the member dashboard never has to guess entry, target or stop.
                position_row=c.execute(
                    "SELECT * FROM calls WHERE market_id=? AND asset=? AND timeframe=? AND status='OPEN' ORDER BY id DESC LIMIT 1",
                    (str(m.get("id","")),asset,tf)
                ).fetchone()
                position_view={"position_open":False}
                if position_row:
                    try:
                        position_features=json.loads(position_row["features"] or "{}")
                    except Exception:
                        position_features={}
                    position_entry=float(position_row["entry"] or 0)
                    position_mode=str(position_features.get("trade_mode","HOLD")).upper()
                    position_target,position_stop=normalize_trade_controls(
                        position_mode,
                        position_features.get("trade_target_roi",SCALP_MIN_TARGET_ROI if position_mode=="SCALP" else TARGET_PROFIT_ROI),
                        position_features.get("trade_stop_roi",SCALP_STOP_ROI if position_mode=="SCALP" else STOP_ROI),
                    )
                    position_book=book_stats(position_row["token_id"])
                    position_bid=float(position_book["bid"]) if position_book and position_book.get("bid") is not None else None
                    position_roi=((position_bid/position_entry)-1)*100 if position_bid is not None and position_entry>0 else None
                    position_peak=float(position_row["peak_mark"] or position_entry)
                    position_view={
                        "position_open":True,"entry_price":position_entry,
                        "take_profit_price":min(0.99,position_entry*(1+position_target)),
                        "stop_loss_price":max(0.01,position_entry*(1+position_stop)),
                        "position_roi_pct":round(position_roi,2) if position_roi is not None else None,
                        "position_peak_roi_pct":round((position_peak/position_entry-1)*100,2) if position_entry>0 else None,
                        "position_trade_mode":position_mode,
                        "position_target_roi_pct":round(position_target*100,1),
                        "position_stop_roi_pct":round(position_stop*100,1),
                        "position_action":str(position_row["last_action"] or "HOLD"),
                        "position_recovery_status":"RECOVERY CONFIRMED · "+str(position_features.get("recovery_sources",0))+"/4 SOURCES" if position_features.get("recovery_confirmed") else "NO RECOVERY CONFIRMED",
                    }
                # Each live card gets its own settled record for this exact asset + timeframe.
                forecast_record=asset_paper_stats(c,asset,False,tf)
                snipe_record=asset_paper_stats(c,asset,True,tf)
                # Push a fresh per-contract decision as an event; live tape ticks
                # are streamed independently from live_market_tape.py.
                snipe_up=two_sided.get("up",{}) if isinstance(two_sided,dict) else {}
                snipe_down=two_sided.get("down",{}) if isinstance(two_sided,dict) else {}
                active_snipe_side=two_sided.get("selected_side") if isinstance(two_sided,dict) else None
                active_snipe=two_sided.get(str(active_snipe_side or "").lower(),{}) if active_snipe_side in ("UP","DOWN") else {}
                scalp=scalp_call(c,asset,tf,m,decision_tech,peer_context=peer_by_timeframe[tf])
                # Scalp is an independent short-window setup. Its direction comes
                # from the scalp/technical model, never from the settlement forecast.
                # The percentage is passed evidence checks, not a win probability.
                scalp_side=str(decision_tech.get("side","WAIT")).upper()
                scalp_sign=1 if scalp_side=="UP" else -1 if scalp_side=="DOWN" else 0
                scalp_min_move=0.035 if tf==5 else 0.08
                scalp_checks=[
                    abs(int(decision_tech.get("score",0) or 0))>=3,
                    scalp_sign!=0 and float(decision_tech.get("move1",0) or 0)*scalp_sign>0,
                    scalp_sign!=0 and float(decision_tech.get("move3",0) or 0)*scalp_sign>=scalp_min_move,
                    bool(exchange.get("stream_connected")),
                    exchange.get("trade_age") is not None and float(exchange.get("trade_age") or 999)<=3,
                    exchange.get("book_age") is not None and float(exchange.get("book_age") or 999)<=3,
                    scalp_sign!=0 and float(exchange.get("net_flow_pct",0) or 0)*scalp_sign>=10,
                    scalp_sign!=0 and float(exchange.get("validated_imbalance",exchange.get("imbalance",0)) or 0)*scalp_sign>=0.03,
                    float(exchange.get("depth_usd",0) or 0)>=5000,
                    scalp_sign!=0 and int(two_sided.get(str(forecast_side).lower(),{}).get("votes",0) or 0)>=2,
                    scalp.startswith("SCALP CALL "),
                ]
                scalp_confidence=round(100*sum(bool(x) for x in scalp_checks)/len(scalp_checks)) if scalp_sign else 0
                scalp_direction_confidence=scalp_confidence if scalp_side in ("UP","DOWN") else 0
                scalp_tier=("HIGH-CONVICTION GOOD SCALP" if "HIGH-CONVICTION GOOD SCALP" in scalp else
                            "GOOD SCALP" if "GOOD SCALP" in scalp else
                            "RISKY SCALP" if "RISKY SCALP" in scalp else "NONE")
                scalp_target_roi_pct=(30 if scalp_tier=="HIGH-CONVICTION GOOD SCALP" else
                                      20 if scalp_tier=="GOOD SCALP" else
                                      10 if scalp_tier=="RISKY SCALP" else None)
                initial_direction=initial_call.get("side")
                full_reversal=bool(flip_immediate and initial_direction in ("UP","DOWN") and forecast_side in ("UP","DOWN") and forecast_side!=initial_direction)
                outlook=market_outlook(tech,exchange,coinbase,two_sided)
                initial_brains=initial_call.get("brains",[])
                up_brain_matches=[b for b in initial_brains if b.get("side")=="UP" and b.get("available") and b.get("fresh")]
                down_brain_matches=[b for b in initial_brains if b.get("side")=="DOWN" and b.get("available") and b.get("fresh")]
                up_brain_confidence=(sum(float(b.get("confidence",0) or 0) for b in up_brain_matches)/len(up_brain_matches) if up_brain_matches else 0.0)
                down_brain_confidence=(sum(float(b.get("confidence",0) or 0) for b in down_brain_matches)/len(down_brain_matches) if down_brain_matches else 0.0)
                up_chart_evidence=max(0.0,min(100.0,float(tech.get("up_votes",0) or 0)*20.0))
                down_chart_evidence=max(0.0,min(100.0,float(tech.get("down_votes",0) or 0)*20.0))
                # Evidence meters are weighted indicator/brain agreement scores, not win probabilities.
                up_evidence=round(max(0.0,min(100.0,up_chart_evidence*0.45+up_brain_confidence*0.55)),1)
                down_evidence=round(max(0.0,min(100.0,down_chart_evidence*0.45+down_brain_confidence*0.55)),1)
                evidence_side=(forecast_side if forecast_side in ("UP","DOWN") else
                    "UP" if up_evidence>down_evidence else "DOWN" if down_evidence>up_evidence else "BALANCED")
                signal_confidence=(up_evidence if evidence_side=="UP" else down_evidence if evidence_side=="DOWN" else 0.0)
                main_flip_risk=(
                    flip_risk(decision_tech,forecast_side,float(exchange.get("imbalance",0) or 0))
                    if forecast_side in ("UP","DOWN") else 50
                )
                _queue_website_event({
                    "type":"signal_update","asset":asset,"timeframe":tf,"venue":"POLYMARKET",
                    "market_outlook":outlook,
                    "contract_id":str(m.get("id","")),"token_ids":[str(x) for x in tokens(m).values() if x],"token_map":tokens(m),
                    "event_slug":str(m.get("_verified_event_slug") or m.get("slug") or ""),
                    "contract":str(m.get("question",m.get("title","")))[:180],
                    "side":forecast_side,"score":decision_tech.get("score",0),"action":action,
                    "scalp_confidence":scalp_confidence,"scalp_direction_confidence":scalp_direction_confidence,
                    "scalp_status":scalp_tier if scalp.startswith("SCALP CALL ") else ("BUILDING" if scalp_confidence>=50 else "WAIT"),
                    "scalp_tier":scalp_tier,"scalp_target_roi_pct":scalp_target_roi_pct,
                    "scalp_direction":scalp_side,"scalp_evidence_checks":sum(bool(x) for x in scalp_checks),"scalp_evidence_total":len(scalp_checks),
                    "scalp_market_move_pct":float(decision_tech.get("move3",0) or 0),"scalp_min_market_move_pct":scalp_min_move,
                    "scalp_call_qualified":scalp.startswith("SCALP CALL "),
                    "snipe_confirmed":full_reversal,"snipe_reason":"CONFIRMED FULL DIRECTIONAL REVERSAL" if full_reversal else "NO CONFIRMED FULL REVERSAL",
                    "risk":main_flip_risk,"flip_risk":main_flip_risk,
                    "rsi":tech.get("rsi"),"move1_pct":tech.get("move1"),"move3_pct":tech.get("move3"),
                    "bid":m.get("bestBid"),"ask":m.get("bestAsk"),**position_view,
                    "initial_call":initial_call.get("side"),
                    "initial_standpoint":initial_standpoint,
                    "initial_standpoint_reason":initial_standpoint_reason,
                    "initial_votes":initial_call.get("votes"),"snipe_selected_side":active_snipe_side,
                    "snipe_selected_status":active_snipe.get("status","NONE"),
                    "snipe_selected_label":active_snipe.get("label","NO ACTIVE SNIPE"),
                    "snipe_selected_evidence":active_snipe.get("evidence_score",0),
                    "snipe_selected_confidence":active_snipe.get("confidence",0),
                    "snipe_selected_flip_risk":active_snipe.get("flip_risk",100),
                    "snipe_selected_target_roi_pct":active_snipe.get("target_roi_pct"),
                    "snipe_up":snipe_up.get("status","NO SNIPE"),
                    "snipe_down":snipe_down.get("status","NO SNIPE"),
                    "snipe_up_target_roi_pct":snipe_up.get("target_roi_pct"),
                    "snipe_down_target_roi_pct":snipe_down.get("target_roi_pct"),
                    "snipe_up_confidence":snipe_up.get("confidence",0),"snipe_down_confidence":snipe_down.get("confidence",0),"snipe_up_evidence":snipe_up.get("evidence_score",0),"snipe_down_evidence":snipe_down.get("evidence_score",0),"three_brains":[{"name":str(b.get("name","")).upper(),"side":b.get("side") or "WAIT","confidence":b.get("confidence",0),"available":bool(b.get("available")),"fresh":bool(b.get("fresh"))} for b in (two_sided.get("brains") or [])],"initial_brains":[{"name":str(b.get("name","")).upper(),"side":b.get("side") or "WAIT","confidence":b.get("confidence",0),"available":bool(b.get("available")),"fresh":bool(b.get("fresh"))} for b in (initial_call.get("brains") or [])],"three_brain_up":snipe_up.get("votes",0),"three_brain_down":snipe_down.get("votes",0),"snipe_flip_risk":float((snipe_up if snipe_up.get("flip_risk",100)<=snipe_down.get("flip_risk",100) else snipe_down).get("flip_risk",100)),"strength":signal_confidence,"signal_confidence":signal_confidence,"up_evidence":up_evidence,"down_evidence":down_evidence,"signal_evidence_side":evidence_side,"evidence_basis":"weighted chart-vote and fresh independent-brain agreement score; not a probability","forecast_record":{"wins":forecast_record["wins"],"flips":forecast_record["flips"],"losses":forecast_record["losses"],"sample":forecast_record["sample"],"win_rate":forecast_record["win_rate"],"current_streak":forecast_record["current_streak"],"best_streak":forecast_record["best_streak"]},"snipe_record":{"wins":snipe_record["wins"],"losses":snipe_record["losses"],"sample":snipe_record["sample"],"win_rate":snipe_record["win_rate"],"current_streak":snipe_record["current_streak"],"best_streak":snipe_record["best_streak"]},"received_ts":time.time()
                })
                lr=learning_adjustment(c,asset,tf)
                wr=(f" · recent {lr['win_rate']:.0f}%/{lr['sample']} · flips {lr['flip_rate']*100:.0f}%"
                    if lr["win_rate"] is not None else
                    f" · learning sample {lr['sample']}/12 · flips {lr['flip_rate']*100:.0f}%")
                whale_side=str(exchange.get("whale_book_side","NONE")).upper()
                whale_bid=float(exchange.get("whale_bid_wall_usd",0) or 0)
                whale_ask=float(exchange.get("whale_ask_wall_usd",0) or 0)
                large_buy=float(exchange.get("large_buy_notional",0) or 0)
                large_sell=float(exchange.get("large_sell_notional",0) or 0)
                whale_call=(f" · 🐋 BIG BUYER / WHALE BID WALL: UP ${whale_bid:,.0f}" if whale_side=="UP" else
                            f" · 🐋 BIG SELLER / WHALE ASK WALL: DOWN ${whale_ask:,.0f}" if whale_side=="DOWN" else
                            " · 🐋 NO CLEAR WHALE-SIZE BOOK WALL")
                if large_buy>0 or large_sell>0:
                    whale_call += f" · executed large flow BUY ${large_buy:,.0f} / SELL ${large_sell:,.0f}"
                wr += whale_call + f" · TOP-5 BOOK BID ${float(exchange.get('top5_bid_depth_usd',0) or 0):,.0f} / ASK ${float(exchange.get('top5_ask_depth_usd',0) or 0):,.0f}"
                wr += (f" · BID small/large/whale ${float(exchange.get('top5_small_bid_usd',0) or 0):,.0f}/${float(exchange.get('top5_large_bid_usd',0) or 0):,.0f}/${float(exchange.get('top5_whale_bid_usd',0) or 0):,.0f}"
                       f" · ASK small/large/whale ${float(exchange.get('top5_small_ask_usd',0) or 0):,.0f}/${float(exchange.get('top5_large_ask_usd',0) or 0):,.0f}/${float(exchange.get('top5_whale_ask_usd',0) or 0):,.0f}")
                bid_levels=" ".join(f"{float(x['price']):.6g}×{float(x['size']):.4g}" for x in exchange.get("top5_bid_levels",[]))
                ask_levels=" ".join(f"{float(x['price']):.6g}×{float(x['size']):.4g}" for x in exchange.get("top5_ask_levels",[]))
                wr += f" · TOP-5 LEVELS BID [{bid_levels or 'warming'}] / ASK [{ask_levels or 'warming'}]"
                if scalp.startswith("SCALP CALL "):
                    scalp=scalp.replace("SCALP CALL ","SCALP CANDIDATE · ",1)
                # A legacy-qualified setup is only eligible for paper entry when the
                # exact selected side also passes independent three-brain adjudication.
                selected_key=str(decision_tech.get("side","")).lower()
                if (preliminary and selected_key in ("up","down")
                    and two_sided[selected_key]["status"] in ("CONFIRMED","RISKY")
                    and (two_sided[selected_key]["status"]!="RISKY"
                         or float(two_sided[selected_key].get("flip_risk",100) or 100)<75)):
                    candidate_pool.append({"rank":preliminary["rank"],"asset":asset,"tf":tf,"market":m,
                                           "tech":decision_tech,"peer_context":peer_by_timeframe[tf],
                                           "snipe":two_sided[selected_key]})
                    action=("WATCH · risky scalp candidate queued for separate 10% ROI safety review"
                            if two_sided[selected_key]["status"]=="RISKY" else
                            "WAIT · confirmed setup ranked across currencies/timeframes")
                elif preliminary:
                    action="WAIT · preliminary setup blocked; snipe evidence/risk gate not passed"
                # Snipe calls are shown in the single editable dashboard, not separate Discord alerts.
                side=forecast_side
                action_display=action.replace("WAIT ·","ENTRY NOT CONFIRMED ·",1)
                scalp_entry_state="ENTRY CHECK PASSED" if scalp.startswith("SCALP CALL ") else "ENTRY CHECK BLOCKED"
                scalp_detail=scalp.replace("SCALP: ","",1).replace("SCALP CALL ","",1)
                scalp_display=(f"SCALP {scalp_side if scalp_side in ('UP','DOWN') else 'NO DIRECTION'} · "
                               f"{scalp_direction_confidence}% CHECKS PASSED · {scalp_entry_state} · {scalp_detail}")
                # Individual per-market Discord alerts are intentionally suppressed.
                # The persistent, editable board below contains the latest call and avoids channel clutter.
                brain_short={"CHART":"CH","BINANCE":"BN","COINBASE":"CB","POLYMARKET":"PM"}
                brain_detail=" · ".join(
                    brain_short.get(str(brain.get("name","")),str(brain.get("name",""))) + ":" +
                    (str(brain.get("side")) if brain.get("side") in ("UP","DOWN") else "WAIT")
                    for brain in initial_call.get("brains",[]))
                initial_side=initial_call.get("side")
                if initial_side in ("UP","DOWN"):
                    vote_line=f"SECONDARY 3-OF-4 CONFIRMATION: {initial_side} {initial_call['votes']}/4 · {brain_detail}"
                    if forecast_side in ("UP","DOWN") and forecast_side!=initial_side:
                        correction="FAST CORRECTION" if flip_immediate else "CORRECTED FORECAST"
                        vote_line += f" · {correction}: {forecast_side}"
                elif forecast_side in ("UP","DOWN"):
                    if initial_standpoint in ("UP","DOWN","MIXED"):
                        vote_line=f"INITIAL OUTLOOK: {initial_standpoint} · {initial_standpoint_reason} · current forecast {forecast_side}"
                        if forecast_side != initial_standpoint and initial_standpoint in ("UP","DOWN"):
                            vote_line += f" · FORECAST CORRECTION: {forecast_side}"
                    elif initial_side=="WAIT" and "HOLDING CURRENT SIDE" in str(forecast_note):
                        vote_line=f"RETAINED FORECAST: {forecast_side} · no confirmed opposing evidence · {brain_detail}"
                    elif flip_immediate:
                        vote_line=f"FAST REVERSAL CONFIRMED: {forecast_side} · {adaptive_reason} · {brain_detail}"
                    else:
                        vote_line=f"FORECAST CARRIED FORWARD: {forecast_side} · awaiting fresh four-brain confirmation · {brain_detail}"
                else:
                    vote_line=(f"INITIAL OUTLOOK: {initial_standpoint} · {initial_standpoint_reason} · "
                               f"3-of-4 votes UP {initial_call['up_votes']}/4 / DOWN {initial_call['down_votes']}/4 · "
                               f"NO FORCED ENTRY")
                flip_display=f" · {forecast_note}" if any(x in forecast_note for x in ("FLIP","HOLDING CURRENT")) else ""
                outlook_line=(f"MARKET OUTLOOK: {outlook['bias']} · UP IF {outlook['up_scenario']} · "
                              f"DOWN IF {outlook['down_scenario']} · SIDEWAYS IF {outlook['sideways_scenario']} · "
                              f"WATCH: {outlook['watch']} · EVIDENCE: {outlook['evidence']}")
                lines.append(f"**{asset} {tf}m** · **{side}** ({decision_tech['score']:+d}/5 net) · {vote_line}{flip_display} · RSI {tech['rsi']:.0f} · 1m {tech['move1']:+.3f}% · 3m {tech['move3']:+.3f}% · RANGE 20m {tech['range_position']:.0f}% · 10m {tech['move10']:+.3f}%\n{action_display}{wr}\n⚡ SCALP: {scalp_display}\n{outlook_line}\nHOLD OUTLOOK: {live_hold_outlook(tech,side,two_sided)[0]}/100 · {live_hold_outlook(tech,side,two_sided)[1]}\n{format_two_sided_snipe(two_sided)}")
            except Exception as e:
                msg=f"**{asset} {tf}m** · SCAN ERROR · {type(e).__name__}: {str(e)[:100]}"; print(msg); lines.append(msg)
            market_analysis_elapsed=time.monotonic()-market_analysis_started
            if market_analysis_elapsed>2:
                print(f"MARKET ANALYSIS {asset} {tf}m · {market_analysis_elapsed:.2f}s",flush=True)
    asset_scan_elapsed=time.monotonic()-asset_scan_started
    if asset_scan_elapsed>3:print(f"ASSET ANALYSIS · {asset_scan_elapsed:.2f}s · {len(candidate_pool)} preliminary candidates",flush=True)
    if candidate_pool:
        ranked_candidates=sorted(candidate_pool,key=lambda x:(x["rank"],-x["tf"]),reverse=True)
        entry_result="WAIT · no preliminary candidate passed final safety checks"
        chosen=None; last_checked=None
        for candidate in ranked_candidates[:3]:
            last_checked=candidate
            attempt=maybe_enter(c,candidate["asset"],candidate["tf"],candidate["market"],
                                candidate["tech"],defer_entry=False,
                                peer_context=candidate.get("peer_context"),
                                snipe_verdict=candidate.get("snipe"))
            if attempt.startswith("PAPER ENTRY"):
                chosen=candidate; entry_result=attempt; break
            if attempt.startswith("Already paper-tracked"):
                continue
            entry_result=attempt
        display_candidate=chosen or last_checked
        if display_candidate:
            lines.append("🏆 TOP CANDIDATE REVIEWED · "+display_candidate["asset"]+" "+str(display_candidate["tf"])+"m · priority "+str(round(display_candidate["rank"],1))+" · "+entry_result)
    else:
        lines.append("🛡️ STREAK-FIRST FILTER · no candidate passed the preliminary chart and fresh-book checks · WAIT")
    # Keep the most recent scan for every supported coin so the site shows the full radar.
    import re
    for raw in lines:
        m=re.search(r'\*\*([A-Z0-9]{2,12}) (5|15)m\*\*',raw)
        if m: _LATEST_LINES[(m.group(1),int(m.group(2)))]=raw
    dashboard_started=time.monotonic()
    dashboard(c,list(_LATEST_LINES.values()) or lines)
    dashboard_elapsed=time.monotonic()-dashboard_started
    if dashboard_elapsed>3:print(f"DASHBOARD PUBLISH · {dashboard_elapsed:.2f}s",flush=True)



def export_original_sqlite_history():
    """Archive the original paper scanner's complete decision journals to the legacy web DB."""
    if not JARVIS_KNOWLEDGE_URL or not JARVIS_KNOWLEDGE_TOKEN:
        print("JARVIS_SQLITE_HISTORY_EXPORT skipped: shared knowledge endpoint/token missing", flush=True)
        return
    from urllib.parse import urlsplit, urlunsplit
    parts = urlsplit(JARVIS_KNOWLEDGE_URL)
    target = urlunsplit((parts.scheme, parts.netloc,
                         "/api/v1/internal/sqlite-history-ingest", "", ""))
    tables = ("forecast_journal", "snipe_journal", "brain_vote_journal", "calls",
              "paper_ledger", "observations", "signal_alerts", "snipe_ticks")
    totals = {}
    try:
        source = sqlite3.connect(DB_PATH, timeout=15)
        source.row_factory = sqlite3.Row
        for table in tables:
            exists = source.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                continue
            cursor = source.execute('SELECT * FROM "' + table + '"')
            exported = 0
            while True:
                raw_rows = cursor.fetchmany(25)
                if not raw_rows:
                    break
                batch = []
                for raw in raw_rows:
                    row_data = dict(raw)
                    canonical = json.dumps(row_data, sort_keys=True, separators=(",", ":"), default=str)
                    source_id = table + ":" + __import__("hashlib").sha256(canonical.encode("utf-8")).hexdigest()
                    batch.append({"source_id": source_id, "source_table": table, "row_data": row_data})
                response = requests.post(
                    target,
                    json={"format": "jarvis-sqlite-history-v1", "rows": batch},
                    headers={"x-jarvis-token": JARVIS_KNOWLEDGE_TOKEN},
                    timeout=25,
                )
                response.raise_for_status()
                exported += len(batch)
            totals[table] = exported
        source.close()
        print("JARVIS_SQLITE_HISTORY_EXPORT complete " + json.dumps(totals), flush=True)
    except Exception as exc:
        print("JARVIS_SQLITE_HISTORY_EXPORT failed " + type(exc).__name__ + ": " + str(exc)[:180], flush=True)


def sqlite_history_export_loop():
    """Run the bulk archive export only when explicitly enabled.

    Jarvis now backfills the existing legacy archive directly. Reposting every
    SQLite row every five minutes overloaded the old web service and is not
    needed for live learning: market events continue through the knowledge
    endpoint and WebSocket feed independently.
    """
    enabled = os.getenv("JARVIS_SQLITE_HISTORY_EXPORT_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    if not enabled:
        print(
            "JARVIS_SQLITE_HISTORY_EXPORT disabled; legacy archive is being "
            "backfilled by Jarvis web; live knowledge and WebSocket feeds remain enabled",
            flush=True,
        )
        return
    export_original_sqlite_history()


def main():
    p=argparse.ArgumentParser(description="Polymarket multi-asset paper scanner")
    p.add_argument("--duration",type=int,default=0,help="0 runs continuously")
    args=p.parse_args(); c=db()
    threading.Thread(target=sqlite_history_export_loop, name="jarvis-sqlite-history-export", daemon=True).start()
    _start_website_stream()
    print(f"SignalForge multi-asset scanner online · {' / '.join(TOP_ASSETS)} · {' / '.join(str(tf)+'m' for tf in sorted({t for values in TIMEFRAMES.values() for t in values}))} markets · paper only",flush=True)
    start=time.time()
    try:
        while True:
            cycle_started=time.monotonic()
            try:cycle(c)
            except Exception as e:
                print(f"Cycle error: {type(e).__name__}: {e}")
                print(f"Cycle error (dashboard will show next successful scan): {type(e).__name__}: {str(e)[:180]}",flush=True)
            if args.duration and time.time()-start>=args.duration:break
            elapsed=time.monotonic()-cycle_started
            if elapsed>SCAN_SECONDS:
                print(f"3s scan target overrun · cycle took {elapsed:.2f}s · upstream/API work is slower than target",flush=True)
            time.sleep(max(0.1,SCAN_SECONDS-elapsed))
    finally:c.close()
    return 0

if __name__=="__main__":sys.exit(main())