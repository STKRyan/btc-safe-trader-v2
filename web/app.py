from __future__ import annotations
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
FEED_TOKEN = os.getenv("WEBSITE_FEED_TOKEN", "").strip()
MAX_BODY_BYTES = 2_000_000
app = FastAPI(title="Obsidian Market Intelligence API", docs_url=None, redoc_url=None)

def connect():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=5)

def ensure_schema(conn):
    conn.execute("""
      CREATE TABLE IF NOT EXISTS website_snapshots (
        id BIGSERIAL PRIMARY KEY,
        source TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        payload JSONB NOT NULL
      )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS website_snapshots_created_idx ON website_snapshots (created_at DESC)")
    conn.commit()

@app.get("/api/v1/health")
def health():
    if not DATABASE_URL:
        return {"ok": False, "database": "not_configured", "feed": "waiting"}
    try:
        with connect() as conn:
            ensure_schema(conn)
            conn.execute("SELECT 1")
        return {"ok": True, "database": "connected", "feed": "waiting_for_bot"}
    except Exception as exc:
        return JSONResponse(status_code=503, content={"ok": False, "database": "unavailable", "error": type(exc).__name__})

@app.post("/api/v1/publish")
async def publish(request: Request, x_feed_token: str | None = Header(default=None)):
    if not FEED_TOKEN or x_feed_token != FEED_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized feed publisher")
    length = int(request.headers.get("content-length", "0") or 0)
    if length > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Snapshot too large")
    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON snapshot")
    if not isinstance(payload, dict) or not payload.get("updated_at"):
        raise HTTPException(status_code=422, detail="Snapshot must include updated_at")
    payload["received_at"] = datetime.now(timezone.utc).isoformat()
    source = str(payload.get("source", "multi_currency_bot"))[:80]
    try:
        with connect() as conn:
            ensure_schema(conn)
            conn.execute("INSERT INTO website_snapshots(source,payload) VALUES(%s,%s)", (source, psycopg.types.json.Jsonb(payload)))
            conn.commit()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Snapshot persistence unavailable: {type(exc).__name__}")
    return {"accepted": True, "source": source, "received_at": payload["received_at"]}

@app.get("/api/v1/snapshot")
def snapshot():
    try:
        with connect() as conn:
            ensure_schema(conn)
            row = conn.execute("SELECT payload FROM website_snapshots ORDER BY created_at DESC,id DESC LIMIT 1").fetchone()
            if not row:
                raise HTTPException(status_code=503, detail="Waiting for the primary multi-currency bot to publish its first snapshot")
            return row["payload"]
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Snapshot store unavailable: {type(exc).__name__}")

@app.get("/")
def dashboard():
    return FileResponse(ROOT / "index.html")

app.mount("/assets", StaticFiles(directory=str(ROOT)), name="assets")
