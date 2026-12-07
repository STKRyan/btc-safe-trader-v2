"""Private service-to-service authentication for the background research worker."""

import hashlib
import hmac
import os

RESEARCH_PATH = "/api/v1/market/research"
RESEARCH_HEADER = "X-Obsidian-Research-Token"


def _shared_token():
    # A dedicated service-to-service secret avoids unrelated legacy env-group overrides.
    return (
        os.getenv("JARVIS_WORKER_SHARED_TOKEN", "").strip()
        or os.getenv("OBSIDIAN_RESEARCH_TOKEN", "").strip()
    )


def _fingerprint(token):
    # A full SHA-256 digest is safe to log and lets the web service authorize
    # the worker's existing secret without exposing or copying the secret.
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest() if token else "missing"


def _accepted_fingerprints():
    raw = os.getenv("OBSIDIAN_WORKER_TOKEN_SHA256_ALLOWLIST", "")
    return {
        item.strip().lower()
        for item in raw.replace(",", " ").split()
        if len(item.strip()) == 64
        and all(char in "0123456789abcdefABCDEF" for char in item.strip())
    }


def internal_research_headers():
    token = _shared_token()
    if token and not getattr(internal_research_headers, "_logged", False):
        print("OBSIDIAN_RESEARCH_AUTH_CLIENT fingerprint=" + _fingerprint(token), flush=True)
        internal_research_headers._logged = True
    return {RESEARCH_HEADER: token} if token else {}


def internal_research_authorized(path, supplied_token):
    normalized_path = str(path or "").rstrip("/")
    allowed_paths = {
        RESEARCH_PATH,
        "/api/v1/jarvis/initial-call",
        "/api/v1/jarvis/worker-notification",
        "/api/v1/jarvis/worker-strategy-update",
    }
    # This helper is also consulted by the general API middleware. Ordinary
    # member/browser routes are not worker-auth routes and should stay quiet.
    if normalized_path not in allowed_paths:
        return False

    expected = _shared_token()
    supplied = str(supplied_token or "").strip()
    if expected and not getattr(internal_research_authorized, "_logged", False):
        print("OBSIDIAN_RESEARCH_AUTH_SERVER fingerprint=" + _fingerprint(expected), flush=True)
        internal_research_authorized._logged = True
    supplied_fingerprint = _fingerprint(supplied) if supplied else ""
    accepted_fingerprints = _accepted_fingerprints()
    matched = bool(
        supplied and (
            (expected and hmac.compare_digest(supplied, expected))
            or supplied_fingerprint in accepted_fingerprints
        )
    )
    if not matched:
        print(
            "OBSIDIAN_RESEARCH_AUTH_DENIED path=" + normalized_path
            + " token_present=" + str(bool(supplied)).lower()
            + " expected_present=" + str(bool(expected)).lower(),
            flush=True,
        )
    if expected and supplied and not matched:
        print(
            "OBSIDIAN_RESEARCH_AUTH_MISMATCH path=" + normalized_path
            + " expected_fp=" + _fingerprint(expected)
            + " supplied_fp=" + supplied_fingerprint,
            flush=True,
        )
    return matched
