from __future__ import annotations

import hashlib
import base64
import struct
import time
import hmac
import json
import logging
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode
from cryptography.fernet import Fernet, InvalidToken

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Header, HTTPException, Request as FastAPIRequest
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from psycopg.errors import UniqueViolation

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["account"])
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SESSION_COOKIE = "obsidian_session"
CSRF_COOKIE = "obsidian_csrf"
SESSION_SECONDS = 60 * 60 * 24 * 30
SESSION_IDLE_SECONDS = 60 * 60 * 24 * 30
PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class SignupBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=128)
    referral_code: str | None = Field(default=None, max_length=24)


class EmailBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class TokenBody(BaseModel):
    token: str = Field(min_length=20, max_length=256)


class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class ResetBody(TokenBody):
    password: str = Field(min_length=12, max_length=128)


class TotpBody(BaseModel):
    code: str = Field(min_length=6, max_length=8)


class MfaChallengeBody(BaseModel):
    challenge: str = Field(min_length=20, max_length=256)
    code: str = Field(min_length=6, max_length=32)


class MfaRecoveryConfirmBody(TokenBody):
    pass


class NotificationPreferences(BaseModel):
    master_enabled: bool = True
    market_btc: bool = True
    market_eth: bool = False
    market_sol: bool = False
    market_xrp: bool = False
    market_doge: bool = False
    market_bnb: bool = False
    market_hype: bool = False
    market_gold: bool = False
    market_silver: bool = False
    market_5m: bool = True
    market_15m: bool = True
    buy_sell_confirmations: bool = True
    entries_exits: bool = True
    snipes_scalps: bool = False
    reversals_failed_retests: bool = True
    flip_alerts: bool = True
    major_sweeps: bool = False
    large_trades: bool = False
    whale_activity: bool = False
    book_walls: bool = False
    targets_stops: bool = False
    risk_warnings: bool = True
    whale_battles: bool = False
    rug_pull_warnings: bool = True


class ProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=40)
    username: str | None = Field(default=None, max_length=20)
    bio: str | None = Field(default=None, max_length=160)
    avatar_style: str | None = Field(default=None, max_length=20)
    accent_color: str | None = Field(default=None, max_length=20)
    theme: str | None = Field(default=None, max_length=20)
    timezone: str | None = Field(default=None, max_length=64)


def _pepper() -> bytes:
    value = os.getenv("AUTH_TOKEN_PEPPER", "")
    if len(value) < 32:
        raise HTTPException(status_code=503, detail="Account security is not configured")
    return value.encode("utf-8")


def _csrf_secret() -> bytes:
    value = os.getenv("AUTH_CSRF_SECRET", "")
    if len(value) < 32:
        raise HTTPException(status_code=503, detail="Account security is not configured")
    return value.encode("utf-8")


def _digest(value: str) -> bytes:
    return hmac.new(_pepper(), value.encode("utf-8"), hashlib.sha256).digest()


def _email_key(email: str) -> str:
    return hmac.new(_pepper(), email.encode("utf-8"), hashlib.sha256).hexdigest()


def _db():
    if not DATABASE_URL:
        raise HTTPException(status_code=503, detail="Account service is temporarily unavailable")
    return psycopg.connect(DATABASE_URL, connect_timeout=4)


def _audit(conn, event: str, outcome: str, email: str, metadata: dict | None = None):
    safe = {"email_key": _email_key(email)}
    if metadata:
        safe.update(metadata)
    conn.execute(
        """INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
           VALUES(NULL,%s,%s,%s)""",
        (event, outcome, Jsonb(safe)),
    )


def _rate_limited(conn, event: str, email: str) -> bool:
    key = _email_key(email)
    row = conn.execute(
        """SELECT count(*) FROM app_security_audit
           WHERE event_type=%s AND metadata->>'email_key'=%s
             AND occurred_at > now() - interval '15 minutes'
             AND (
               outcome='failure'
               OR (event_type IN ('auth_resend','auth_reset') AND outcome='notice')
               OR (event_type='auth_signup' AND outcome='blocked')
             )""",
        (event, key),
    ).fetchone()
    return int(row[0]) >= 8


def _send_email(to_email: str, subject: str, text_body: str):
    brevo_key = os.getenv("BREVO_API_KEY", "").strip()
    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    from_email = os.getenv("AUTH_FROM_EMAIL", "").strip()
    if not from_email or not (brevo_key or resend_key):
        raise RuntimeError("Email delivery is not configured")

    providers = []
    if brevo_key:
        providers.append(("Brevo", "https://api.brevo.com/v3/smtp/email", {
            "sender": {"name": "Obsidian", "email": from_email},
            "to": [{"email": to_email}],
            "subject": subject,
            "textContent": text_body,
        }, {"api-key": brevo_key, "Accept": "application/json"}))
    if resend_key:
        providers.append(("Resend", "https://api.resend.com/emails", {
            "from": from_email,
            "to": [to_email],
            "subject": subject,
            "text": text_body,
        }, {"Authorization": "Bearer " + resend_key, "Accept": "application/json"}))

    failures = []
    for provider, endpoint, payload, extra_headers in providers:
        request = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                **extra_headers,
                "Content-Type": "application/json",
                "User-Agent": "Obsidian-Account-Service/1.0",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=10) as response:
                if 200 <= response.status < 300:
                    logger.info("%s accepted account email", provider)
                    return
                failures.append(f"{provider}:HTTP_{response.status}")
                logger.error("%s email request returned HTTP %s", provider, response.status)
        except HTTPError as exc:
            failures.append(f"{provider}:HTTP_{exc.code}")
            # Never log provider response bodies, API keys, message contents, or tokens.
            logger.error("%s rejected email request: HTTP %s", provider, exc.code)
        except (URLError, TimeoutError) as exc:
            failures.append(f"{provider}:CONNECTION_{type(exc).__name__}")
            logger.error("%s email connection failed: %s", provider, type(exc).__name__)

    logger.error("All configured email providers failed: %s", ",".join(failures))
    raise RuntimeError("Email delivery failed")


def _issue_email_token(conn, user_id: str, purpose: str, minutes: int) -> str:
    # Only the newest outstanding code for a purpose remains valid.
    conn.execute(
        """UPDATE app_email_tokens SET consumed_at=now()
           WHERE user_id=%s AND purpose=%s AND consumed_at IS NULL""",
        (user_id, purpose),
    )
    raw = secrets.token_urlsafe(32)
    conn.execute(
        """INSERT INTO app_email_tokens(id,user_id,purpose,token_hash,expires_at)
           VALUES(%s,%s,%s,%s,now() + (%s * interval '1 minute'))""",
        (str(uuid.uuid4()), user_id, purpose, _digest(raw), minutes),
    )
    return raw


def _set_session(response: JSONResponse, raw_session: str):
    csrf = hmac.new(_csrf_secret(), raw_session.encode("utf-8"), hashlib.sha256).hexdigest()
    secure = os.getenv("APP_ENV", "production").lower() != "development"
    response.set_cookie(
        SESSION_COOKIE, raw_session, max_age=SESSION_SECONDS, httponly=True,
        secure=secure, samesite="lax", path="/",
    )
    response.set_cookie(
        CSRF_COOKIE, csrf, max_age=SESSION_SECONDS, httponly=False,
        secure=secure, samesite="lax", path="/",
    )


def _is_owner_email(email: str) -> bool:
    configured = os.getenv("OBSIDIAN_OWNER_EMAIL", "").strip().lower()
    return bool(configured and hmac.compare_digest(email.strip().lower(), configured))


def _current_user(request: FastAPIRequest):
    raw = request.cookies.get(SESSION_COOKIE, "")
    if not raw:
        raise HTTPException(status_code=401, detail="Authentication required")
    with _db() as conn:
        row = conn.execute(
            """SELECT u.id,u.email,u.status,u.email_verified_at,s.id
               FROM app_sessions s JOIN app_users u ON u.id=s.user_id
               WHERE s.token_hash=%s AND s.revoked_at IS NULL
                 AND s.expires_at > now()
                 AND s.last_seen_at > now() - interval '30 days'
                 AND u.status='active'""",
            (_digest(raw),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Authentication required")
        conn.execute("UPDATE app_sessions SET last_seen_at=now() WHERE id=%s", (row[4],))
        return {"id": str(row[0]), "email": row[1], "status": row[2], "session_id": str(row[4]),
                "is_owner": _is_owner_email(row[1])}


def _require_csrf(request: FastAPIRequest, supplied: str | None):
    raw = request.cookies.get(SESSION_COOKIE, "")
    cookie = request.cookies.get(CSRF_COOKIE, "")
    if not raw or not cookie or not supplied:
        raise HTTPException(status_code=403, detail="Request verification failed")
    expected = hmac.new(_csrf_secret(), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    if not (hmac.compare_digest(cookie, expected) and hmac.compare_digest(supplied, expected)):
        raise HTTPException(status_code=403, detail="Request verification failed")


@router.post("/signup")
def signup(body: SignupBody):
    if os.getenv("AUTH_REGISTRATION_ENABLED", "true").lower() != "true":
        raise HTTPException(status_code=503, detail="Registration is not open yet")
    email = body.email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    _pepper()
    _csrf_secret()
    verification_required = False  # Obsidian accounts use email + password; no email verification code is required.
    email_delivery_ready = bool(
        (os.getenv("BREVO_API_KEY", "").strip() or os.getenv("RESEND_API_KEY", "").strip())
        and os.getenv("AUTH_FROM_EMAIL", "").strip()
    )
    if verification_required and not email_delivery_ready:
        raise HTTPException(status_code=503, detail="Required email verification is not configured")
    if len(body.password) < 12 or not re.search(r"[A-Za-z]", body.password) or not re.search(r"\d", body.password):
        raise HTTPException(status_code=400, detail="Password must be at least 12 characters and include letters and numbers")
    referral_code = (body.referral_code or "").strip().upper()
    if referral_code and len(referral_code) < 4:
        raise HTTPException(status_code=400, detail="Referral code must be at least 4 characters, or leave it blank")
    user_id = str(uuid.uuid4())
    raw_token = None
    with _db() as conn:
        if _rate_limited(conn, "auth_signup", email):
            raise HTTPException(status_code=429, detail="Please wait before trying again")
        password_hash = PASSWORDS.hash(body.password)
        initial_status = "pending_email" if verification_required else "active"
        inserted = conn.execute(
            """INSERT INTO app_users(id,email,password_hash,status,email_verified_at)
               VALUES(%s,%s,%s,%s,CASE WHEN %s THEN NULL ELSE now() END)
               ON CONFLICT DO NOTHING RETURNING id""",
            (user_id, email, password_hash, initial_status, verification_required),
        ).fetchone()
        _audit(conn, "auth_signup", "notice" if inserted else "blocked", email)
        if inserted:
            if verification_required:
                raw_token = _issue_email_token(conn, user_id, "verify_email", 1440)
            if referral_code:
                referral = conn.execute(
                    "SELECT user_id FROM app_referral_codes WHERE upper(code)=%s AND active=TRUE",
                    (referral_code,),
                ).fetchone()
                if referral and str(referral[0]) != user_id:
                    conn.execute(
                        """INSERT INTO app_referral_attributions(referrer_user_id,referred_user_id,referral_code)
                           VALUES(%s,%s,%s) ON CONFLICT(referred_user_id) DO NOTHING""",
                        (referral[0], user_id, referral_code),
                    )
        else:
            # A previous signup may have created the pending account but failed
            # while delivering its verification email. Let the same owner retry
            # signup to receive a fresh code without creating a duplicate account.
            pending = conn.execute(
                "SELECT id FROM app_users WHERE lower(email)=%s AND status='pending_email'",
                (email,),
            ).fetchone()
            if pending:
                if verification_required:
                    raw_token = _issue_email_token(conn, str(pending[0]), "verify_email", 1440)
                else:
                    conn.execute(
                        """UPDATE app_users SET password_hash=%s,status='active',
                           email_verified_at=now(),updated_at=now() WHERE id=%s AND status='pending_email'""",
                        (password_hash, pending[0]),
                    )
    if raw_token:
        try:
            _send_email(email, "Verify your Obsidian account",
                        "Your Obsidian verification code is:\n\n" + raw_token +
                        "\n\nThis code expires in 24 hours. If you did not request this, ignore this email.")
        except RuntimeError:
            raise HTTPException(status_code=503, detail="We couldn't send the verification email. Please try again later")
    return {
        "ok": True,
        "verification_required": verification_required,
        "message": (
            "Your account is ready. Sign in with your email and password."
            if not verification_required
            else "If this address can be registered, a verification email will be sent."
        ),
    }


@router.post("/resend-verification")
def resend_verification(body: EmailBody):
    email = body.email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return {"ok": True, "message": "If the account needs verification, an email will be sent."}
    _pepper()
    raw_token = None
    with _db() as conn:
        if not _rate_limited(conn, "auth_resend", email):
            row = conn.execute(
                "SELECT id FROM app_users WHERE lower(email)=%s AND status='pending_email'",
                (email,),
            ).fetchone()
            if row:
                raw_token = _issue_email_token(conn, str(row[0]), "verify_email", 1440)
            _audit(conn, "auth_resend", "notice", email)
    if raw_token:
        try:
            _send_email(email, "Verify your Obsidian account",
                        "Your Obsidian verification code is:\n\n" + raw_token +
                        "\n\nThis code expires in 24 hours.")
        except RuntimeError:
            raise HTTPException(status_code=503, detail="We couldn't send the verification email. Please try again later")
    return {"ok": True, "message": "If the account needs verification, an email will be sent."}


@router.post("/verify-email")
def verify_email(body: TokenBody):
    _pepper()
    with _db() as conn:
        row = conn.execute(
            """SELECT id,user_id FROM app_email_tokens
               WHERE token_hash=%s AND purpose='verify_email'
                 AND consumed_at IS NULL AND expires_at > now()
               FOR UPDATE""",
            (_digest(body.token),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="Verification code is invalid or expired")
        conn.execute("UPDATE app_email_tokens SET consumed_at=now() WHERE id=%s", (row[0],))
        conn.execute(
            """UPDATE app_users SET status='active',email_verified_at=now(),updated_at=now()
               WHERE id=%s AND status='pending_email'""",
            (row[1],),
        )
    return {"ok": True, "message": "Email verified. You can now sign in."}


@router.post("/login")
def login(body: LoginBody):
    email = body.email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    _pepper()
    _csrf_secret()
    login_failed = False
    login_pending = False
    raw_session = None
    user_id = None
    challenge = None
    with _db() as conn:
        if _rate_limited(conn, "auth_login", email):
            raise HTTPException(status_code=429, detail="Too many attempts. Please wait and try again.")
        row = conn.execute(
            "SELECT id,password_hash,status,email_verified_at,mfa_enabled FROM app_users WHERE lower(email)=%s",
            (email,),
        ).fetchone()
        valid = False
        if row:
            try:
                valid = PASSWORDS.verify(row[1], body.password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                valid = False
        verification_required = os.getenv("AUTH_EMAIL_VERIFICATION_REQUIRED", "false").strip().lower() == "true"
        login_pending = bool(valid and row and row[2] == "pending_email" and verification_required)
        accepted = bool(
            valid and row and (
                (row[2] == "active" and (row[3] is not None or not verification_required))
                or (row[2] == "pending_email" and not verification_required)
            )
        )
        if accepted and row[2] == "pending_email":
            conn.execute(
                """UPDATE app_users SET status='active',email_verified_at=COALESCE(email_verified_at,now()),
                   updated_at=now() WHERE id=%s AND status='pending_email'""",
                (row[0],),
            )
        if not accepted:
            _audit(conn, "auth_login", "failure", email)
            login_failed = not login_pending
        elif row[4]:
            challenge = secrets.token_urlsafe(32)
            conn.execute(
                """INSERT INTO app_mfa_challenges(id,user_id,challenge_hash,expires_at)
                   VALUES(%s,%s,%s,now() + interval '5 minutes')""",
                (str(uuid.uuid4()), str(row[0]), _digest(challenge)),
            )
            _audit(conn, "auth_login", "notice", email, {"mfa_required": True})
        else:
            _audit(conn, "auth_login", "success", email)
            user_id = str(row[0])
            raw_session = secrets.token_urlsafe(48)
            conn.execute(
                """INSERT INTO app_sessions(id,user_id,token_hash,expires_at)
                   VALUES(%s,%s,%s,now() + interval '30 days')""",
                (str(uuid.uuid4()), user_id, _digest(raw_session)),
            )
            conn.execute("UPDATE app_users SET last_login_at=now(),updated_at=now() WHERE id=%s", (user_id,))
    if login_pending:
        raise HTTPException(
            status_code=403,
            detail="Your email is not verified yet. Use Resend verification in the sign-in window to get a fresh code.",
        )
    if login_failed:
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    if challenge:
        return {"ok": True, "mfa_required": True, "challenge": challenge, "expires_in": 300}
    if raw_session is None or user_id is None:
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    response = JSONResponse({"ok": True, "user": {"id": user_id, "email": email}})
    _set_session(response, raw_session)
    return response

@router.get("/me")
def me(request: FastAPIRequest):
    user = _current_user(request)
    return {"ok": True, "user": user}


def _profile_row(conn, user):
    conn.execute(
        """INSERT INTO app_user_profiles(user_id,display_name)
           VALUES(%s,%s) ON CONFLICT(user_id) DO NOTHING""",
        (user["id"], user["email"].split("@", 1)[0][:40]),
    )
    row = conn.execute(
        """SELECT display_name,username,bio,avatar_style,accent_color,theme,
                  timezone,created_at,updated_at
           FROM app_user_profiles WHERE user_id=%s""",
        (user["id"],),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=503, detail="Your profile is temporarily unavailable")
    return {
        "display_name": row[0], "username": row[1], "bio": row[2],
        "avatar_style": row[3], "accent_color": row[4], "theme": row[5],
        "timezone": row[6],
        "created_at": row[7].isoformat() if row[7] else None,
        "updated_at": row[8].isoformat() if row[8] else None,
    }


@router.get("/profile")
def get_private_profile(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        profile = _profile_row(conn, user)
    return {"ok": True, "profile": profile, "email": user["email"], "email_editable": False,
            "visibility": "private", "is_owner": user["is_owner"]}


@router.patch("/profile")
def update_private_profile(
    body: ProfileUpdate,
    request: FastAPIRequest,
    x_csrf_token: str | None = Header(default=None),
):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    updates = body.dict(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Choose at least one profile setting to update")
    if "display_name" in updates:
        value = (updates["display_name"] or "").strip()
        if not value:
            raise HTTPException(status_code=400, detail="Display name cannot be empty")
        updates["display_name"] = value
    if "username" in updates:
        value = (updates["username"] or "").strip().lower()
        if value and not re.fullmatch(r"[a-z0-9_]{3,20}", value):
            raise HTTPException(status_code=400, detail="Username must be 3–20 characters using letters, numbers, or underscores")
        if value in {"admin", "support", "help", "obsidian", "security", "root", "owner"}:
            raise HTTPException(status_code=400, detail="That username is reserved")
        updates["username"] = value or None
    if "bio" in updates:
        updates["bio"] = (updates["bio"] or "").strip()
    allowed = {
        "avatar_style": {"obsidian", "cyan", "emerald", "violet", "amber", "rose"},
        "accent_color": {"cyan", "mint", "violet", "amber", "rose"},
        "theme": {"obsidian", "midnight", "emerald", "violet"},
    }
    for field, choices in allowed.items():
        if field in updates and updates[field] not in choices:
            raise HTTPException(status_code=400, detail="Choose an available " + field.replace("_", " "))
    if "timezone" in updates:
        zone = (updates["timezone"] or "").strip()
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise HTTPException(status_code=400, detail="Choose a valid time zone") from None
        updates["timezone"] = zone
    columns = list(updates)
    assignments = ", ".join(column + "=%s" for column in columns)
    try:
        with _db() as conn:
            _profile_row(conn, user)
            conn.execute(
                "UPDATE app_user_profiles SET " + assignments + ",updated_at=now() WHERE user_id=%s",
                tuple(updates[column] for column in columns) + (user["id"],),
            )
            profile = _profile_row(conn, user)
    except UniqueViolation:
        raise HTTPException(status_code=409, detail="That username is already in use") from None
    return {"ok": True, "profile": profile, "email": user["email"],
            "email_editable": False, "visibility": "private", "is_owner": user["is_owner"]}


@router.get("/notification-preferences")
def get_notification_preferences(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        conn.execute("""ALTER TABLE app_user_profiles ADD COLUMN IF NOT EXISTS notification_preferences JSONB NOT NULL DEFAULT '{"master_enabled":true,"market_btc":true,"market_eth":false,"market_sol":false,"market_xrp":false,"market_doge":false,"market_bnb":false,"market_hype":false,"market_gold":false,"market_silver":false,"market_5m":true,"market_15m":true,"buy_sell_confirmations":true,"entries_exits":true,"snipes_scalps":false,"reversals_failed_retests":true,"flip_alerts":true,"major_sweeps":false,"large_trades":false,"whale_activity":false,"whale_battles":false,"rug_pull_warnings":true,"book_walls":false,"targets_stops":false,"risk_warnings":true}'::jsonb""")
        conn.execute(
            "INSERT INTO app_user_profiles(user_id,display_name) VALUES(%s,%s) ON CONFLICT(user_id) DO NOTHING",
            (user["id"], user["email"].split("@", 1)[0][:40]),
        )
        row = conn.execute(
            "SELECT notification_preferences FROM app_user_profiles WHERE user_id=%s",
            (user["id"],),
        ).fetchone()
    defaults = NotificationPreferences().dict()
    stored = row[0] if row and isinstance(row[0], dict) else {}
    defaults.update({k: v for k, v in stored.items() if k in defaults and isinstance(v, bool)})
    return {"ok": True, "preferences": defaults}


@router.put("/notification-preferences")
def update_notification_preferences(
    body: NotificationPreferences,
    request: FastAPIRequest,
    x_csrf_token: str | None = Header(default=None),
):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    preferences = body.dict()
    with _db() as conn:
        conn.execute("""ALTER TABLE app_user_profiles ADD COLUMN IF NOT EXISTS notification_preferences JSONB NOT NULL DEFAULT '{"master_enabled":true,"market_btc":true,"market_eth":false,"market_sol":false,"market_xrp":false,"market_doge":false,"market_bnb":false,"market_hype":false,"market_gold":false,"market_silver":false,"market_5m":true,"market_15m":true,"buy_sell_confirmations":true,"entries_exits":true,"snipes_scalps":true,"reversals_failed_retests":true,"flip_alerts":true,"major_sweeps":true,"large_trades":true,"whale_activity":true,"book_walls":true,"targets_stops":true,"risk_warnings":true}'::jsonb""")
        conn.execute(
            "INSERT INTO app_user_profiles(user_id,display_name) VALUES(%s,%s) ON CONFLICT(user_id) DO NOTHING",
            (user["id"], user["email"].split("@", 1)[0][:40]),
        )
        conn.execute(
            "UPDATE app_user_profiles SET notification_preferences=%s,updated_at=now() WHERE user_id=%s",
            (Jsonb(preferences), user["id"]),
        )
    return {"ok": True, "preferences": preferences}


@router.get("/sessions")
def list_sessions(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        rows = conn.execute(
            """SELECT id,created_at,last_seen_at,expires_at
               FROM app_sessions
               WHERE user_id=%s AND revoked_at IS NULL AND expires_at > now()
                 AND last_seen_at > now() - interval '30 days'
               ORDER BY last_seen_at DESC LIMIT 20""",
            (user["id"],),
        ).fetchall()
    return {
        "ok": True,
        "sessions": [
            {
                "id": str(row[0]),
                "created_at": row[1].isoformat(),
                "last_seen_at": row[2].isoformat(),
                "expires_at": row[3].isoformat(),
                "current": str(row[0]) == user["session_id"],
            }
            for row in rows
        ],
    }


@router.post("/sessions/{session_id}/revoke")
def revoke_session(
    session_id: str,
    request: FastAPIRequest,
    x_csrf_token: str | None = Header(default=None),
):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    try:
        target = str(uuid.UUID(session_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Session not found") from None
    with _db() as conn:
        result = conn.execute(
            """UPDATE app_sessions SET revoked_at=now()
               WHERE id=%s AND user_id=%s AND revoked_at IS NULL""",
            (target, user["id"]),
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=404, detail="Session not found")
        _audit(conn, "session_revoked", "success", user["email"])
    response = JSONResponse({"ok": True, "message": "Session signed out."})
    if target == user["session_id"]:
        response.delete_cookie(SESSION_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=True, samesite="lax")
        response.delete_cookie(CSRF_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=False, samesite="lax")
    return response


@router.post("/sessions/revoke-all")
def revoke_all_sessions(request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    with _db() as conn:
        conn.execute(
            "UPDATE app_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL",
            (user["id"],),
        )
        _audit(conn, "sessions_revoked_all", "success", user["email"])
    response = JSONResponse({"ok": True, "message": "All sessions have been signed out."})
    response.delete_cookie(SESSION_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=False, samesite="lax")
    return response


@router.post("/logout")
def logout(request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    raw = request.cookies.get(SESSION_COOKIE, "")
    with _db() as conn:
        conn.execute(
            "UPDATE app_sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL",
            (_digest(raw),),
        )
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=False, samesite="lax")
    return response


@router.post("/password-reset/request")
def request_password_reset(body: EmailBody):
    email = body.email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return {"ok": True, "message": "If an active account exists, reset instructions will be sent."}
    _pepper()
    raw_token = None
    with _db() as conn:
        if not _rate_limited(conn, "auth_reset", email):
            row = conn.execute(
                "SELECT id FROM app_users WHERE lower(email)=%s AND status='active'",
                (email,),
            ).fetchone()
            if row:
                raw_token = _issue_email_token(conn, str(row[0]), "reset_password", 30)
            _audit(conn, "auth_reset", "notice", email)
    if raw_token:
        try:
            _send_email(email, "Reset your Obsidian password",
                        "Your password reset code is:\n\n" + raw_token +
                        "\n\nThis code expires in 30 minutes. If you did not request this, ignore this email.")
        except RuntimeError:
            pass
    return {"ok": True, "message": "If an active account exists, reset instructions will be sent."}


@router.post("/password-reset/confirm")
def confirm_password_reset(body: ResetBody):
    _pepper()
    if not re.search(r"[A-Za-z]", body.password) or not re.search(r"\d", body.password):
        raise HTTPException(status_code=400, detail="Password must be at least 12 characters and include letters and numbers")
    with _db() as conn:
        row = conn.execute(
            """SELECT id,user_id FROM app_email_tokens
               WHERE token_hash=%s AND purpose='reset_password'
                 AND consumed_at IS NULL AND expires_at > now()
               FOR UPDATE""",
            (_digest(body.token),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="Reset code is invalid or expired")
        conn.execute("UPDATE app_email_tokens SET consumed_at=now() WHERE id=%s", (row[0],))
        conn.execute(
            "UPDATE app_users SET password_hash=%s,updated_at=now() WHERE id=%s",
            (PASSWORDS.hash(body.password), row[1]),
        )
        conn.execute(
            "UPDATE app_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL",
            (row[1],),
        )
    return {"ok": True, "message": "Password updated. Please sign in again."}



def _mfa_cipher():
    raw = os.getenv("AUTH_MFA_ENCRYPTION_KEY", "").strip()
    if not raw:
        raise HTTPException(status_code=503, detail="Multi-factor security is not configured")
    try:
        key = raw.encode("ascii")
        Fernet(key)
        return Fernet(key)
    except Exception:
        raise HTTPException(status_code=503, detail="Multi-factor security is not configured") from None


def _totp(secret: bytes, at: int | None = None) -> str:
    counter = int((at if at is not None else time.time()) // 30)
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{number:06d}"


def _matching_totp_step(secret: bytes, supplied: str) -> int | None:
    code = supplied.strip()
    if not re.fullmatch(r"\d{6}", code):
        return None
    now = int(time.time())
    for shift in (-30, 0, 30):
        step = (now + shift) // 30
        if hmac.compare_digest(_totp(secret, now + shift), code):
            return step
    return None


def _verify_totp(secret: bytes, supplied: str) -> bool:
    return _matching_totp_step(secret, supplied) is not None


def _new_session(conn, user_id: str, email: str):
    raw_session = secrets.token_urlsafe(48)
    conn.execute(
        """INSERT INTO app_sessions(id,user_id,token_hash,expires_at)
           VALUES(%s,%s,%s,now() + interval '30 days')""",
        (str(uuid.uuid4()), user_id, _digest(raw_session)),
    )
    conn.execute("UPDATE app_users SET last_login_at=now(),updated_at=now() WHERE id=%s", (user_id,))
    return raw_session


@router.post("/mfa/recovery/request")
def mfa_recovery_request(body: LoginBody):
    """Start an email-verified MFA reset after rechecking the account password."""
    email = body.email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        return {"ok": True, "message": "If the account qualifies, a reset code will be emailed."}
    _pepper()
    raw_token = None
    with _db() as conn:
        if _rate_limited(conn, "mfa_recovery_request", email):
            raise HTTPException(status_code=429, detail="Too many attempts. Please wait and try again.")
        row = conn.execute(
            "SELECT id,password_hash,status,email_verified_at,mfa_enabled FROM app_users WHERE lower(email)=%s",
            (email,),
        ).fetchone()
        valid = False
        if row:
            try:
                valid = PASSWORDS.verify(row[1], body.password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                valid = False
        if valid and row[2] == "active" and row[3] is not None and row[4]:
            raw_token = _issue_email_token(conn, str(row[0]), "reset_mfa", 10)
            _audit(conn, "mfa_recovery_request", "notice", email)
        else:
            _audit(conn, "mfa_recovery_request", "blocked", email)
    if raw_token:
        try:
            _send_email(email, "Reset your Obsidian authenticator",
                        "Your Obsidian authenticator reset code is:\n\n" + raw_token +
                        "\n\nThis code expires in 10 minutes. Enter it on the Obsidian sign-in screen. "
                        "Your authenticator will remain enabled unless this code is used. If you did not request this, ignore this email.")
        except RuntimeError:
            raise HTTPException(status_code=503, detail="We couldn't send the reset email. Please try again later")
    return {"ok": True, "message": "If the account qualifies, a reset code will be emailed."}


@router.post("/mfa/recovery/confirm")
def mfa_recovery_confirm(body: MfaRecoveryConfirmBody):
    """Consume the short-lived email code and clear the unusable MFA enrollment."""
    _pepper()
    with _db() as conn:
        row = conn.execute(
            """SELECT t.id,t.user_id,u.email FROM app_email_tokens t
               JOIN app_users u ON u.id=t.user_id
               WHERE t.token_hash=%s AND t.purpose='reset_mfa'
                 AND t.consumed_at IS NULL AND t.expires_at > now()
                 AND u.status='active' AND u.email_verified_at IS NOT NULL
               FOR UPDATE OF t,u""",
            (_digest(body.token),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="Reset code is invalid or expired")
        conn.execute("UPDATE app_email_tokens SET consumed_at=now() WHERE id=%s", (row[0],))
        conn.execute(
            """UPDATE app_users SET mfa_enabled=FALSE,mfa_secret_ciphertext=NULL,
               mfa_secret_key_version=NULL,mfa_last_used_step=NULL,updated_at=now()
               WHERE id=%s""",
            (row[1],),
        )
        conn.execute("DELETE FROM app_mfa_recovery_codes WHERE user_id=%s", (row[1],))
        conn.execute("DELETE FROM app_mfa_pending_enrollment WHERE user_id=%s", (row[1],))
        conn.execute("UPDATE app_mfa_challenges SET consumed_at=now() WHERE user_id=%s AND consumed_at IS NULL", (row[1],))
        conn.execute("UPDATE app_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL", (row[1],))
        _audit(conn, "mfa_recovered_by_email", "success", row[2])
    return {"ok": True, "message": "Authenticator reset. Sign in again, then set it up only if you want to."}


@router.get("/mfa/status")
def mfa_status(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        row = conn.execute("SELECT mfa_enabled FROM app_users WHERE id=%s", (user["id"],)).fetchone()
    return {"ok": True, "enabled": bool(row and row[0])}

@router.post("/mfa/enroll/start")
def mfa_enroll_start(request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    cipher = _mfa_cipher()
    secret = secrets.token_bytes(20)
    encrypted = cipher.encrypt(secret)
    with _db() as conn:
        conn.execute(
            """INSERT INTO app_mfa_pending_enrollment(user_id,secret_ciphertext,key_version,expires_at)
               VALUES(%s,%s,'v1',now() + interval '10 minutes')
               ON CONFLICT(user_id) DO UPDATE SET secret_ciphertext=EXCLUDED.secret_ciphertext,
                 key_version='v1',created_at=now(),expires_at=EXCLUDED.expires_at""",
            (user["id"], encrypted),
        )
        _audit(conn, "mfa_enrollment_started", "notice", user["email"])
    encoded = base64.b32encode(secret).decode("ascii").rstrip("=")
    uri = "otpauth://totp/Obsidian:" + user["email"] + "?secret=" + encoded + "&issuer=Obsidian&algorithm=SHA1&digits=6&period=30"
    return {"ok": True, "secret": encoded, "otpauth_uri": uri, "expires_in": 600}


@router.post("/mfa/enroll/confirm")
def mfa_enroll_confirm(body: TotpBody, request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    cipher = _mfa_cipher()
    with _db() as conn:
        row = conn.execute(
            """SELECT secret_ciphertext FROM app_mfa_pending_enrollment
               WHERE user_id=%s AND expires_at > now() FOR UPDATE""",
            (user["id"],),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="MFA setup expired. Start again.")
        try:
            secret = cipher.decrypt(bytes(row[0]))
        except (InvalidToken, ValueError):
            raise HTTPException(status_code=503, detail="MFA setup could not be verified") from None
        matched_step = _matching_totp_step(secret, body.code)
        if matched_step is None:
            _audit(conn, "mfa_enrollment_confirm", "failure", user["email"])
            raise HTTPException(status_code=400, detail="That code is not valid. Try the current code in your authenticator app.")
        conn.execute(
            """UPDATE app_users SET mfa_enabled=TRUE,mfa_secret_ciphertext=%s,
               mfa_secret_key_version='v1',mfa_last_used_step=%s,updated_at=now() WHERE id=%s""",
            (cipher.encrypt(secret), matched_step, user["id"]),
        )
        conn.execute("DELETE FROM app_mfa_pending_enrollment WHERE user_id=%s", (user["id"],))
        conn.execute("DELETE FROM app_mfa_recovery_codes WHERE user_id=%s", (user["id"],))
        recovery = [secrets.token_urlsafe(9) for _ in range(10)]
        for code in recovery:
            conn.execute(
                "INSERT INTO app_mfa_recovery_codes(id,user_id,code_hash) VALUES(%s,%s,%s)",
                (str(uuid.uuid4()), user["id"], _digest(code)),
            )
        _audit(conn, "mfa_enabled", "success", user["email"])
    return {"ok": True, "recovery_codes": recovery, "message": "Save these recovery codes now. They are shown only once."}


@router.post("/mfa/verify")
def mfa_verify(body: MfaChallengeBody):
    _pepper()
    _csrf_secret()
    cipher = _mfa_cipher()
    raw_session = None
    email = ""
    with _db() as conn:
        row = conn.execute(
            """SELECT c.id,c.user_id,c.attempts,u.email,u.mfa_secret_ciphertext,u.mfa_last_used_step
               FROM app_mfa_challenges c JOIN app_users u ON u.id=c.user_id
               WHERE c.challenge_hash=%s AND c.consumed_at IS NULL
                 AND c.expires_at > now() AND c.attempts < 5
                 AND u.status='active' AND u.mfa_enabled=TRUE
               FOR UPDATE OF c""",
            (_digest(body.challenge),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Verification challenge expired or invalid")
        email = row[3]
        conn.execute("UPDATE app_mfa_challenges SET attempts=attempts+1 WHERE id=%s", (row[0],))
        code = body.code.strip()
        valid = False
        if re.fullmatch(r"\d{6}", code):
            try:
                secret = cipher.decrypt(bytes(row[4]))
                matched_step = _matching_totp_step(secret, code)
                if matched_step is not None and (row[5] is None or matched_step > int(row[5])):
                    updated = conn.execute(
                        "UPDATE app_users SET mfa_last_used_step=%s WHERE id=%s AND (mfa_last_used_step IS NULL OR mfa_last_used_step < %s)",
                        (matched_step, row[1], matched_step),
                    ).rowcount
                    valid = updated == 1
            except (InvalidToken, ValueError):
                valid = False
        if not valid and re.fullmatch(r"[A-Za-z0-9_-]{10,32}", code):
            recovery_row = conn.execute(
                """SELECT id FROM app_mfa_recovery_codes
                   WHERE user_id=%s AND code_hash=%s AND used_at IS NULL FOR UPDATE""",
                (row[1], _digest(code)),
            ).fetchone()
            if recovery_row:
                conn.execute("UPDATE app_mfa_recovery_codes SET used_at=now() WHERE id=%s", (recovery_row[0],))
                valid = True
        if not valid:
            _audit(conn, "mfa_login", "failure", email)
            if int(row[2]) + 1 >= 5:
                conn.execute("UPDATE app_mfa_challenges SET consumed_at=now() WHERE id=%s", (row[0],))
        else:
            conn.execute("UPDATE app_mfa_challenges SET consumed_at=now() WHERE id=%s", (row[0],))
            _audit(conn, "mfa_login", "success", email)
            raw_session = _new_session(conn, str(row[1]), email)
    if raw_session is None:
        raise HTTPException(status_code=401, detail="Verification code is incorrect")
    response = JSONResponse({"ok": True, "user": {"email": email}})
    _set_session(response, raw_session)
    return response


@router.post("/mfa/disable")
def mfa_disable(body: TotpBody, request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    cipher = _mfa_cipher()
    with _db() as conn:
        row = conn.execute(
            "SELECT mfa_secret_ciphertext FROM app_users WHERE id=%s AND mfa_enabled=TRUE FOR UPDATE",
            (user["id"],),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="Multi-factor authentication is not enabled")
        try:
            secret = cipher.decrypt(bytes(row[0]))
        except (InvalidToken, ValueError):
            raise HTTPException(status_code=503, detail="MFA could not be verified") from None
        if not _verify_totp(secret, body.code):
            _audit(conn, "mfa_disable", "failure", user["email"])
            raise HTTPException(status_code=401, detail="Authenticator code is incorrect")
        conn.execute(
            """UPDATE app_users SET mfa_enabled=FALSE,mfa_secret_ciphertext=NULL,
               mfa_secret_key_version=NULL,updated_at=now() WHERE id=%s""",
            (user["id"],),
        )
        conn.execute("DELETE FROM app_mfa_recovery_codes WHERE user_id=%s", (user["id"],))
        conn.execute("UPDATE app_sessions SET revoked_at=now() WHERE user_id=%s", (user["id"],))
        _audit(conn, "mfa_disabled", "success", user["email"])
    response = JSONResponse({"ok": True, "message": "Multi-factor authentication disabled. Sign in again."})
    response.delete_cookie(SESSION_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=os.getenv("APP_ENV", "production").lower() != "development", httponly=False, samesite="lax")
    return response


@router.get("/config-status")
def account_config_status():
    try:
        _mfa_cipher()
        mfa_ready = True
    except HTTPException:
        mfa_ready = False
    return {
        "registration_enabled": os.getenv("AUTH_REGISTRATION_ENABLED", "false").lower() == "true",
        "password_protection_ready": len(os.getenv("AUTH_TOKEN_PEPPER", "").strip()) >= 32,
        "csrf_protection_ready": len(os.getenv("AUTH_CSRF_SECRET", "").strip()) >= 32,
        "email_verification_ready": bool((os.getenv("BREVO_API_KEY", "").strip() or os.getenv("RESEND_API_KEY", "").strip()) and os.getenv("AUTH_FROM_EMAIL", "").strip()),
        "authenticator_encryption_ready": mfa_ready,
        "google_signin_ready": bool(os.getenv("GOOGLE_CLIENT_ID", "").strip() and os.getenv("GOOGLE_CLIENT_SECRET", "").strip() and os.getenv("GOOGLE_REDIRECT_URI", "").strip()),
    }


# Google OpenID Connect. Only verified Google email identities are accepted.
GOOGLE_STATE_COOKIE = "obsidian_google_state"


def _google_config():
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip()
    if not client_id or not client_secret or not redirect_uri:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured yet")
    if not redirect_uri.startswith("https://") and not (
        os.getenv("APP_ENV", "production").lower() == "development"
        and redirect_uri.startswith("http://localhost")
    ):
        raise HTTPException(status_code=503, detail="Google sign-in requires a secure HTTPS callback")
    return client_id, client_secret, redirect_uri


@router.get("/google/start")
def google_start():
    try:
        client_id, _client_secret, redirect_uri = _google_config()
    except HTTPException:
        return RedirectResponse("/?auth_error=google_not_configured", status_code=303)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    secure = os.getenv("APP_ENV", "production").lower() != "development"
    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }),
        status_code=302,
    )
    response.set_cookie(
        GOOGLE_STATE_COOKIE, state + "." + nonce + "." + verifier,
        max_age=600, httponly=True, secure=secure, samesite="lax", path="/",
    )
    return response


@router.get("/google/callback")
def google_callback(request: FastAPIRequest):
    query = request.scope.get("state", {}).get("original_auth_query", {})
    code = str(query.get("code", ""))
    state = str(query.get("state", ""))
    error = str(query.get("error", ""))
    client_id, client_secret, redirect_uri = _google_config()
    saved = request.cookies.get(GOOGLE_STATE_COOKIE, "")
    parts = saved.split(".")
    secure = os.getenv("APP_ENV", "production").lower() != "development"
    if error or not code or len(parts) != 3 or not state or not hmac.compare_digest(parts[0], state):
        response = RedirectResponse("/?auth_error=google_signin_failed", status_code=303)
        response.delete_cookie(GOOGLE_STATE_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
        return response
    expected_state, expected_nonce, verifier = parts
    try:
        token_payload = urlencode({
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        }).encode()
        token_request = Request(
            "https://oauth2.googleapis.com/token",
            data=token_payload,
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            method="POST",
        )
        with urlopen(token_request, timeout=10) as token_response:
            tokens = json.loads(token_response.read().decode("utf-8"))
        id_token = str(tokens.get("id_token", ""))
        if not id_token:
            raise ValueError("Google did not return an identity token")
        info_url = "https://oauth2.googleapis.com/tokeninfo?" + urlencode({"id_token": id_token})
        with urlopen(Request(info_url, headers={"Accept": "application/json"}), timeout=10) as info_response:
            claims = json.loads(info_response.read().decode("utf-8"))
        if claims.get("aud") != client_id:
            raise ValueError("Google token audience mismatch")
        if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
            raise ValueError("Google token issuer mismatch")
        if int(claims.get("exp", "0")) <= int(time.time()):
            raise ValueError("Google token expired")
        if claims.get("nonce") != expected_nonce or str(claims.get("email_verified", "")).lower() != "true":
            raise ValueError("Google email or nonce could not be verified")
        subject = str(claims.get("sub", "")).strip()
        email = str(claims.get("email", "")).strip().lower()
        if not subject or not EMAIL_RE.fullmatch(email):
            raise ValueError("Google identity is incomplete")
    except Exception:
        response = RedirectResponse("/?auth_error=google_signin_failed", status_code=303)
        response.delete_cookie(GOOGLE_STATE_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
        return response

    _pepper()
    _csrf_secret()
    raw_session = None
    challenge = None
    with _db() as conn:
        identity = conn.execute(
            "SELECT u.id,u.email,u.mfa_enabled FROM app_auth_identities i JOIN app_users u ON u.id=i.user_id WHERE i.provider='google' AND i.provider_subject=%s AND u.status='active'",
            (subject,),
        ).fetchone()
        if identity:
            user_id, email, mfa_enabled = str(identity[0]), identity[1], bool(identity[2])
        else:
            existing = conn.execute(
                "SELECT id,status,email_verified_at,mfa_enabled FROM app_users WHERE lower(email)=%s FOR UPDATE",
                (email,),
            ).fetchone()
            if existing:
                if existing[1] != "active" or existing[2] is None:
                    response = RedirectResponse("/?auth_error=verify_email_first", status_code=303)
                    response.delete_cookie(GOOGLE_STATE_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
                    return response
                user_id, mfa_enabled = str(existing[0]), bool(existing[3])
            else:
                user_id = str(uuid.uuid4())
                random_password_hash = PASSWORDS.hash(secrets.token_urlsafe(48))
                conn.execute(
                    "INSERT INTO app_users(id,email,password_hash,status,email_verified_at) VALUES(%s,%s,%s,'active',now())",
                    (user_id, email, random_password_hash),
                )
                mfa_enabled = False
            conn.execute(
                "INSERT INTO app_auth_identities(id,user_id,provider,provider_subject) VALUES(%s,%s,'google',%s) ON CONFLICT(provider,provider_subject) DO NOTHING",
                (str(uuid.uuid4()), user_id, subject),
            )
        if mfa_enabled:
            challenge = secrets.token_urlsafe(32)
            conn.execute(
                "INSERT INTO app_mfa_challenges(id,user_id,challenge_hash,expires_at) VALUES(%s,%s,%s,now()+interval '5 minutes')",
                (str(uuid.uuid4()), user_id, _digest(challenge)),
            )
        else:
            raw_session = _new_session(conn, user_id, email)
        _audit(conn, "google_login", "success" if not mfa_enabled else "notice", email, {"mfa_required": bool(mfa_enabled)})

    if challenge:
        response = RedirectResponse("/#google_mfa=" + challenge, status_code=303)
    else:
        response = RedirectResponse("/", status_code=303)
        _set_session(response, raw_session)
    response.delete_cookie(GOOGLE_STATE_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
    return response
