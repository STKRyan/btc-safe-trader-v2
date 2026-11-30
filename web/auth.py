from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Header, HTTPException, Request as FastAPIRequest
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

router = APIRouter(prefix="/api/v1/auth", tags=["account"])
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SESSION_COOKIE = "obsidian_session"
CSRF_COOKIE = "obsidian_csrf"
SESSION_SECONDS = 60 * 60 * 24 * 7
PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class SignupBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=128)


class EmailBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class TokenBody(BaseModel):
    token: str = Field(min_length=20, max_length=256)


class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class ResetBody(TokenBody):
    password: str = Field(min_length=12, max_length=128)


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
             AND occurred_at > now() - interval '15 minutes'""",
        (event, key),
    ).fetchone()
    return int(row[0]) >= 8


def _send_email(to_email: str, subject: str, text_body: str):
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    from_email = os.getenv("AUTH_FROM_EMAIL", "").strip()
    if not api_key or not from_email:
        raise RuntimeError("Email delivery is not configured")
    payload = json.dumps({
        "from": from_email,
        "to": [to_email],
        "subject": subject,
        "text": text_body,
    }).encode("utf-8")
    request = Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "User-Agent": "Obsidian-Account-Service/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError("Email provider rejected the request")
    except (HTTPError, URLError, TimeoutError):
        raise RuntimeError("Email delivery failed") from None


def _issue_email_token(conn, user_id: str, purpose: str, minutes: int) -> str:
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


def _current_user(request: FastAPIRequest):
    raw = request.cookies.get(SESSION_COOKIE, "")
    if not raw:
        raise HTTPException(status_code=401, detail="Authentication required")
    with _db() as conn:
        row = conn.execute(
            """SELECT u.id,u.email,u.status,u.email_verified_at,s.id
               FROM app_sessions s JOIN app_users u ON u.id=s.user_id
               WHERE s.token_hash=%s AND s.revoked_at IS NULL
                 AND s.expires_at > now() AND u.status='active'""",
            (_digest(raw),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Authentication required")
        conn.execute("UPDATE app_sessions SET last_seen_at=now() WHERE id=%s", (row[4],))
        return {"id": str(row[0]), "email": row[1], "status": row[2]}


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
    if os.getenv("AUTH_REGISTRATION_ENABLED", "false").lower() != "true":
        raise HTTPException(status_code=503, detail="Registration is not open yet")
    email = body.email.strip().lower()
    if not EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    _pepper()
    _csrf_secret()
    if not os.getenv("RESEND_API_KEY") or not os.getenv("AUTH_FROM_EMAIL"):
        raise HTTPException(status_code=503, detail="Email verification is not configured")
    if len(body.password) < 12 or not re.search(r"[A-Za-z]", body.password) or not re.search(r"\d", body.password):
        raise HTTPException(status_code=400, detail="Password must be at least 12 characters and include letters and numbers")
    user_id = str(uuid.uuid4())
    raw_token = None
    with _db() as conn:
        if _rate_limited(conn, "auth_signup", email):
            raise HTTPException(status_code=429, detail="Please wait before trying again")
        password_hash = PASSWORDS.hash(body.password)
        inserted = conn.execute(
            """INSERT INTO app_users(id,email,password_hash,status)
               VALUES(%s,%s,%s,'pending_email')
               ON CONFLICT DO NOTHING RETURNING id""",
            (user_id, email, password_hash),
        ).fetchone()
        _audit(conn, "auth_signup", "notice" if inserted else "blocked", email)
        if inserted:
            raw_token = _issue_email_token(conn, user_id, "verify_email", 1440)
    if raw_token:
        try:
            _send_email(email, "Verify your Obsidian account",
                        "Your Obsidian verification code is:\n\n" + raw_token +
                        "\n\nThis code expires in 24 hours. If you did not request this, ignore this email.")
        except RuntimeError:
            raise HTTPException(status_code=503, detail="We couldn't send the verification email. Please try again later")
    return {"ok": True, "message": "If this address can be registered, a verification email will be sent."}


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
            pass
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
    raw_session = None
    user_id = None
    with _db() as conn:
        if _rate_limited(conn, "auth_login", email):
            raise HTTPException(status_code=429, detail="Too many attempts. Please wait and try again.")
        row = conn.execute(
            "SELECT id,password_hash,status,email_verified_at FROM app_users WHERE lower(email)=%s",
            (email,),
        ).fetchone()
        valid = False
        if row:
            try:
                valid = PASSWORDS.verify(row[1], body.password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                valid = False
        accepted = bool(valid and row and row[2] == "active" and row[3] is not None)
        _audit(conn, "auth_login", "success" if accepted else "failure", email)
        if not accepted:
            # Exit normally so the failed-attempt audit row commits before returning 401.
            login_failed = True
        else:
            user_id = str(row[0])
            raw_session = secrets.token_urlsafe(48)
            session_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO app_sessions(id,user_id,token_hash,expires_at)
                   VALUES(%s,%s,%s,now() + interval '7 days')""",
                (session_id, user_id, _digest(raw_session)),
            )
            conn.execute("UPDATE app_users SET last_login_at=now(),updated_at=now() WHERE id=%s", (user_id,))
    if login_failed or raw_session is None or user_id is None:
        raise HTTPException(status_code=401, detail="Email or password is incorrect")
    response = JSONResponse({"ok": True, "user": {"id": user_id, "email": email}})
    _set_session(response, raw_session)
    return response


@router.get("/me")
def me(request: FastAPIRequest):
    user = _current_user(request)
    return {"ok": True, "user": user}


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
