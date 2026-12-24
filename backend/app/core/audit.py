"""Append-only audit trail with secret/content scrubbing (SEC-04)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.security import Principal
from app.db.models import AuditLog

FORBIDDEN_META_KEYS = frozenset({
    "password", "token", "secret", "authorization", "api_key", "apikey",
    "credential", "session_token", "x-session-token", "screen", "screenshot",
    "document_text", "full_text", "snapshot",
})


def _scrub_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    if not meta:
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in meta.items():
        if k.lower() in FORBIDDEN_META_KEYS:
            cleaned[k] = "[REDACTED]"
        elif isinstance(v, dict):
            cleaned[k] = _scrub_meta(v)
        elif isinstance(v, str) and len(v) > 512:
            cleaned[k] = v[:120] + "...[TRUNCATED]"
        else:
            cleaned[k] = v
    return cleaned


def log_audit(
    db: Session,
    principal: Principal,
    action: str,
    target_type: str,
    target_id: str,
    outcome: str = "ok",
    prev_rev: int | None = None,
    new_rev: int | None = None,
    meta: dict[str, Any] | None = None,
) -> AuditLog:
    entry = AuditLog(
        occurred_at=datetime.now(UTC),
        org_id=principal.org_id,
        actor_id=principal.user_id,
        actor_role=principal.role,
        action=action,
        target_type=target_type,
        target_id=target_id,
        prev_rev=prev_rev,
        new_rev=new_rev,
        trace_id=principal.trace_id,
        outcome=outcome,
        meta=_scrub_meta(meta),
    )
    db.add(entry)
    db.flush()
    return entry


def serialize_audit_row(row: AuditLog) -> dict[str, Any]:
    ts = row.occurred_at
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return {
        "id": row.id,
        "occurredAt": ts.isoformat().replace("+00:00", "Z") if ts else "",
        "orgId": row.org_id,
        "actorId": row.actor_id,
        "actorRole": row.actor_role,
        "action": row.action,
        "targetType": row.target_type,
        "targetId": row.target_id,
        "prevRev": row.prev_rev,
        "newRev": row.new_rev,
        "traceId": row.trace_id,
        "outcome": row.outcome,
        "meta": row.meta,
    }


def list_audit_logs(
    db: Session,
    org_id: str,
    action: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    stmt = select(AuditLog).where(AuditLog.org_id == org_id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    stmt = stmt.order_by(AuditLog.id.desc()).limit(min(limit, 1000))
    return [serialize_audit_row(r) for r in db.execute(stmt).scalars().all()]


def purge_expired_audit_logs(db: Session, org_id: str, retention_days: int = 365) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    res = db.execute(
        delete(AuditLog).where(AuditLog.org_id == org_id, AuditLog.occurred_at < cutoff)
    )
    db.commit()
    return int(getattr(res, "rowcount", 0) or 0)
