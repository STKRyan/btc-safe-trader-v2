"""Stable worker-shard configuration and deterministic job assignment.

This module is intentionally independent of database access so its invariants
can be tested without touching a production database.
"""
from __future__ import annotations

import hashlib
import json
import os


def load_worker_shard_config(environ=None):
    """Return (shard_id, shard_count), defaulting to a single safe worker.

    When neither variable is configured, legacy single-worker behavior is
    preserved. If only one is configured, the other receives its safe default.
    Invalid values fail fast rather than silently placing work on the wrong
    shard.
    """
    env = os.environ if environ is None else environ
    raw_count = env.get("WORKER_SHARD_COUNT")
    raw_id = env.get("WORKER_SHARD_ID")
    count = 1 if raw_count is None or not str(raw_count).strip() else int(raw_count)
    shard_id = 0 if raw_id is None or not str(raw_id).strip() else int(raw_id)
    if count < 1:
        raise ValueError("WORKER_SHARD_COUNT must be at least 1")
    if shard_id < 0 or shard_id >= count:
        raise ValueError(
            f"WORKER_SHARD_ID must be between 0 and {count - 1}; got {shard_id}"
        )
    return shard_id, count


def stable_shard_for_job(*job_parts, shard_count):
    """Map a logical job key to a stable shard using SHA-256 (never hash())."""
    if int(shard_count) < 1:
        raise ValueError("shard_count must be at least 1")
    if not job_parts:
        raise ValueError("at least one job-key part is required")
    canonical = json.dumps(
        job_parts, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
        default=str,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=False) % int(shard_count)


def job_belongs_to_worker_shard(*job_parts, shard_id, shard_count):
    """Whether this worker owns the stable assignment for the supplied job."""
    shard_id = int(shard_id)
    shard_count = int(shard_count)
    if shard_count < 1 or shard_id < 0 or shard_id >= shard_count:
        raise ValueError("invalid worker shard configuration")
    return stable_shard_for_job(*job_parts, shard_count=shard_count) == shard_id
