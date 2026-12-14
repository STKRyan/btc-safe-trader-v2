"""Strictly separated Jarvis Discord text and voice event routing."""
from __future__ import annotations
import json, os, re, time
from pathlib import Path
from typing import Any
import requests
TEXT_CHANNEL_ID = "1581837119977033810"
VOICE_CHANNEL_ID = "1575642619349041244"
WEBHOOK_URL = os.getenv("JARVIS_CALLS_WEBHOOK_URL", "").strip()
VOICE_URL = os.getenv("JARVIS_VOICE_ANNOUNCEMENT_URL", "").strip().rstrip("/")
VOICE_TOKEN = os.getenv("JARVIS_VOICE_ANNOUNCEMENT_TOKEN", "").strip()
ALERT_ASSET_DIR = Path(os.getenv("JARVIS_ALERT_ASSETS_DIR", str(Path(__file__).resolve().parent / "assets" / "alerts")))
ALERT_IMAGES = {
    "LIQUIDITY_SWEEP": ("liquidity_sweep.jpg", "image/jpeg"),
    "SNIPE": ("snipe.jpg", "image/jpeg"),
    "SCALP": ("scalp.jpg", "image/jpeg"),
    "RUG_PULL": ("rug_pull.jpg", "image/jpeg"),
    "WHALE": ("whale_detected.jpg", "image/jpeg"),
}
_session = requests.Session()
_verified_at = 0.0
_verified = False

def _verified_text_webhook() -> str:
    global _verified_at, _verified
    if not WEBHOOK_URL.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        print("Jarvis text alert blocked: dedicated webhook is missing or invalid.")
        return ""
    if not _verified or time.monotonic() - _verified_at > 60:
        try:
            response = _session.get(WEBHOOK_URL, timeout=8)
            response.raise_for_status()
            if str(response.json().get("channel_id", "")) != TEXT_CHANNEL_ID:
                _verified = False
                _verified_at = 0.0
                print("Jarvis text alert blocked: webhook channel ID mismatch.")
                return ""
            _verified = True
            _verified_at = time.monotonic()
        except Exception as exc:
            _verified = False
            _verified_at = 0.0
            print(f"Jarvis text webhook verification failed: {type(exc).__name__}.")
            return ""
    return WEBHOOK_URL if _verified else ""

def send_jarvis_webhook_alert(payload: dict[str, Any], *, edit_url: str | None = None,
                              alert_type: str | None = None) -> bool:
    """Send to verified #jarvis-calls; attach the matching local image when available."""
    webhook = _verified_text_webhook()
    if not webhook:
        return False
    try:
        if edit_url:
            if alert_type:
                print("Jarvis image attachment skipped for message edits; attachments are sent on new alerts.")
            if not edit_url.startswith(webhook.rstrip("/") + "/messages/"):
                print("Jarvis text edit blocked: message URL is outside the verified webhook.")
                return False
            response = _session.patch(edit_url, json=payload, timeout=12)
        else:
            image_spec = ALERT_IMAGES.get(str(alert_type or "").upper())
            image_path = ALERT_ASSET_DIR / image_spec[0] if image_spec else None
            if image_path and image_path.is_file():
                filename, mime_type = image_spec
                outgoing = dict(payload)
                embeds = outgoing.get("embeds") or []
                if embeds:
                    embeds = [dict(item) for item in embeds]
                    embeds[0]["image"] = {"url": "attachment://" + filename}
                    outgoing["embeds"] = embeds
                with image_path.open("rb") as image_file:
                    response = _session.post(webhook + "?wait=true",
                        data={"payload_json": json.dumps(outgoing)},
                        files={"files[0]": (filename, image_file, mime_type)}, timeout=15)
            else:
                if image_spec:
                    print(f"Jarvis alert image missing: {image_path}; sending text alert only.")
                response = _session.post(webhook + "?wait=true", json=payload, timeout=12)
        response.raise_for_status()
        return True
    except Exception as exc:
        print(f"Jarvis text alert delivery failed: {type(exc).__name__}.")
        return False

def classify_jarvis_alert(text: str) -> str | None:
    """Classify explicit positive event wording; ignore negative whale status text."""
    value = re.sub(r"[*_`]+", " ", str(text or "")).upper()
    negative_whale = any(term in value for term in ("NO CLEAR WHALE", "NO VERIFIED ALIGNED WHALE", "WHALE NOT CONFIRMED"))
    if "RUG PULL CONFIRMED" in value or "CONFIRMED RUG PULL" in value:
        return "RUG_PULL"
    if "LIQUIDITY SWEEP CONFIRMED" in value or "CONFIRMED LIQUIDITY SWEEP" in value:
        return "LIQUIDITY_SWEEP"
    if "SNIPE CONFIRMED" in value or "CONFIRMED SNIPE" in value:
        return "SNIPE"
    if "SCALP CALL" in value or "SCALP CONFIRMED" in value:
        return "SCALP"
    if not negative_whale and any(term in value for term in ("WHALE-SIZE UP WALL", "WHALE-SIZE DOWN WALL", "BIG BUYER / WHALE BID WALL", "BIG SELLER / WHALE ASK WALL")):
        return "WHALE"
    return None
def _voice_category(message: str) -> str | None:
    value = re.sub(r"[*_\x60<>]", " ", str(message)).upper()
    rules = (
        ("STOP_LOSS_PROTECTION", ("STOP LOSS", "STOP-LOSS", "SCALP STOP", "PROTECT / EXIT", "EXIT RISK", "STOP TRIGGER")),
        ("TAKE_PROFIT", ("TAKE PROFIT", "TAKE-PROFIT", "PROFIT TARGET", "SCALP TARGET", "PROFIT +", "SELL 50%", "TARGET HIT", "PARTIAL PROFIT")),
        ("CONFIRMED_FLIP", ("CONFIRMED FLIP", "FLIP CONFIRMED", "FLIP / REASSESS", "STRONG CONFIRMED REVERSAL", "FLIPPED")),
        ("WHALE_EVENT", ("WHALE",)),
        ("NEW_CALL", ("BUY PAPER", "NEW CALL", "NEW SIGNAL", "ENTRY FILTERS PASS")),
        ("MARKET_CHANGE", ("LIQUIDITY", "ORDER BOOK", "MARKET ALERT", "BREAKOUT", "BREAKDOWN", "VOLATILITY", "PRICE MOVE")),
    )
    for category, terms in rules:
        if any(term in value for term in terms):
            return category
    return None

def publish_jarvis_voice_announcement(message: str, *, event_id: str = "", category: str | None = None) -> bool:
    """Publish an event to the separate authenticated voice service, never a Discord webhook."""
    category = category or _voice_category(message)
    if not category:
        return False
    if not VOICE_URL or not VOICE_TOKEN:
        return False
    clean = re.sub(r"<[^>]*>", " ", str(message))
    clean = re.sub(r"[*_\x60]", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip()[:700]
    try:
        response = _session.post(
            VOICE_URL + "/announce",
            json={"event_id": event_id[:160], "category": category, "text": clean,
                  "voice_channel_id": VOICE_CHANNEL_ID},
            headers={"Authorization": "Bearer " + VOICE_TOKEN},
            timeout=4,
        )
        response.raise_for_status()
        return True
    except Exception as exc:
        print(f"Jarvis voice event queue unavailable: {type(exc).__name__}.")
        return False


def verified_jarvis_calls_webhook() -> str:
    """Return the dedicated webhook only after its actual channel ID is verified."""
    return _verified_text_webhook()
