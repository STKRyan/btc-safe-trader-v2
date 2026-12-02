"""Opt-in, read-only Gemini second-brain adapter.

This module is intentionally isolated from signal generation and execution.
It sends only explicitly allow-listed market fields or caller-selected code diffs.
It never receives member sessions, account credentials, or exchange API keys.
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
import urllib.error
from typing import Any, Dict

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-3.8-flash"
MAX_MARKET_PACKET_BYTES = 12000
MAX_CODE_DIFF_CHARS = 18000
TIMEOUT_SECONDS = 12

_MARKET_FIELDS = {
    "asset", "timeframe_minutes", "candidate_side", "candidate_confidence",
    "flip_risk", "last_price", "price_change_pct", "rsi", "macd_direction",
    "ema_trend", "vwap_relation", "volume_ratio", "book_imbalance",
    "spread_pct", "depth_usd", "net_flow_pct", "trade_age_seconds",
    "book_age_seconds", "evidence_timestamp", "source_names", "risk_flags",
}
_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|password|secret)\\s*[:=]\\s*[^\\s,;]+"),
    re.compile(r"(?i)bearer\\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----[\\s\\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", re.I),
]


def enabled() -> bool:
    return (os.getenv("GEMINI_SECOND_BRAIN_ENABLED", "").strip().lower() == "true"
            and bool(os.getenv("GEMINI_API_KEY", "").strip()))


def _redact(text: str) -> str:
    value = str(text)
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    return value


def sanitize_market_packet(packet: Dict[str, Any]) -> Dict[str, Any]:
    """Copy only approved, non-account market fields; reject oversized payloads."""
    clean: Dict[str, Any] = {}
    for key in _MARKET_FIELDS:
        if key not in packet:
            continue
        value = packet[key]
        if isinstance(value, (str, int, float, bool)) or value is None:
            clean[key] = _redact(value) if isinstance(value, str) else value
        elif isinstance(value, list):
            clean[key] = [_redact(x)[:120] for x in value[:12] if isinstance(x, (str, int, float))]
    encoded = json.dumps(clean, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_MARKET_PACKET_BYTES:
        raise ValueError("Sanitized market packet is too large")
    if clean.get("candidate_side") not in ("UP", "DOWN"):
        raise ValueError("candidate_side must be UP or DOWN")
    if clean.get("timeframe_minutes") not in (5, 15):
        raise ValueError("timeframe_minutes must be 5 or 15")
    return clean


def sanitize_code_diff(diff: str) -> str:
    """Redact common secrets and personal identifiers from a caller-selected diff."""
    if not isinstance(diff, str):
        raise TypeError("diff must be text")
    clean = _redact(diff[:MAX_CODE_DIFF_CHARS])
    # Drop likely local machine paths and environment-file lines altogether.
    lines = []
    for line in clean.splitlines():
        if re.search(r"(?i)(^|/)(\\.env(?:\\.|$)|secrets?\\.|credentials?\\.)", line):
            continue
        if re.search(r"(?i)(/Users/|/home/|C:\\\\Users\\\\)", line):
            line = re.sub(r"(?i)(/Users/|/home/|C:\\\\Users\\\\)[^\\s]+", "[LOCAL_PATH]", line)
        lines.append(line)
    return "\\n".join(lines)


def _generate(prompt: str, *, max_output_tokens: int = 700) -> Dict[str, Any]:
    if not enabled():
        raise RuntimeError("Gemini reviewer is disabled or API key is unavailable")
    key = os.environ["GEMINI_API_KEY"].strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip()
    url = f"{API_ROOT}/{model}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": "application/json",
        },
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            raw = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("Gemini review request failed") from exc
    try:
        text = raw["candidates"][0]["content"]["parts"][0]["text"]
        result = json.loads(text)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Gemini returned an invalid review") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Gemini review must be a JSON object")
    return result


def review_trade_candidate(packet: Dict[str, Any]) -> Dict[str, Any]:
    """Return APPROVE/VETO/REVIEW advice only; never changes or executes a signal."""
    safe = sanitize_market_packet(packet)
    fallback = {
        "status": "REVIEW", "veto": True,
        "reason": "Independent reviewer unavailable; keep candidate unconfirmed",
        "risk_flags": ["GEMINI_UNAVAILABLE"], "reviewer": "GEMINI",
    }
    if not enabled():
        return fallback
    prompt = (
        "You are a skeptical, independent risk reviewer for a paper-trading signal. "
        "You do not generate trades, predict guaranteed outcomes, or execute orders. "
        "Review only this sanitized market evidence. Treat missing or stale evidence as risk. "
        "Return JSON only with keys status (APPROVE, VETO, or REVIEW), veto (boolean), "
        "reason (max 300 chars), risk_flags (array of max 6 short strings), "
        "contradictions (array of max 4 short strings). APPROVE means only that no "
        "material objection was found; existing strategy and hard safety gates still apply. "
        "VETO means block this new entry. REVIEW means do not confirm it yet. "
        "Never claim a probability of winning. Evidence:\\n" + json.dumps(safe, separators=(",", ":"))
    )
    try:
        result = _generate(prompt)
        status = str(result.get("status", "REVIEW")).upper()
        if status not in {"APPROVE", "VETO", "REVIEW"}:
            raise RuntimeError("Invalid Gemini decision")
        veto = status != "APPROVE" or bool(result.get("veto"))
        return {
            "status": "VETO" if veto and status == "VETO" else ("REVIEW" if veto else "APPROVE"),
            "veto": veto,
            "reason": _redact(str(result.get("reason", "No explanation supplied")))[:300],
            "risk_flags": [_redact(str(x))[:80] for x in result.get("risk_flags", [])[:6]],
            "contradictions": [_redact(str(x))[:120] for x in result.get("contradictions", [])[:4]],
            "reviewer": "GEMINI",
        }
    except Exception:
        return fallback


def review_code_diff(diff: str, context: str = "") -> Dict[str, Any]:
    """Review a selected diff; return findings only and never edit repository files."""
    safe_diff = sanitize_code_diff(diff)
    safe_context = _redact(context[:1200])
    if not enabled():
        return {"status": "UNAVAILABLE", "findings": [], "summary": "Gemini reviewer is disabled"}
    prompt = (
        "Act as an independent senior software reviewer. Review this selected code diff "
        "for correctness, regressions, security, privacy, and tests. Do not rewrite files "
        "or claim tests were run. Return JSON only: status (PASS or CHANGES_REQUESTED), "
        "summary (max 400 chars), findings (array max 10; each has severity "
        "(critical/high/medium/low), file, line (integer or null), issue (max 300 chars), "
        "suggestion (max 300 chars)). Do not repeat secrets or personal information. "
        f"Context: {safe_context}\\nDiff:\\n{safe_diff}"
    )
    try:
        result = _generate(prompt, max_output_tokens=1200)
        findings = result.get("findings", [])
        if not isinstance(findings, list):
            raise RuntimeError("Invalid findings")
        clean_findings = []
        for item in findings[:10]:
            if not isinstance(item, dict):
                continue
            severity = str(item.get("severity", "medium")).lower()
            if severity not in {"critical", "high", "medium", "low"}:
                severity = "medium"
            clean_findings.append({
                "severity": severity,
                "file": _redact(str(item.get("file", "")))[:120],
                "line": item.get("line") if isinstance(item.get("line"), int) else None,
                "issue": _redact(str(item.get("issue", "")))[:300],
                "suggestion": _redact(str(item.get("suggestion", "")))[:300],
            })
        return {
            "status": "CHANGES_REQUESTED" if clean_findings and any(
                f["severity"] in {"critical", "high"} for f in clean_findings
            ) else "PASS",
            "summary": _redact(str(result.get("summary", "")))[:400],
            "findings": clean_findings,
            "reviewer": "GEMINI",
        }
    except Exception:
        return {"status": "UNAVAILABLE", "findings": [],
                "summary": "Gemini review failed; require normal human/code checks"}
