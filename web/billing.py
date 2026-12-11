from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import psycopg
from fastapi import APIRouter, Header, HTTPException, Request as FastAPIRequest
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from auth import _current_user, _require_csrf, _db

router = APIRouter(prefix="/api/v1/billing", tags=["billing"])
PLANS = {
    "standard": {"amount": 1500, "name": "Jarvis Enterprises Standard", "trial_days": 1},
    "premium": {"amount": 2500, "name": "Jarvis Enterprises Premium", "trial_days": 1},
    "insane": {"amount": 3500, "name": "Jarvis Enterprises Insane", "trial_days": 1},
}


class CheckoutBody(BaseModel):
    plan: str


class MembershipGrantBody(BaseModel):
    email: str
    plan: str
    duration_days: int | None = Field(default=30, ge=1, le=3650)
    duration_hours: int | None = Field(default=None, ge=1, le=87600)
    note: str | None = None


class MembershipRevokeBody(BaseModel):
    email: str


class PremiumWindowGrantBody(BaseModel):
    hours: int = Field(ge=1, le=87600)
    plan: str = "premium"
    everyone: bool = True
    email: str | None = None


def _stripe_secret() -> str:
    value = os.getenv("STRIPE_SECRET_KEY", "").strip()
    live_required = os.getenv("STRIPE_LIVE_MODE_REQUIRED", "false").strip().lower() == "true"
    valid_secret = value.startswith(("sk_", "rk_"))
    valid_live_secret = value.startswith(("sk_live_", "rk_live_"))
    if live_required and not valid_live_secret:
        raise HTTPException(status_code=503, detail="Live Stripe payments are not enabled yet. Add a live Stripe secret or restricted key in the hosting environment.")
    if not valid_secret:
        raise HTTPException(status_code=503, detail="Subscription checkout is not configured yet")
    return value


def _base_url() -> str:
    value = os.getenv("APP_BASE_URL", "https://obsidian-live-market-intelligence.onrender.com").strip().rstrip("/")
    if not value.startswith("https://"):
        raise HTTPException(status_code=503, detail="Secure billing return URL is not configured")
    return value


@router.get("/health")
def billing_readiness():
    """Expose configuration booleans only; never return credentials or customer data."""
    secret = os.getenv("STRIPE_SECRET_KEY", "").strip()
    webhook = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    base = os.getenv("APP_BASE_URL", "https://obsidian-live-market-intelligence.onrender.com").strip()
    database_connected = False
    try:
        with _db() as conn:
            conn.execute("SELECT 1")
        database_connected = True
    except Exception:
        pass
    live_required = os.getenv("STRIPE_LIVE_MODE_REQUIRED", "false").strip().lower() == "true"
    secret_configured = secret.startswith(("sk_", "rk_"))
    live_secret_configured = secret.startswith(("sk_live_", "rk_live_"))
    return {
        "ok": True,
        "stripe_secret_configured": secret_configured,
        "stripe_mode": "live" if live_secret_configured else ("test" if secret.startswith(("sk_test_", "rk_test_")) else "missing"),
        "live_mode_required": live_required,
        "webhook_configured": webhook.startswith("whsec_"),
        "base_url_configured": base.startswith("https://"),
        "database_connected": database_connected,
        "checkout_ready": (live_secret_configured if live_required else secret_configured) and webhook.startswith("whsec_") and database_connected,
        "automatic_tax_enabled": os.getenv("STRIPE_AUTOMATIC_TAX_ENABLED", "false").strip().lower() == "true",
    }


def _require_owner(user: dict) -> None:
    if not user.get("is_owner"):
        raise HTTPException(status_code=403, detail="Owner access is required")

def _ensure_temporary_grants(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS app_temporary_membership_grants (
        user_id UUID PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
        plan TEXT NOT NULL CHECK (plan IN ('standard','premium','insane')),
        granted_by UUID NOT NULL REFERENCES app_users(id),
        granted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        expires_at TIMESTAMPTZ NOT NULL,
        note TEXT
    )""")
    # Keep this migration in ordinary SQL statements. Dollar-quoted DO blocks
    # were failing in the production database's prepared-query path.
    old_constraint = conn.execute(
        """SELECT 1 FROM pg_constraint
           WHERE conname=%s
             AND conrelid='app_temporary_membership_grants'::regclass""",
        ("app_temporary_membership_grants_plan_check",),
    ).fetchone()
    if old_constraint:
        conn.execute(
            "ALTER TABLE app_temporary_membership_grants "
            "DROP CONSTRAINT IF EXISTS app_temporary_membership_grants_plan_check"
        )
    new_constraint = conn.execute(
        """SELECT 1 FROM pg_constraint
           WHERE conname=%s
             AND conrelid='app_temporary_membership_grants'::regclass""",
        ("app_temporary_membership_grants_plan_allowed_check",),
    ).fetchone()
    if not new_constraint:
        conn.execute(
            """ALTER TABLE app_temporary_membership_grants
               ADD CONSTRAINT app_temporary_membership_grants_plan_allowed_check
               CHECK (plan IN ('standard','premium','insane'))"""
        )
    conn.execute("CREATE INDEX IF NOT EXISTS app_temporary_membership_grants_expiry_idx ON app_temporary_membership_grants(expires_at)")


def _normalized_member_email(value: str) -> str:
    email = (value or "").strip().lower()
    if len(email) > 320 or "@" not in email or email.startswith("@") or email.endswith("@"):
        raise HTTPException(status_code=400, detail="Enter a valid member email address")
    return email


def _stripe_post(path: str, fields: dict) -> dict:
    payload = urlencode(fields).encode("utf-8")
    request = Request(
        "https://api.stripe.com/v1/" + path.lstrip("/"),
        data=payload,
        headers={
            "Authorization": "Bearer " + _stripe_secret(),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise RuntimeError("Unexpected Stripe response")
            return data
    except HTTPError as exc:
        # Do not expose provider response bodies, which can contain customer details.
        raise HTTPException(status_code=502, detail="The payment provider could not complete that request") from None
    except (URLError, TimeoutError, ValueError):
        raise HTTPException(status_code=502, detail="The payment provider is temporarily unavailable") from None


def _stripe_get(path: str, params: dict | None = None) -> dict:
    query = urlencode(params or {})
    url = "https://api.stripe.com/v1/" + path.lstrip("/")
    if query:
        url += "?" + query
    request = Request(
        url,
        headers={
            "Authorization": "Bearer " + _stripe_secret(),
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=12) as response:
            data = json.loads(response.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise RuntimeError("Unexpected Stripe response")
            return data
    except (HTTPError, URLError, TimeoutError, ValueError):
        raise HTTPException(status_code=502, detail="Stripe account status could not be retrieved") from None


@router.get("/admin/stripe-status")
def admin_stripe_status(request: FastAPIRequest):
    """Owner-only, credential-free view of the Stripe connection and billing setup."""
    owner = _current_user(request)
    _require_owner(owner)

    secret = os.getenv("STRIPE_SECRET_KEY", "").strip()
    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    base = _base_url()
    live_required = os.getenv("STRIPE_LIVE_MODE_REQUIRED", "false").strip().lower() == "true"
    live_secret = secret.startswith(("sk_live_", "rk_live_"))
    secret_valid = secret.startswith(("sk_", "rk_"))
    database_connected = False
    try:
        with _db() as conn:
            conn.execute("SELECT 1")
        database_connected = True
    except Exception:
        pass

    stripe_account = None
    stripe_api_connected = False
    stripe_error = None
    webhook_endpoints = []
    if secret_valid and (not live_required or live_secret):
        try:
            stripe_account = _stripe_get("account")
            stripe_api_connected = bool(stripe_account.get("id"))
            endpoints = _stripe_get("webhook_endpoints", {"limit": 100})
            webhook_endpoints = endpoints.get("data") or []
        except HTTPException:
            stripe_error = "Stripe could not verify the configured server key."

    expected_webhook = base + "/api/v1/billing/webhook"
    matched = next((item for item in webhook_endpoints if item.get("url") == expected_webhook), None)
    required_events = [
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "invoice.paid",
        "invoice.payment_failed",
    ]
    enabled_events = set((matched or {}).get("enabled_events") or [])
    missing_events = [event for event in required_events if event not in enabled_events]
    webhook_endpoint_ready = bool(matched and matched.get("status") == "enabled" and not missing_events)
    checkout_ready = (
        secret_valid and (live_secret if live_required else True)
        and webhook_secret.startswith("whsec_")
        and database_connected and base.startswith("https://")
        and stripe_api_connected and webhook_endpoint_ready
    )
    return {
        "ok": True,
        "checkout_ready": checkout_ready,
        "stripe_mode": "live" if live_secret else ("test" if secret.startswith(("sk_test_", "rk_test_")) else "missing"),
        "live_mode_required": live_required,
        "secret_configured": secret_valid,
        "webhook_signing_secret_configured": webhook_secret.startswith("whsec_"),
        "base_url_configured": base.startswith("https://"),
        "database_connected": database_connected,
        "automatic_tax_enabled": os.getenv("STRIPE_AUTOMATIC_TAX_ENABLED", "false").strip().lower() == "true",
        "stripe_api_connected": stripe_api_connected,
        "stripe_error": stripe_error,
        "account": ({
            "id": stripe_account.get("id"),
            "name": (stripe_account.get("business_profile") or {}).get("name") or stripe_account.get("settings", {}).get("dashboard", {}).get("display_name"),
            "country": stripe_account.get("country"),
            "default_currency": stripe_account.get("default_currency"),
            "charges_enabled": stripe_account.get("charges_enabled"),
            "payouts_enabled": stripe_account.get("payouts_enabled"),
            "details_submitted": stripe_account.get("details_submitted"),
            "currently_due_count": len(((stripe_account.get("requirements") or {}).get("currently_due")) or []),
        } if stripe_api_connected else None),
        "webhook": {
            "endpoint_found": bool(matched),
            "enabled": bool(matched and matched.get("status") == "enabled"),
            "url": matched.get("url") if matched else expected_webhook,
            "required_events": required_events,
            "missing_events": missing_events,
        },
        "plans": {
            "free": {"amount_cents": 0, "currency": "USD", "access_days": 0},
            "standard": {"amount_cents": PLANS["standard"]["amount"], "currency": "USD", "interval": "month", "interval_count": 1, "interval_label": "1 month", "trial_days": PLANS["standard"]["trial_days"]},
            "premium": {"amount_cents": PLANS["premium"]["amount"], "currency": "USD", "interval": "month", "interval_count": 1, "interval_label": "1 month", "trial_days": PLANS["premium"]["trial_days"]},
            "insane": {"amount_cents": PLANS["insane"]["amount"], "currency": "USD", "interval": "month", "interval_count": 1, "interval_label": "1 month", "trial_days": PLANS["insane"]["trial_days"]},
        },
        "note": "Prices are created inline when a member starts checkout; saved Stripe Products and Prices are not required for this integration.",
    }


@router.get("/plans")
def public_plans():
    """Public, non-sensitive catalog so visitors can compare tiers before creating an account."""
    return {
        "ok": True,
        "currency": "USD",
        "interval": "month",
        "interval_count": 1,
        "interval_label": "1 month",
        "plans": {
            "free": {"name": "Free", "amount_cents": 0, "access_days": 0,
                     "description": "Basic dashboard access to BTC, ETH and SOL. No card or subscription required."},
            "standard": {"name": PLANS["standard"]["name"], "amount_cents": PLANS["standard"]["amount"], "trial_days": PLANS["standard"]["trial_days"],
                         "description": "BTC, ETH, SOL and XRP only, with 5-minute and 15-minute calls, core signals and personal paper-trading history."},
            "premium": {"name": PLANS["premium"]["name"], "amount_cents": PLANS["premium"]["amount"], "trial_days": PLANS["premium"]["trial_days"],
                        "description": "All seven crypto markets, 5-minute and 15-minute calls, advanced order-flow, order-book and whale context, deeper confirmation and premium workspace tools."},
            "insane": {"name": PLANS["insane"]["name"], "amount_cents": PLANS["insane"]["amount"], "trial_days": PLANS["insane"]["trial_days"],
                       "description": "All seven markets and Premium intelligence, with the most selective evidence thresholds, enhanced confirmation and advanced risk controls."},
        },
    }


@router.post("/checkout")
def create_checkout(body: CheckoutBody, request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    plan = body.plan.strip().lower()
    if plan not in PLANS:
        raise HTTPException(status_code=400, detail="Choose Standard, Premium, or Insane")
    secret = _stripe_secret()
    base = _base_url()
    with _db() as conn:
        current = conn.execute(
            "SELECT status,trial_end FROM app_billing_accounts WHERE user_id=%s",
            (user["id"],),
        ).fetchone()
        if current and current[0] in ("active", "trialing", "past_due"):
            raise HTTPException(status_code=409, detail="You already have a subscription. Use Manage subscription to change or cancel your plan; this prevents duplicate charges.")
        trial_days = PLANS[plan]["trial_days"] if not current or current[1] is None else 0
        account = conn.execute(
            "SELECT stripe_customer_id FROM app_billing_accounts WHERE user_id=%s",
            (user["id"],),
        ).fetchone()
    product = PLANS[plan]
    fields = {
        "mode": "subscription",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][unit_amount]": str(product["amount"]),
        "line_items[0][price_data][product_data][name]": product["name"],
        "line_items[0][price_data][recurring][interval]": "month",
        "line_items[0][price_data][recurring][interval_count]": "1",
        "line_items[0][quantity]": "1",
        "payment_method_collection": "always",
        "billing_address_collection": "auto",
        "subscription_data[metadata][user_id]": user["id"],
        "subscription_data[metadata][plan]": plan,
        "metadata[user_id]": user["id"],
        "metadata[plan]": plan,
        "client_reference_id": user["id"],
        "success_url": base + "/?billing=success",
        "cancel_url": base + "/?billing=cancelled",
        "allow_promotion_codes": "true",
    }
    if plan in ("standard", "premium", "insane"):
        # Charge the $1 processing fee immediately; it is not recurring and is
        # separate from the 24-hour trial on the monthly subscription.
        fields.update({
            "line_items[1][price_data][currency]": "usd",
            "line_items[1][price_data][unit_amount]": "100",
            "line_items[1][price_data][product_data][name]": "One-time account activation fee",
            "line_items[1][quantity]": "1",
        })
    if trial_days:
        fields["subscription_data[trial_period_days]"] = str(trial_days)
    if os.getenv("STRIPE_AUTOMATIC_TAX_ENABLED", "false").strip().lower() == "true":
        # Enable only after Stripe Tax has been activated and registrations are configured.
        fields["automatic_tax[enabled]"] = "true"
    # Free access remains available without a card. Paid plans begin only after explicit Stripe checkout consent.
    if account and account[0]:
        fields["customer"] = account[0]
    else:
        fields["customer_email"] = user["email"]
    data = _stripe_post("checkout/sessions", fields)
    if not data.get("url"):
        raise HTTPException(status_code=502, detail="The payment provider did not return a checkout link")
    return {"ok": True, "url": data["url"], "checkout_id": data.get("id")}


@router.get("/referrals")
def referral_dashboard(request: FastAPIRequest):
    user = _current_user(request)
    import secrets
    with _db() as conn:
        row = conn.execute("SELECT code FROM app_referral_codes WHERE user_id=%s", (user["id"],)).fetchone()
        if not row:
            for _ in range(5):
                code = "OBS" + secrets.token_hex(4).upper()
                try:
                    conn.execute(
                        "INSERT INTO app_referral_codes(user_id,code) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                        (user["id"], code),
                    )
                    break
                except psycopg.errors.UniqueViolation:
                    continue
            row = conn.execute("SELECT code FROM app_referral_codes WHERE user_id=%s", (user["id"],)).fetchone()
        totals = conn.execute(
            """SELECT count(DISTINCT a.referred_user_id),
                      COALESCE(sum(c.commission_amount_cents) FILTER (WHERE c.status IN ('pending','approved','paid')),0),
                      COALESCE(sum(c.commission_amount_cents) FILTER (WHERE c.status='paid'),0)
               FROM app_referral_attributions a
               LEFT JOIN app_referral_commissions c ON c.referrer_user_id=a.referrer_user_id
                 AND c.referred_user_id=a.referred_user_id
               WHERE a.referrer_user_id=%s""",
            (user["id"],),
        ).fetchone()
    base = _base_url()
    return {"ok": True, "code": row[0] if row else None,
            "link": base + "/?ref=" + (row[0] if row else ""),
            "commission_rate": 10, "referred_members": int(totals[0] or 0),
            "earned_cents": int(totals[1] or 0), "paid_cents": int(totals[2] or 0),
            "note": "10% of eligible successful subscription payments; refunds and disputes are excluded."}


@router.get("/status")
def billing_status(request: FastAPIRequest):
    user = _current_user(request)
    with _db() as conn:
        row = conn.execute(
            "SELECT plan,status,current_period_end,trial_end FROM app_billing_accounts WHERE user_id=%s",
            (user["id"],),
        ).fetchone()
        _ensure_temporary_grants(conn)
        temporary_grant = conn.execute(
            """SELECT plan,expires_at,note FROM app_temporary_membership_grants
               WHERE user_id=%s AND expires_at > now()""",
            (user["id"],),
        ).fetchone()
        grant = conn.execute(
            """SELECT plan,expires_at,note FROM app_membership_grants
               WHERE user_id=%s AND (expires_at IS NULL OR expires_at > now())""",
            (user["id"],),
        ).fetchone()
    # The configured site owner receives the full Premium experience without a
    # paid subscription. This is an owner entitlement, not a Stripe subscription.
    if user.get("is_owner"):
        return {"ok": True, "plan": "insane", "status": "owner", "active": True,
                "trial_end": None, "current_period_end": None, "is_owner": True}
    # Temporary Premium is a separate overlay; paid plans and permanent grants remain intact.
    # Never downgrade an existing Insane member during a site-wide promotion.
    base_plan = grant[0] if grant else (row[0] if row and row[1] in ("active", "trialing") else "free")
    if temporary_grant and base_plan != "insane":
        return {"ok": True, "plan": "premium", "status": "temporary_grant", "active": True,
                "trial_end": None, "current_period_end": temporary_grant[1].isoformat(),
                "is_owner": False, "manual_grant": True, "temporary_grant": True}
    # A manually granted tier overrides the paid tier until its optional expiry.
    if grant:
        return {"ok": True, "plan": grant[0], "status": "granted", "active": True,
                "trial_end": None,
                "current_period_end": grant[1].isoformat() if grant[1] else None,
                "is_owner": False, "manual_grant": True}
    if not row:
        return {"ok": True, "plan": "free", "status": "free", "active": True,
                "trial_end": None, "current_period_end": None, "is_owner": False}
    plan, status, period_end, trial_end = row
    active = status in ("active", "trialing")
    return {
        "ok": True,
        "plan": plan if active and plan in PLANS else "free",
        "status": status,
        "active": active,
        "trial_end": trial_end.isoformat() if trial_end else None,
        "current_period_end": period_end.isoformat() if period_end else None,
    }


@router.get("/admin/members")
def admin_members(request: FastAPIRequest, search: str = ""):
    owner = _current_user(request)
    _require_owner(owner)
    term = (search or "").strip().lower()[:320]
    pattern = "%" + term + "%"
    with _db() as conn:
        _ensure_temporary_grants(conn)
        rows = conn.execute(
            """SELECT u.email,u.status,COALESCE(p.display_name,''),COALESCE(p.username,''),
                      CASE
                        WHEN g.plan='insane' OR (b.status IN ('active','trialing') AND b.plan='insane') OR tg.plan='insane' THEN 'insane'
                        WHEN g.plan='premium' OR (b.status IN ('active','trialing') AND b.plan='premium') OR tg.plan='premium' THEN 'premium'
                        WHEN tg.plan='standard' OR g.plan='standard' OR (b.status IN ('active','trialing') AND b.plan='standard') THEN 'standard'
                        ELSE 'free' END AS plan,
                      CASE WHEN tg.user_id IS NOT NULL THEN 'temporary'
                           WHEN g.user_id IS NOT NULL THEN 'manual'
                           WHEN b.status IN ('active','trialing') THEN 'stripe'
                           ELSE 'free' END AS source,
                      b.status,COALESCE(tg.expires_at,g.expires_at)
               FROM app_users u
               LEFT JOIN app_user_profiles p ON p.user_id=u.id
               LEFT JOIN app_temporary_membership_grants tg ON tg.user_id=u.id AND tg.expires_at > now()
               LEFT JOIN app_membership_grants g ON g.user_id=u.id
                    AND (g.expires_at IS NULL OR g.expires_at > now())
               LEFT JOIN app_billing_accounts b ON b.user_id=u.id
               WHERE (%s='' OR lower(u.email)=%s OR lower(u.email) LIKE %s
                      OR lower(COALESCE(p.display_name,'')) LIKE %s
                      OR lower(COALESCE(p.username,'')) LIKE %s)
               ORDER BY CASE WHEN lower(u.email)=%s THEN 0 ELSE 1 END, u.created_at DESC
               LIMIT 50""",
            (term, term, pattern, pattern, pattern, term),
        ).fetchall()
    return {"ok": True, "members": [
        {"email": row[0], "account_status": row[1], "display_name": row[2], "username": row[3],
         "plan": row[4], "source": row[5], "billing_status": row[6],
         "expires_at": row[7].isoformat() if row[7] else None}
        for row in rows
    ]}


@router.post("/admin/grant")
def grant_membership(body: MembershipGrantBody, request: FastAPIRequest,
                     x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    owner = _current_user(request)
    _require_owner(owner)
    email = _normalized_member_email(body.email)
    plan = (body.plan or "").strip().lower()
    if plan not in PLANS:
        raise HTTPException(status_code=400, detail="Choose Standard, Premium, or Insane")
    note = (body.note or "").strip()[:200]
    duration_days = body.duration_days
    duration_hours = body.duration_hours
    with _db() as conn:
        member = conn.execute(
            "SELECT id,status,email_verified_at FROM app_users WHERE lower(email)=%s",
            (email,),
        ).fetchone()
        if not member:
            raise HTTPException(status_code=404, detail="No registered member was found with that email")
        if member[1] != "active" or member[2] is None:
            raise HTTPException(status_code=409, detail="The member must have an active account before a tier can be granted")
        grant = conn.execute(
            """INSERT INTO app_membership_grants(user_id,plan,granted_by,granted_at,expires_at,note)
               VALUES(%s,%s,%s,now(),
                 CASE WHEN %s IS NOT NULL THEN now() + make_interval(hours => %s)
                      WHEN %s IS NOT NULL THEN now() + make_interval(days => %s)
                      ELSE NULL END,%s)
               ON CONFLICT(user_id) DO UPDATE SET plan=EXCLUDED.plan,granted_by=EXCLUDED.granted_by,
                 granted_at=now(),expires_at=EXCLUDED.expires_at,note=EXCLUDED.note
               RETURNING expires_at""",
            (member[0], plan, owner["id"], duration_hours, duration_hours,
             duration_days, duration_days, note),
        ).fetchone()
        conn.execute(
            """INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
               VALUES(%s,'membership.granted','success',%s::jsonb)""",
            (member[0], json.dumps({"plan": plan, "granted_by": owner["id"],
                                    "duration_days": duration_days,
                                    "duration_hours": duration_hours,
                                    "expires_at": grant[0].isoformat() if grant and grant[0] else None})),
        )
    return {"ok": True, "email": email, "plan": plan, "status": "granted",
            "duration_days": duration_days, "duration_hours": duration_hours,
            "expires_at": grant[0].isoformat() if grant and grant[0] else None}


@router.post("/admin/grant-premium-window")
def grant_premium_window(body: PremiumWindowGrantBody, request: FastAPIRequest,
                         x_csrf_token: str | None = Header(default=None)):
    """Owner-only temporary tier promotion; never changes Stripe billing."""
    _require_csrf(request, x_csrf_token)
    owner = _current_user(request)
    _require_owner(owner)
    plan = (body.plan or "premium").strip().lower()
    if not 1 <= body.hours <= 87600:
        raise HTTPException(status_code=400, detail="Choose an access window between 1 hour and 10 years")
    if plan not in PLANS:
        raise HTTPException(status_code=400, detail="Choose Standard, Premium, or Insane")
    if not body.everyone and not body.email:
        raise HTTPException(status_code=400, detail="Enter a member email or choose everyone")
    with _db() as conn:
        _ensure_temporary_grants(conn)
        if body.everyone:
            members = conn.execute(
                """SELECT id,email FROM app_users
                   WHERE status='active' AND email_verified_at IS NOT NULL
                     AND lower(email) <> lower(%s)
                   ORDER BY created_at""",
                (owner["email"],),
            ).fetchall()
        else:
            email = _normalized_member_email(body.email or "")
            member = conn.execute(
                """SELECT id,email FROM app_users
                   WHERE lower(email)=%s AND status='active' AND email_verified_at IS NOT NULL""",
                (email,),
            ).fetchone()
            if not member:
                raise HTTPException(status_code=404, detail="No active, verified member was found with that email")
            members = [member]
        if not members:
            return {"ok": True, "granted_count": 0, "hours": body.hours, "plan": plan,
                    "expires_at": None, "note": "No eligible registered members were found."}
        for member_id, member_email in members:
            grant = conn.execute(
                """INSERT INTO app_temporary_membership_grants(user_id,plan,granted_by,granted_at,expires_at,note)
                   VALUES(%s,%s,%s,now(),now() + make_interval(hours => %s),%s)
                   ON CONFLICT(user_id) DO UPDATE SET plan=EXCLUDED.plan,granted_by=EXCLUDED.granted_by,
                     granted_at=now(),expires_at=EXCLUDED.expires_at,note=EXCLUDED.note
                   RETURNING expires_at""",
                (member_id, plan, owner["id"], body.hours,
                 "Owner temporary %s promotion (%s hours)" % (plan.title(), body.hours)),
            ).fetchone()
            conn.execute(
                """INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
                   VALUES(%s,'membership.temporary_tier_window_granted','success',%s::jsonb)""",
                (member_id, json.dumps({"plan": plan, "hours": body.hours,
                                        "granted_by": owner["id"],
                                        "expires_at": grant[0].isoformat() if grant and grant[0] else None})),
            )
        expires_at = grant[0].isoformat() if grant and grant[0] else None
    return {"ok": True, "granted_count": len(members), "hours": body.hours, "plan": plan,
            "expires_at": expires_at, "scope": "everyone" if body.everyone else "member",
            "note": "Temporary access expires automatically. Stripe subscriptions and permanent grants are unchanged."}


@router.post("/admin/revoke")
def revoke_membership(body: MembershipRevokeBody, request: FastAPIRequest,
                      x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    owner = _current_user(request)
    _require_owner(owner)
    email = _normalized_member_email(body.email)
    with _db() as conn:
        member = conn.execute("SELECT id FROM app_users WHERE lower(email)=%s", (email,)).fetchone()
        if not member:
            raise HTTPException(status_code=404, detail="No registered member was found with that email")
        deleted = conn.execute(
            "DELETE FROM app_membership_grants WHERE user_id=%s RETURNING plan",
            (member[0],),
        ).fetchone()
        _ensure_temporary_grants(conn)
        deleted_temporary = conn.execute(
            "DELETE FROM app_temporary_membership_grants WHERE user_id=%s RETURNING plan",
            (member[0],),
        ).fetchone()
        conn.execute(
            """INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
               VALUES(%s,'membership.grant_revoked','success',%s::jsonb)""",
            (member[0], json.dumps({"granted_plan": deleted[0] if deleted else None,
                                    "temporary_grant_removed": bool(deleted_temporary),
                                    "revoked_by": owner["id"]})),
        )
    return {"ok": True, "email": email, "revoked": bool(deleted or deleted_temporary),
            "note": "Any active Stripe subscription remains unchanged."}


@router.get("/admin/payments")
def admin_payments(request: FastAPIRequest):
    """Owner-only recent invoice history; never returns payment credentials or card data."""
    owner = _current_user(request)
    _require_owner(owner)
    data = _stripe_get("invoices", {"limit": 50})
    invoices = data.get("data") or []
    customer_ids = list(dict.fromkeys(
        str(item.get("customer")) for item in invoices if item.get("customer")
    ))
    accounts = {}
    if customer_ids:
        with _db() as conn:
            rows = conn.execute(
                """SELECT u.email,b.stripe_customer_id,b.plan,b.status
                   FROM app_billing_accounts b JOIN app_users u ON u.id=b.user_id
                   WHERE b.stripe_customer_id = ANY(%s)""",
                (customer_ids,),
            ).fetchall()
        accounts = {
            str(row[1]): {"email": row[0], "plan": row[2], "subscription_status": row[3]}
            for row in rows
        }
    rows = []
    for invoice in invoices:
        customer = str(invoice.get("customer") or "")
        account = accounts.get(customer, {})
        created = invoice.get("created")
        rows.append({
            "id": invoice.get("id"),
            "number": invoice.get("number"),
            "email": account.get("email") or invoice.get("customer_email") or invoice.get("customer_name") or "Customer email unavailable",
            "plan": account.get("plan") or "—",
            "subscription_status": account.get("subscription_status") or "—",
            "status": invoice.get("status") or "unknown",
            "amount_paid_cents": int(invoice.get("amount_paid") or 0),
            "currency": str(invoice.get("currency") or "usd").upper(),
            "created_at": datetime.fromtimestamp(int(created), timezone.utc).isoformat() if created else None,
            "hosted_invoice_url": invoice.get("hosted_invoice_url"),
            "invoice_pdf": invoice.get("invoice_pdf"),
        })
    return {"ok": True, "invoices": rows, "has_more": bool(data.get("has_more"))}


@router.post("/admin/restrict")
def restrict_member(body: MembershipRevokeBody, request: FastAPIRequest,
                    x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    owner = _current_user(request)
    _require_owner(owner)
    email = _normalized_member_email(body.email)
    if email == owner["email"].strip().lower():
        raise HTTPException(status_code=400, detail="The owner account cannot be restricted here")
    with _db() as conn:
        member = conn.execute("SELECT id FROM app_users WHERE lower(email)=%s", (email,)).fetchone()
        if not member:
            raise HTTPException(status_code=404, detail="No registered member was found with that email")
        conn.execute("UPDATE app_users SET status='locked',updated_at=now() WHERE id=%s", (member[0],))
        conn.execute("UPDATE app_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL", (member[0],))
        conn.execute(
            """INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
               VALUES(%s,'membership.account_restricted','success',%s::jsonb)""",
            (member[0], json.dumps({"restricted_by": owner["id"]})),
        )
    return {"ok": True, "email": email, "account_status": "locked"}


@router.post("/admin/restore")
def restore_member(body: MembershipRevokeBody, request: FastAPIRequest,
                   x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    owner = _current_user(request)
    _require_owner(owner)
    email = _normalized_member_email(body.email)
    if email == owner["email"].strip().lower():
        raise HTTPException(status_code=400, detail="The owner account does not need restoration")
    with _db() as conn:
        member = conn.execute("SELECT id,status FROM app_users WHERE lower(email)=%s", (email,)).fetchone()
        if not member:
            raise HTTPException(status_code=404, detail="No registered member was found with that email")
        conn.execute(
            """UPDATE app_users SET status='active',email_verified_at=COALESCE(email_verified_at,now()),
               updated_at=now() WHERE id=%s AND status='locked'""",
            (member[0],),
        )
        conn.execute(
            """INSERT INTO app_security_audit(user_id,event_type,outcome,metadata)
               VALUES(%s,'membership.account_restored','success',%s::jsonb)""",
            (member[0], json.dumps({"restored_by": owner["id"]})),
        )
    return {"ok": True, "email": email, "account_status": "active",
            "note": "The member must sign in again because existing sessions were revoked."}


@router.post("/portal")
def billing_portal(request: FastAPIRequest, x_csrf_token: str | None = Header(default=None)):
    _require_csrf(request, x_csrf_token)
    user = _current_user(request)
    base = _base_url()
    with _db() as conn:
        row = conn.execute(
            "SELECT stripe_customer_id FROM app_billing_accounts WHERE user_id=%s",
            (user["id"],),
        ).fetchone()
    if not row or not row[0]:
        raise HTTPException(status_code=404, detail="No billing account is connected yet")
    portal_fields = {
        "customer": row[0],
        "return_url": base + "/",
    }
    portal_configuration = os.getenv("STRIPE_PORTAL_CONFIGURATION_ID", "").strip()
    if portal_configuration:
        portal_fields["configuration"] = portal_configuration
    data = _stripe_post("billing_portal/sessions", portal_fields)
    if not data.get("url"):
        raise HTTPException(status_code=502, detail="The payment provider did not return a billing link")
    return {"ok": True, "url": data["url"]}


def _subscription_plan(obj: dict) -> str:
    metadata_plan = str((obj.get("metadata") or {}).get("plan") or "").strip().lower()
    if metadata_plan in PLANS:
        return metadata_plan
    items = ((obj.get("items") or {}).get("data") or [])
    for item in items:
        price = item.get("price") or {}
        amount = price.get("unit_amount")
        if amount is not None:
            for plan_name, plan in PLANS.items():
                if int(amount) == int(plan["amount"]):
                    return plan_name
    return ""


def _verify_signature(payload: bytes, header: str, secret: str) -> bool:
    parts = {}
    for item in (header or "").split(","):
        if "=" in item:
            key, value = item.split("=", 1)
            parts.setdefault(key.strip(), []).append(value.strip())
    try:
        timestamp = int(parts.get("t", [""])[0])
    except (ValueError, IndexError):
        return False
    if abs(int(time.time()) - timestamp) > 300:
        return False
    signed = str(timestamp).encode() + b"." + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, signature) for signature in parts.get("v1", []))


@router.post("/webhook")
async def stripe_webhook(request: FastAPIRequest, stripe_signature: str | None = Header(default=None)):
    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
    if not webhook_secret:
        raise HTTPException(status_code=503, detail="Billing webhook is not configured")
    payload = await request.body()
    if not stripe_signature or not _verify_signature(payload, stripe_signature, webhook_secret):
        raise HTTPException(status_code=400, detail="Invalid webhook signature")
    try:
        event = json.loads(payload.decode("utf-8"))
        event_id = str(event["id"])
        event_type = str(event["type"])
        obj = event["data"]["object"]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from None

    with _db() as conn:
        inserted = conn.execute(
            "INSERT INTO app_stripe_webhook_events(event_id,event_type) VALUES(%s,%s) ON CONFLICT(event_id) DO NOTHING RETURNING event_id",
            (event_id, event_type),
        ).fetchone()
        if not inserted:
            return {"ok": True, "duplicate": True}

        if event_type == "checkout.session.completed":
            metadata = obj.get("metadata") or {}
            user_id = str(metadata.get("user_id") or obj.get("client_reference_id") or "")
            customer = obj.get("customer")
            subscription = obj.get("subscription")
            plan = str(metadata.get("plan") or "").lower()
            if user_id and customer:
                conn.execute(
                    """INSERT INTO app_billing_accounts(user_id,stripe_customer_id,stripe_subscription_id,plan,status,updated_at)
                       VALUES(%s,%s,%s,%s,%s,now())
                       ON CONFLICT(user_id) DO UPDATE SET stripe_customer_id=EXCLUDED.stripe_customer_id,
                         stripe_subscription_id=EXCLUDED.stripe_subscription_id,plan=EXCLUDED.plan,status=EXCLUDED.status,updated_at=now()""",
                    (user_id, customer, subscription, plan if plan in PLANS else None,
                     "active" if str(obj.get("payment_status") or "").lower() in ("paid", "no_payment_required") else "incomplete"),
                )

        elif event_type in ("customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"):
            metadata = obj.get("metadata") or {}
            user_id = str(metadata.get("user_id") or "")
            customer = obj.get("customer")
            subscription = obj.get("id")
            status = str(obj.get("status") or "inactive")
            if event_type.endswith(".deleted"):
                status = "canceled"
            plan = _subscription_plan(obj)
            period = obj.get("current_period_end")
            trial = obj.get("trial_end")
            period_at = datetime.fromtimestamp(int(period), timezone.utc) if period else None
            trial_at = datetime.fromtimestamp(int(trial), timezone.utc) if trial else None
            if user_id:
                conn.execute(
                    """INSERT INTO app_billing_accounts(user_id,stripe_customer_id,stripe_subscription_id,plan,status,current_period_end,trial_end,updated_at)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,now())
                       ON CONFLICT(user_id) DO UPDATE SET stripe_customer_id=COALESCE(EXCLUDED.stripe_customer_id,app_billing_accounts.stripe_customer_id),
                         stripe_subscription_id=EXCLUDED.stripe_subscription_id,plan=COALESCE(EXCLUDED.plan,app_billing_accounts.plan),
                         status=EXCLUDED.status,current_period_end=EXCLUDED.current_period_end,trial_end=EXCLUDED.trial_end,updated_at=now()""",
                    (user_id, customer, subscription, plan if plan in PLANS else None, status, period_at, trial_at),
                )
            elif customer:
                conn.execute(
                    "UPDATE app_billing_accounts SET status=%s,current_period_end=%s,trial_end=%s,updated_at=now() WHERE stripe_customer_id=%s",
                    (status, period_at, trial_at, customer),
                )

        elif event_type == "invoice.paid":
            customer = obj.get("customer")
            if customer:
                account = conn.execute(
                    """SELECT b.user_id,a.referrer_user_id
                       FROM app_billing_accounts b
                       LEFT JOIN app_referral_attributions a ON a.referred_user_id=b.user_id
                       WHERE b.stripe_customer_id=%s""", (customer,)
                ).fetchone()
                conn.execute("UPDATE app_billing_accounts SET status=CASE WHEN status='trialing' THEN status ELSE 'active' END,updated_at=now() WHERE stripe_customer_id=%s", (customer,))
                amount_paid = max(0, int(obj.get("amount_paid") or 0))
                invoice_id = str(obj.get("id") or "")
                if account and account[1] and amount_paid > 0 and invoice_id:
                    commission = amount_paid // 10
                    if commission > 0:
                        conn.execute(
                            """INSERT INTO app_referral_commissions(invoice_id,referrer_user_id,referred_user_id,
                               gross_amount_cents,commission_amount_cents,status)
                               VALUES(%s,%s,%s,%s,%s,'pending') ON CONFLICT(invoice_id) DO NOTHING""",
                            (invoice_id, account[1], account[0], amount_paid, commission),
                        )
        elif event_type == "invoice.payment_failed":
            customer = obj.get("customer")
            if customer:
                conn.execute("UPDATE app_billing_accounts SET status='past_due',updated_at=now() WHERE stripe_customer_id=%s", (customer,))

    return {"ok": True}
