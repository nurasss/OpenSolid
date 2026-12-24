"""Semantic request fingerprinting & Idempotency-Key verification (SYNC-11, SYNC-12).

Mandatory check order (SYNC-12):
1. Verify caller permissions & scope (403) BEFORE calling these helpers.
2. Match known (org_id, scope, idempotency_key) against semantic fingerprint:
   - Exact match -> replay stored status_code & response_body
   - Mismatch -> 409 OP_MISMATCH
   - Stored null fingerprint (legacy unverifiable key) -> 409 OP_UNVERIFIED
3. Only for NEW operations check If-Match base revision (412).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ProblemError
from app.db.models import IdempotencyRecord


def compute_semantic_fingerprint(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_idempotency(
    db: Session,
    org_id: str,
    scope: str,
    idempotency_key: str | None,
    fingerprint: str,
    trace_id: str,
) -> tuple[int, dict[str, Any]] | None:
    """Return stored (status_code, response_body) on exact replay, else None for new op."""
    if not idempotency_key:
        return None
    rec = db.execute(
        select(IdempotencyRecord).where(
            IdempotencyRecord.org_id == org_id,
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if rec is None:
        return None
    if rec.fingerprint is None:
        raise ProblemError(
            409,
            "OP_UNVERIFIED",
            "Legacy unverified idempotency key",
            f"Idempotency-Key '{idempotency_key}' exists without a verifiable semantic fingerprint.",
            "Fetch the current resource state via GET and submit a new operation with a fresh Idempotency-Key.",
            trace_id=trace_id,
        )
    if rec.fingerprint != fingerprint:
        raise ProblemError(
            409,
            "OP_MISMATCH",
            "Idempotency key payload mismatch",
            f"Idempotency-Key '{idempotency_key}' was previously used with a different request payload.",
            "Use a new Idempotency-Key for a modified operation or resend the exact original payload.",
            trace_id=trace_id,
        )
    return rec.status_code, dict(rec.response_body)


def store_idempotency(
    db: Session,
    org_id: str,
    scope: str,
    idempotency_key: str | None,
    fingerprint: str,
    status_code: int,
    response_body: dict[str, Any],
) -> None:
    if not idempotency_key:
        return
    db.add(
        IdempotencyRecord(
            org_id=org_id,
            scope=scope,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
            status_code=status_code,
            response_body=response_body,
        )
    )
    db.flush()


def parse_if_match_rev(header: str | None) -> int | None:
    if not header:
        return None
    cleaned = header.strip().strip('"').strip("'")
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:].strip('"')
    if cleaned.lower().startswith("rev-"):
        cleaned = cleaned[4:]
    if cleaned == "*":
        return None
    return int(cleaned)
