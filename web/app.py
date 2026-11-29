from __future__ import annotations
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from datetime import date


ROOT = Path(__file__).resolve().parent
FEED_TOKEN = os.getenv("WEBSITE_FEED_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
app = FastAPI(title="Obsidian Live Market Stream", docs_url=None, redoc_url=None)
viewers: set[WebSocket] = set()
latest_signals: dict[str, dict] = {}
latest_spot: dict[str, dict] = {}
last_event_at: str | None = None

async def broadcast(event: dict):
    stale = []
    for client in tuple(viewers):
        try:
            await client.send_json(event)
        except Exception:
            stale.append(client)
    for client in stale:
        viewers.discard(client)

async def persist_signal(event: dict):
    # Optional durable journal. Live delivery never waits for Postgres.
    if not DATABASE_URL or event.get("type") != "signal_update":
        return
    try:
        import psycopg
        from psycopg.types.json import Jsonb
        def write():
            with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS website_signal_events (
                      id BIGSERIAL PRIMARY KEY,
                      received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                      asset TEXT NOT NULL,
                      timeframe INTEGER NOT NULL,
                      payload JSONB NOT NULL
                    )
                """)
                conn.execute(
                    "INSERT INTO website_signal_events(asset,timeframe,payload) VALUES(%s,%s,%s)",
                    (str(event.get("asset",""))[:16], int(event.get("timeframe",0)), Jsonb(event))
                )
                conn.commit()
        await asyncio.to_thread(write)
    except Exception:
        # The live stream remains available if durable history is temporarily down.
        pass


SPORTS_PATHS = {
    "nba": "basketball/nba/scoreboard",
    "nfl": "football/nfl/scoreboard",
    "ncaaf": "football/college-football/scoreboard",
}
ODDS_SPORT_KEYS = {
    "nba": "basketball_nba",
    "nfl": "americanfootball_nfl",
    "ncaaf": "americanfootball_ncaaf",
}

def _sports_json(url: str):
    request = Request(url, headers={"User-Agent": "OBSIDIAN-Sports-Research/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))

@app.get("/api/v1/parlays/games")
async def parlay_games(sport: str = "nba"):
    sport = sport.lower().strip()
    if sport not in SPORTS_PATHS:
        return {"ok": False, "detail": "sport must be nba, nfl, or ncaaf"}
    today = date.today().strftime("%Y%m%d")
    scoreboard_url = f"https://site.api.espn.com/apis/site/v2/sports/{SPORTS_PATHS[sport]}?dates={today}"
    try:
        payload = await asyncio.to_thread(_sports_json, scoreboard_url)
        games = []
        for event in payload.get("events", []):
            comp = (event.get("competitions") or [{}])[0]
            teams = []
            for competitor in comp.get("competitors", []):
                team = competitor.get("team") or {}
                teams.append({
                    "name": team.get("displayName") or team.get("name") or "TBD",
                    "abbreviation": team.get("abbreviation"),
                    "home_away": competitor.get("homeAway"),
                    "score": competitor.get("score"),
                    "record": (competitor.get("records") or [{}])[0].get("summary"),
                })
            status = ((comp.get("status") or {}).get("type") or {})
            games.append({
                "id": event.get("id"),
                "name": event.get("name"),
                "short_name": event.get("shortName"),
                "start": event.get("date"),
                "status": status.get("shortDetail") or status.get("description") or "Scheduled",
                "state": status.get("state"),
                "teams": teams,
            })
        return {
            "ok": True, "sport": sport, "date": today, "games": games,
            "odds_connected": False, "model_connected": False,
            "qualified_picks": [],
            "message": "Schedule loaded from ESPN. No sportsbook odds/projection feed is configured, so no probability picks or parlays are being fabricated.",
        }
    except Exception as exc:
        return {
            "ok": False, "sport": sport, "date": today, "games": [],
            "odds_connected": False, "model_connected": False,
            "qualified_picks": [],
            "detail": f"Schedule feed unavailable: {type(exc).__name__}",
        }

@app.get("/api/v1/health")
def health():
    return {
        "ok": True,
        "mode": "event_stream",
        "viewers": len(viewers),
        "latest_signals": len(latest_signals),
        "last_event_at": last_event_at,
        "database_configured": bool(DATABASE_URL),
        "publisher_configured": bool(FEED_TOKEN)
    }

@app.get("/api/v1/snapshot")
def snapshot():
    # Small live-state fallback for browsers that miss a WebSocket event.
    return {
        "ok": True,
        "last_event_at": last_event_at,
        "signals": list(latest_signals.values()),
        "spot": list(latest_spot.values())
    }

@app.websocket("/api/v1/ingest")
async def ingest(websocket: WebSocket):
    if not FEED_TOKEN or websocket.headers.get("x-feed-token") != FEED_TOKEN:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    try:
        while True:
            event = await websocket.receive_json()
            if not isinstance(event, dict) or not event.get("type"):
                continue
            global last_event_at
            last_event_at = datetime.now(timezone.utc).isoformat()
            event["server_received_at"] = last_event_at
            kind = event.get("type")
            if kind == "signal_update":
                key = f'{event.get("asset","")}:{event.get("timeframe","")}'
                latest_signals[key] = event
                asyncio.create_task(persist_signal(event))
            elif kind in ("spot_trade", "spot_book", "spot_candle"):
                latest_spot[str(event.get("symbol",""))] = event
            await broadcast(event)
    except WebSocketDisconnect:
        pass
    except Exception:
        try: await websocket.close(code=1011)
        except Exception: pass

@app.websocket("/api/v1/stream")
async def stream(websocket: WebSocket):
    await websocket.accept()
    viewers.add(websocket)
    try:
        await websocket.send_json({
            "type": "connected",
            "mode": "live_event_stream",
            "connected_at": datetime.now(timezone.utc).isoformat()
        })
        # Bootstrap current in-memory state only; subsequent updates are pushed as events.
        for event in latest_signals.values():
            await websocket.send_json(event)
        for event in latest_spot.values():
            await websocket.send_json(event)
        while True:
            # Keep the browser connection open; all market data arrives via broadcast.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        viewers.discard(websocket)

@app.get("/")
def dashboard():
    return FileResponse(ROOT / "index.html")

app.mount("/assets", StaticFiles(directory=str(ROOT)), name="assets")
