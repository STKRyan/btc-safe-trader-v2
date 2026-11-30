from __future__ import annotations

import base64
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, ed25519, rsa
from fastapi import APIRouter, Header, HTTPException, Request as FastAPIRequest
from pydantic import BaseModel, Field

from auth import _current_user, _require_csrf, _db

router = APIRouter(prefix="/api/v1/portfolio", tags=["member portfolio"])
EVM_ADDRESS = re.compile(r"^0x[a-fA-F0-9]{40}$")


class PolymarketConnectBody(BaseModel):
    wallet_address: str = Field(min_length=42, max_length=42)


class KalshiConnectBody(BaseModel):
    api_key_id: str = Field(min_length=8, max_length=200)
    private_key_pem: str = Field(min_length=100, max_length=8192)


def _vault() -> Fernet:
    key = os.getenv("ACCOUNT_VAULT_ENCRYPTION_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="Secure account vault is not configured")
    try:
        return Fernet(key.encode("ascii"))
    except Exception:
        raise HTTPException(status_code=503, detail="Secure account vault is not configured") from None


def _read_json(url: str, headers: dict | None = None) -> dict | list:
    request_headers = {"Accept": "application/json", "User-Agent": "Obsidian-Portfolio/1.0"}
    if headers:
        request_headers.update(headers)
    try:
        with urlopen(Request(url, headers=request_headers), timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, (dict, list)):
                raise ValueError("Unexpected provider response")
            return payload
    except HTTPError as exc:
        raise RuntimeError("Exchange rejected the read request (HTTP " + str(exc.code) + ")") from None
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError("Exchange data is temporarily unavailable") from None


def _kalshi_headers(api_key_id: str, private_key_pem: str, path: str) -> dict:
    try:
        private_key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    except Exception:
        raise HTTPException(status_code=400, detail="Kalshi private key PEM is invalid") from None
    timestamp = str(int(time.time() * 1000))
    path_without_query = path.split("?", 1)[0]
    message = (timestamp + "GET" + path_without_query).encode("utf-8")
    try:
        if isinstance(private_key, ed25519.Ed25519PrivateKey):
            signature = private_key.sign(message)
        elif isinstance(private_key, rsa.RSAPrivateKey):
            signature = private_key.sign(
                message,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )
        else:
            raise ValueError("Unsupported key type")
    except Exception:
        raise HTTPException(status_code=400, detail="Kalshi key type could not sign the request") from None
    return {
        "KALSHI-ACCESS-KEY": api_key_id,
        "KALSHI-ACCESS-TIMESTAMP": timestamp,
        "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode("ascii"),
    }


def _kalshi_get(api_key_id: str, private_key_pem: str, path: str, query: dict | None = None) -> dict:
    full_path = "/trade-api/v2" + path
    url = "https://external-api.kalshi.com" + full_path
    if query:
        url += "?" + urlencode(query)
    headers = _kalshi_headers(api_key_id, private_key_pem, full_path)
    try:
        payload = _read_json(url, headers)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="Kalshi connection failed: " + str(exc)) from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=502, detail="Kalshi returned an unexpected response")
    return payload


@router.post("/connect/polymarket")
def connect_polymarket(body: PolymarketConnectBody, request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    wallet = body.wallet_address.strip()
    if not EVM_ADDRESS.fullmatch(wallet):
        raise HTTPException(status_code=400, detail="Enter a valid Polymarket wallet address")
    try:
        _read_json("https://data-api.polymarket.com/v2/value?" + urlencode({"user": wallet}))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="Polymarket wallet could not be verified: " + str(exc)) from None
    with _db() as conn:
        conn.execute(
            """INSERT INTO app_exchange_connections(id,user_id,provider,wallet_address,status,updated_at)
               VALUES(%s,%s,'polymarket',%s,'connected',now())
               ON CONFLICT(user_id,provider) DO UPDATE SET wallet_address=EXCLUDED.wallet_address,status='connected',updated_at=now()""",
            (str(uuid.uuid4()), user["id"], wallet),
        )
    return {"ok": True, "provider": "polymarket", "connected": True, "wallet_address": wallet}


@router.post("/connect/kalshi")
def connect_kalshi(body: KalshiConnectBody, request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    cipher = _vault()
    api_key_id = body.api_key_id.strip()
    private_key_pem = body.private_key_pem.strip()
    # Verify the credentials and read-only balance permission before storing anything.
    balance = _kalshi_get(api_key_id, private_key_pem, "/portfolio/balance")
    if "balance_dollars" not in balance or "portfolio_value" not in balance:
        raise HTTPException(status_code=502, detail="Kalshi did not return portfolio balance fields")
    # Confirm the key can also read positions. No trading or transfer endpoint is called.
    positions = _kalshi_get(api_key_id, private_key_pem, "/portfolio/positions", {"count_filter": "position", "limit": 1})
    if not isinstance(positions.get("market_positions", []), list):
        raise HTTPException(status_code=502, detail="Kalshi positions response was not recognized")
    with _db() as conn:
        conn.execute(
            """INSERT INTO app_exchange_connections(id,user_id,provider,api_key_id_ciphertext,private_key_ciphertext,status,updated_at)
               VALUES(%s,%s,'kalshi',%s,%s,'connected',now())
               ON CONFLICT(user_id,provider) DO UPDATE SET api_key_id_ciphertext=EXCLUDED.api_key_id_ciphertext,
                 private_key_ciphertext=EXCLUDED.private_key_ciphertext,status='connected',updated_at=now()""",
            (str(uuid.uuid4()), user["id"], cipher.encrypt(api_key_id.encode()), cipher.encrypt(private_key_pem.encode())),
        )
    return {"ok": True, "provider": "kalshi", "connected": True, "credentials_hidden": True}


@router.delete("/connections/{provider}")
def disconnect_provider(provider: str, request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    provider = provider.lower().strip()
    if provider not in ("polymarket", "kalshi"):
        raise HTTPException(status_code=404, detail="Unknown exchange connection")
    with _db() as conn:
        conn.execute("DELETE FROM app_exchange_connections WHERE user_id=%s AND provider=%s", (user["id"], provider))
    return {"ok": True, "provider": provider, "connected": False}


@router.get("")
def get_portfolio(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        rows = conn.execute(
            """SELECT provider,wallet_address,api_key_id_ciphertext,private_key_ciphertext,status,updated_at
               FROM app_exchange_connections WHERE user_id=%s ORDER BY provider""",
            (user["id"],),
        ).fetchall()

    accounts = []
    positions = []
    total_value = 0.0
    available_total = 0.0
    available_known = False
    pnl_realized = 0.0
    pnl_unrealized = 0.0
    errors = []
    successful_accounts = 0
    polymarket_loaded = False
    cipher = _vault() if any(row[0] == "kalshi" for row in rows) else None

    for row in rows:
        provider, wallet, key_cipher, private_cipher, status, updated_at = row
        account = {"provider": provider, "connected": status == "connected", "updated_at": updated_at.isoformat() if updated_at else None}
        try:
            if provider == "polymarket":
                value_payload = _read_json("https://data-api.polymarket.com/v2/value?" + urlencode({"user": wallet}))
                positions_payload = _read_json("https://data-api.polymarket.com/v2/positions?" + urlencode({
                    "user": wallet, "limit": 100, "sort_by": "CURRENT_VALUE", "sort_direction": "DESC"
                }))
                value_data = value_payload.get("data", {}) if isinstance(value_payload, dict) else {}
                value = float(value_data.get("value", 0) or 0)
                total_value += value
                account.update({
                    "wallet_address": wallet,
                    "portfolio_value_usd": round(value, 2),
                    "available_balance_usd": None,
                    "available_balance_note": "Not provided by Polymarket's public read-only portfolio endpoint",
                })
                data_rows = positions_payload.get("data", []) if isinstance(positions_payload, dict) else []
                for item in data_rows[:100]:
                    current_value = float(item.get("current_value", 0) or 0)
                    realized = float(item.get("realized_pnl", 0) or 0)
                    unrealized = float(item.get("unrealized_pnl", 0) or 0)
                    pnl_realized += realized
                    pnl_unrealized += unrealized
                    positions.append({
                        "provider": "polymarket", "market": item.get("title") or item.get("name") or "Market",
                        "outcome": item.get("outcome"), "size": item.get("current_size"),
                        "value_usd": round(current_value, 2), "realized_pnl_usd": round(realized, 2),
                        "unrealized_pnl_usd": round(unrealized, 2),
                    })
                account["open_positions"] = len(data_rows)
                polymarket_loaded = True
            elif provider == "kalshi":
                try:
                    api_key_id = cipher.decrypt(bytes(key_cipher)).decode()
                    private_key_pem = cipher.decrypt(bytes(private_cipher)).decode()
                except (InvalidToken, ValueError):
                    raise RuntimeError("Encrypted exchange connection could not be unlocked")
                balance = _kalshi_get(api_key_id, private_key_pem, "/portfolio/balance")
                pos_data = _kalshi_get(api_key_id, private_key_pem, "/portfolio/positions", {"count_filter": "position", "limit": 100})
                available = float(balance.get("balance_dollars", 0) or 0)
                portfolio_value = float(balance.get("portfolio_value", 0) or 0) / 100.0
                total_value += portfolio_value
                available_total += available
                available_known = True
                market_positions = pos_data.get("market_positions", []) or []
                account.update({
                    "portfolio_value_usd": round(portfolio_value, 2),
                    "available_balance_usd": round(available, 2),
                    "open_positions": len(market_positions),
                })
                for item in market_positions[:100]:
                    realized = float(item.get("realized_pnl_dollars", 0) or 0)
                    pnl_realized += realized
                    positions.append({
                        "provider": "kalshi", "market": item.get("ticker", "Kalshi market"),
                        "outcome": "YES / NO", "size": item.get("position_fp"),
                        "value_usd": None, "realized_pnl_usd": round(realized, 2),
                        "unrealized_pnl_usd": None,
                    })
            accounts.append(account)
            successful_accounts += 1
        except Exception as exc:
            account["connected"] = False
            account["error"] = str(exc)[:160]
            accounts.append(account)
            errors.append(provider + ": " + str(exc)[:160])

    return {
        "ok": True,
        "accounts": accounts,
        "positions": positions,
        "total_portfolio_value_usd": round(total_value, 2) if successful_accounts else None,
        "available_balance_usd": round(available_total, 2) if available_known else None,
        "available_balance_note": None if available_known else "Connect an exchange that provides available-balance data.",
        "realized_pnl_usd": round(pnl_realized, 2) if successful_accounts else None,
        "unrealized_pnl_usd": round(pnl_unrealized, 2) if polymarket_loaded else None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "errors": errors,
        "credentials_returned": False,
        "paper_and_live_separated": True,
    }
