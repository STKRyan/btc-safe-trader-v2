from __future__ import annotations
import asyncio
import json
import os
import time
from datetime import datetime, timezone, date
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
FEED_TOKEN = os.getenv("WEBSITE_FEED_TOKEN", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
GETODDS_API_KEY = (os.getenv("GETODDS_API_KEY") or os.getenv("ODDS_API_KEY") or "").strip()
STATYX_API_KEY = os.getenv("STATYX_API_KEY", "").strip()
app = FastAPI(title="Obsidian Live Market Stream", docs_url=None, redoc_url=None)
viewers: set[WebSocket] = set()
latest_signals: dict[str, dict] = {}
latest_spot: dict[str, dict] = {}
last_event_at: str | None = None

# Provider responses are cached server-side. Keys never leave this process.
_provider_cache: dict[str, tuple[float, object]] = {}
GETODDS_CACHE_SECONDS = 900
STATYX_CACHE_SECONDS = 3600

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
STATYX_SCHEDULE_PATHS = {
    "nba": "/v1/nba/schedule",
    "nfl": "/v1/nfl/schedule",
    "ncaaf": "/v1/cfb/schedule",
}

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
        pass

def _request_json(url: str, headers: dict | None = None):
    request_headers = {"User-Agent": "OBSIDIAN-Sports-Research/1.0", "Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    request = Request(url, headers=request_headers)
    try:
        with urlopen(request, timeout=12) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        # Keep provider messages useful while never returning request headers or secrets.
        body = exc.read(1200).decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code}: {body[:500]}") from None
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"network error: {type(exc).__name__}") from None

def _cached_json(key: str, ttl: int, loader):
    now = time.time()
    cached = _provider_cache.get(key)
    if cached and now - cached[0] < ttl:
        return cached[1], True
    value = loader()
    _provider_cache[key] = (now, value)
    return value, False

def _espn_games(sport: str, today: str):
    scoreboard_url = f"https://site.api.espn.com/apis/site/v2/sports/{SPORTS_PATHS[sport]}?dates={today}"
    payload = _request_json(scoreboard_url)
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
            "id": event.get("id"), "name": event.get("name"),
            "short_name": event.get("shortName"), "start": event.get("date"),
            "status": status.get("shortDetail") or status.get("description") or "Scheduled",
            "state": status.get("state"), "teams": teams,
        })
    return games

def _getodds_events(sport: str):
    if not GETODDS_API_KEY:
        raise RuntimeError("GETODDS_API_KEY is not configured on the website service")
    query = urlencode({
        "regions": "us,us_ex,eu",
        "markets": "h2h,spreads,totals",
        "oddsFormat": "american",
    })
    url = f"https://getoddsapi.com/v4/sports/{ODDS_SPORT_KEYS[sport]}/odds?{query}"
    data = _request_json(url, {"Authorization": f"Bearer {GETODDS_API_KEY}"})
    if not isinstance(data, list):
        raise RuntimeError("GetOdds returned an unexpected response shape")
    return data

def _statyx_schedule(sport: str, today_iso: str):
    if not STATYX_API_KEY:
        raise RuntimeError("STATYX_API_KEY is not configured on the website service")
    path = STATYX_SCHEDULE_PATHS[sport]
    params = {"date": today_iso, "limit": 100}
    if sport == "nfl":
        params = {"season": str(date.today().year), "season_type": "REG", "limit": 500}
    url = "https://api.statyx.io" + path + "?" + urlencode(params)
    return _request_json(url, {"x-api-key": STATYX_API_KEY})

def _normalize_odds(events: list):
    normalized = []
    for event in events:
        books = []
        for bookmaker in event.get("bookmakers", []) or []:
            markets = []
            for market in bookmaker.get("markets", []) or []:
                outcomes = []
                for outcome in market.get("outcomes", []) or []:
                    outcomes.append({
                        "name": outcome.get("name"),
                        "price": outcome.get("price"),
                        "point": outcome.get("point"),
                    })
                if outcomes:
                    markets.append({"key": market.get("key"), "outcomes": outcomes})
            if markets:
                books.append({
                    "key": bookmaker.get("key"),
                    "title": bookmaker.get("title") or bookmaker.get("key"),
                    "last_update": bookmaker.get("last_update"),
                    "markets": markets,
                })
        normalized.append({
            "id": event.get("id"),
            "home_team": event.get("home_team"),
            "away_team": event.get("away_team"),
            "commence_time": event.get("commence_time"),
            "bookmakers": books,
        })
    return normalized

@app.get("/api/v1/parlays/games")
async def parlay_games(sport: str = "nba"):
    sport = sport.lower().strip()
    if sport not in SPORTS_PATHS:
        return {"ok": False, "detail": "sport must be nba, nfl, or ncaaf"}
    today_iso = date.today().isoformat()
    today = date.today().strftime("%Y%m%d")
    try:
        games = await asyncio.to_thread(_espn_games, sport, today)
    except Exception as exc:
        games = []
        schedule_error = f"{type(exc).__name__}: {str(exc)[:180]}"
    else:
        schedule_error = None

    odds_events, odds_cached, odds_error = [], False, None
    if GETODDS_API_KEY:
        try:
            odds_events, odds_cached = await asyncio.to_thread(
                _cached_json, f"getodds:{sport}:{today_iso}", GETODDS_CACHE_SECONDS,
                lambda: _normalize_odds(_getodds_events(sport))
            )
        except Exception as exc:
            odds_error = f"{type(exc).__name__}: {str(exc)[:220]}"
    else:
        odds_error = "GETODDS_API_KEY is not configured"

    statyx_ok, statyx_cached, statyx_error = False, False, None
    if STATYX_API_KEY:
        try:
            _, statyx_cached = await asyncio.to_thread(
                _cached_json, f"statyx:{sport}:{today_iso}", STATYX_CACHE_SECONDS,
                lambda: _statyx_schedule(sport, today_iso)
            )
            statyx_ok = True
        except Exception as exc:
            statyx_error = f"{type(exc).__name__}: {str(exc)[:220]}"
    else:
        statyx_error = "STATYX_API_KEY is not configured"

    # Odds are displayed as observed market prices, not mislabeled as model picks.
    # No probability picks are emitted until a calibrated projection source is connected.
    return {
        "ok": not schedule_error,
        "sport": sport, "date": today, "games": games,
        "odds_connected": bool(odds_events),
        "odds_cached": odds_cached,
        "odds_events": odds_events,
        "odds_error": odds_error,
        "statyx_connected": statyx_ok,
        "statyx_cached": statyx_cached,
        "statyx_error": statyx_error,
        "model_connected": False,
        "qualified_picks": [],
        "message": (
            "Live schedule and sportsbook market prices are connected. The model is still in validation mode; "
            "no picks or win probabilities are published until independent projections and market prices pass checks."
            if odds_events else
            "Schedule is available, but sportsbook odds are not currently returning usable rows. No picks have been invented."
        ),
        "detail": schedule_error,
    }

@app.get("/api/v1/parlays/status")
async def parlay_provider_status():
    return {
        "getodds_key_configured": bool(GETODDS_API_KEY),
        "statyx_key_configured": bool(STATYX_API_KEY),
        "getodds_cache_minutes": GETODDS_CACHE_SECONDS // 60,
        "statyx_cache_minutes": STATYX_CACHE_SECONDS // 60,
        "keys_exposed": False,
    }

@app.get("/api/v1/health")
def health():
    return {
        "ok": True, "mode": "event_stream", "viewers": len(viewers),
        "latest_signals": len(latest_signals), "last_event_at": last_event_at,
        "database_configured": bool(DATABASE_URL), "publisher_configured": bool(FEED_TOKEN)
    }

@app.get("/api/v1/snapshot")
def snapshot():
    return {
        "ok": True, "last_event_at": last_event_at,
        "signals": list(latest_signals.values()), "spot": list(latest_spot.values())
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
            "type": "connected", "mode": "live_event_stream",
            "connected_at": datetime.now(timezone.utc).isoformat()
        })
        for event in latest_signals.values():
            await websocket.send_json(event)
        for event in latest_spot.values():
            await websocket.send_json(event)
        while True:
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
