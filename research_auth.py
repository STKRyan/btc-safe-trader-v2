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
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()[:12] if token else "missing"


def internal_research_headers():
    token = _shared_token()
    if token and not getattr(internal_research_headers, "_logged", False):
        print("OBSIDIAN_RESEARCH_AUTH_CLIENT fingerprint=" + _fingerprint(token), flush=True)
        internal_research_headers._logged = True
    return {RESEARCH_HEADER: token} if token else {}


def internal_research_authorized(path, supplied_token):
    expected = _shared_token()
    supplied = str(supplied_token or "").strip()
    if expected and not getattr(internal_research_authorized, "_logged", False):
        print("OBSIDIAN_RESEARCH_AUTH_SERVER fingerprint=" + _fingerprint(expected), flush=True)
        internal_research_authorized._logged = True
    normalized_path = str(path or "").rstrip("/")
    allowed_paths = {
        RESEARCH_PATH,
        "/api/v1/jarvis/initial-call",
        "/api/v1/jarvis/worker-notification",
        "/api/v1/jarvis/worker-strategy-update",
    }
    allowed_path = normalized_path in allowed_paths
    matched = bool(allowed_path and expected and supplied and hmac.compare_digest(supplied, expected))
    if not matched:
        print(
            "OBSIDIAN_RESEARCH_AUTH_DENIED path=" + normalized_path
            + " allowed=" + str(allowed_path).lower()
            + " token_present=" + str(bool(supplied)).lower()
            + " expected_present=" + str(bool(expected)).lower(),
            flush=True,
        )
    if allowed_path and expected and supplied and not matched:
        print(
            "OBSIDIAN_RESEARCH_AUTH_MISMATCH path=" + str(path)
            + " expected_fp=" + _fingerprint(expected)
            + " supplied_fp=" + _fingerprint(supplied),
            flush=True,
        )
    return matched
