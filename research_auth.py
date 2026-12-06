"""Private service-to-service authentication for the background research worker."""

import hmac
import os

RESEARCH_PATH = "/api/v1/market/research"
RESEARCH_HEADER = "X-Obsidian-Research-Token"


def internal_research_headers():
    token = os.getenv("OBSIDIAN_RESEARCH_TOKEN", "").strip()
    return {RESEARCH_HEADER: token} if token else {}


def internal_research_authorized(path, supplied_token):
    expected = os.getenv("OBSIDIAN_RESEARCH_TOKEN", "").strip()
    supplied = str(supplied_token or "").strip()
    return bool(
        path in (RESEARCH_PATH, "/api/v1/jarvis/initial-call")
        and expected
        and supplied
        and hmac.compare_digest(supplied, expected)
    )
