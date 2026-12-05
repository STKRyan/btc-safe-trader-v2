"""Safe discovery of sports exposed by the configured GetOdds account."""
from __future__ import annotations

import re
from typing import Any

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,79}$")


def normalize_sports_catalog(payload: Any) -> list[dict]:
    """Validate and de-duplicate provider sports without inventing coverage."""
    if not isinstance(payload, list):
        return []
    seen: set[str] = set()
    sports: list[dict] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().lower()
        if not _KEY_RE.fullmatch(key) or key in seen:
            continue
        # Provider's active flag is authoritative when supplied.
        active = item.get("active")
        if active is False or (isinstance(active, str) and active.strip().lower() in {"false", "0", "inactive"}):
            continue
        title = str(item.get("title") or key.replace("_", " ").title()).strip()[:100]
        group = str(item.get("group") or "Other").strip()[:80]
        seen.add(key)
        sports.append({
            "key": key,
            "title": title or key,
            "group": group or "Other",
            "active": True,
            "has_outrights": bool(item.get("has_outrights", False)),
        })
    return sports
