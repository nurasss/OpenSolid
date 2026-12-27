"""Background job queue & standalone worker process (TZ p. 5, JOB-01..03, PERF-03 cancel support).

Guarantees:
- Atomic job claim with worker_id & lease_until (supports PostgreSQL FOR UPDATE SKIP LOCKED
  and SQLite conditional UPDATE).
- Recovers expired leases back to `queued` up to `max_attempts`.
- For `create_revision`, computes OCCT geometry outside the commit lock, then re-checks
  membership permissions, cancellation, worker lease ownership, and `expectedRev` before
  calling the SAME `commit_revision_transaction()` used by the synchronous API.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.cad.rebuild_engine import Feature, rebuild_part
from app.core.security import Principal, is_local_mode, validate_database_password
from app.db import session as db_sess
from app.db.models import Artifact, Job, Membership, Operation, Revision, User
from app.services.revision_service import (
    ConcurrentWriteError,
    commit_revision_transaction,
    compute_geometry_hash,
    create_conflict,
    snapshot_version_of,
)

logger = logging.getLogger("opensolid.worker")
DEFAULT_LEASE_SECONDS = 60


def _utcnow() -> datetime:
    return datetime.now(UTC)


def enqueue_job(
    db: Session,
    org_id: str,
    kind: str,
    payload: dict[str, Any],
    max_attempts: int = 3,
) -> tuple[Operation, Job]:
    op_id = f"op-{uuid.uuid4().hex[:12]}"
    job_id = f"job-{uuid.uuid4().hex[:12]}"
    op = Operation(
        operation_id=op_id,
        org_id=org_id,
        kind=kind,
        status="pending",
        progress_pct=0,
    )
    job = Job(
        job_id=job_id,
        org_id=org_id,
        operation_id=op_id,
        kind=kind,
        payload=payload,
        status="queued",
        max_attempts=max_attempts,
    )
    db.add(op)
    db.flush()
    db.add(job)
    db.flush()
    return op, job


def recover_expired_leases(db: Session) -> int:
    """Re-queue jobs whose worker lease expired; fail jobs exceeding max_attempts."""
    now = _utcnow()
    expired = db.execute(
        select(Job).where(
            Job.status == "running",
            Job.lease_until.is_not(None),
            Job.lease_until < now,
        )
    ).scalars().all()
    count = 0
    for j in expired:
        op = db.get(Operation, j.operation_id)
        if j.attempts >= (j.max_attempts or 3):
            j.status = "failed"
            j.worker_id = None
            j.lease_until = None
            if op:
                op.status = "failed"
                op.error = {"code": "LEASE_EXHAUSTED", "detail": "Worker lease expired after max attempts."}
        else:
            j.status = "queued"
            j.worker_id = None
            j.lease_until = None
            if op and op.status == "running":
                op.status = "pending"
        count += 1
    if count:
        db.commit()
    return count


def _claim_next_job(db: Session, worker_id: str, org_id: str | None = None) -> Job | None:
    now = _utcnow()
    lease_until = now + timedelta(seconds=DEFAULT_LEASE_SECONDS)
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"

    stmt = (
        select(Job)
        .where(
            or_(
                Job.status == "queued",
                and_(Job.status == "running", Job.lease_until.is_not(None), Job.lease_until < now),
            )
        )
        .order_by(Job.created_at.asc())
        .limit(1)
    )
    if org_id:
        stmt = stmt.where(Job.org_id == org_id)
    if dialect == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    candidate = db.execute(stmt).scalar_one_or_none()
    if candidate is None:
        return None

    # Atomic conditional claim ensures two racing workers cannot both claim the same job
    res = db.execute(
        update(Job)
        .where(
            Job.job_id == candidate.job_id,
            Job.status == candidate.status,
        )
        .values(
            status="running",
            worker_id=worker_id,
            lease_until=lease_until,
            attempts=Job.attempts + 1,
        )
    )
    if getattr(res, "rowcount", 0) != 1:
        db.rollback()
        return None

    op = db.get(Operation, candidate.operation_id)
    if op and not op.cancel_requested:
        op.status = "running"
        op.progress_pct = 20
    db.commit()
    return db.get(Job, candidate.job_id)


def _resolve_job_principal(db: Session, payload: dict[str, Any], org_id: str) -> Principal | None:
    user_id = str(payload.get("userId", "usr_local_admin"))
    fallback_role = str(payload.get("role", "editor"))
    trace_id = str(payload.get("traceId", f"job-{uuid.uuid4().hex[:8]}"))
    user = db.get(User, user_id)
    if user is not None and not user.is_active:
        return None
    mem = db.execute(
        select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    ).scalar_one_or_none()

    if mem is not None:
        return Principal(
            org_id=org_id,
            user_id=user_id,
            role=mem.role,
            can_export=mem.can_export,
            can_remote_assist=mem.can_remote_assist,
            trace_id=trace_id,
        )

    if not is_local_mode():
        return None

    return Principal(
        org_id=org_id,
        user_id=user_id,
        role=fallback_role,
        can_export=fallback_role in ("admin", "publisher", "editor"),
        can_remote_assist=False,
        trace_id=trace_id,
    )


def _fail_operation(
    db: Session,
    job: Job,
    op: Operation | None,
    code: str,
    detail: str,
    diagnostics: dict[str, Any] | None = None,
) -> None:
    job.status = "failed"
    job.worker_id = None
    job.lease_until = None
    if op:
        op.status = "failed"
        err: dict[str, Any] = {"code": code, "detail": detail}
        if diagnostics:
            err["diagnostics"] = diagnostics
        op.error = err
    db.commit()


class _LeaseHeartbeat:
    """Extends the lease of a running job from its own session until the work is done."""

    def __init__(self, bind: Any, job_id: str, worker_id: str) -> None:
        self._bind, self._job_id, self._worker_id = bind, job_id, worker_id
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"lease-{job_id}", daemon=True)

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_exc: object) -> None:
        self._done.set()
        self._thread.join(timeout=10)

    def _run(self) -> None:
        while not self._done.wait(DEFAULT_LEASE_SECONDS / 3):
            try:
                with Session(bind=self._bind) as db:
                    db.execute(
                        update(Job)
                        .where(Job.job_id == self._job_id, Job.worker_id == self._worker_id, Job.status == "running")
                        .values(lease_until=_utcnow() + timedelta(seconds=DEFAULT_LEASE_SECONDS))
                    )
                    db.commit()
            except Exception:
                logger.warning("Could not renew the lease of job %s", self._job_id, exc_info=True)


def process_one_job(
    db: Session,
    org_id: str | None = None,
    worker_id: str | None = None,
) -> bool:
    """Claim and process a single queued job. Returns True if a job was processed."""
    wid = worker_id or f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    job = _claim_next_job(db, wid, org_id=org_id)
    if job is None:
        return False
    with _LeaseHeartbeat(db.get_bind(), job.job_id, wid):
        return _process_claimed_job(db, job, wid)


def _process_claimed_job(db: Session, job: Job, wid: str) -> bool:
    op = db.get(Operation, job.operation_id)
    if job.cancel_requested or (op and op.cancel_requested):
        job.status = "canceled"
        job.worker_id = None
        job.lease_until = None
        if op:
            op.status = "canceled"
            op.progress_pct = 0
        db.commit()
        return True

    payload = dict(job.payload or {})
    try:
        if job.kind == "rebuild_part":
            feats = [Feature.from_dict(f) for f in payload.get("features", [])]
            report = rebuild_part(feats)
            result: dict[str, Any] = report.to_dict()
            if report.body is not None:
                result["metrics"] = report.body.to_metrics_dict()

            db.refresh(job)
            if op:
                db.refresh(op)
            if job.worker_id != wid:
                db.rollback()
                return True
            if job.cancel_requested or (op and op.cancel_requested):
                job.status = "canceled"
                job.worker_id = None
                job.lease_until = None
                if op:
                    op.status = "canceled"
            else:
                job.status = "completed"
                job.worker_id = None
                job.lease_until = None
                if op:
                    op.status = "completed"
                    op.progress_pct = 100
                    op.result = result
            db.commit()
            return True

        if job.kind == "create_revision":
            artifact_id = payload.get("artifactId")
            snapshot = payload.get("snapshot")
            if not artifact_id or snapshot is None:
                _fail_operation(
                    db,
                    job,
                    op,
                    "INVALID_JOB_PAYLOAD",
                    "Async create_revision job is missing artifactId or snapshot.",
                )
                return True

            art = db.execute(
                select(Artifact).where(
                    Artifact.org_id == job.org_id,
                    Artifact.artifact_id == str(artifact_id),
                )
            ).scalar_one_or_none()
            if art is None:
                _fail_operation(db, job, op, "NOT_FOUND", f"Artifact '{artifact_id}' not found.")
                return True

            # Compute geometry OUTSIDE the final commit lock
            metrics: dict[str, Any] = dict(payload.get("metrics") or {})
            release_blocked = False
            ghash: str | None = None
            if art.kind == "part" and snapshot.get("features"):
                feats = [Feature.from_dict(f) for f in snapshot["features"]]
                rep = rebuild_part(feats)
                release_blocked = rep.release_blocked
                if rep.body is not None:
                    metrics = rep.body.to_metrics_dict()
                    ghash = compute_geometry_hash(metrics, snapshot=snapshot)

            # Re-read fresh DB state for commit-time guards (JOB-02, JOB-03)
            db.refresh(job)
            if op:
                db.refresh(op)
            if job.worker_id != wid:
                db.rollback()
                return True
            if job.cancel_requested or (op and op.cancel_requested):
                job.status = "canceled"
                job.worker_id = None
                job.lease_until = None
                if op:
                    op.status = "canceled"
                    op.progress_pct = 0
                db.commit()
                return True

            principal = _resolve_job_principal(db, payload, job.org_id)
            if principal is None or not principal.has_perm("edit"):
                _fail_operation(
                    db,
                    job,
                    op,
                    "FORBIDDEN",
                    "Caller no longer has 'edit' permission to commit this background revision.",
                )
                return True

            art = db.execute(
                select(Artifact).where(
                    Artifact.org_id == job.org_id,
                    Artifact.artifact_id == str(artifact_id),
                )
            ).scalar_one()
            expected_rev = int(payload["expectedRev"]) if payload.get("expectedRev") is not None else art.current_rev
            expected_ver = payload.get("expectedSnapshotVersion")
            stale = expected_rev != art.current_rev or (
                expected_ver is not None and int(expected_ver) != snapshot_version_of(art)
            )
            if not stale:
                try:
                    result = commit_revision_transaction(
                        db,
                        principal,
                        art,
                        snapshot,
                        metrics=metrics,
                        release_blocked=release_blocked,
                        geometry_hash=ghash,
                        idempotency_key=payload.get("idempotencyKey"),
                    )
                except ConcurrentWriteError:
                    db.rollback()
                    db.refresh(art)
                    stale = True
            if stale:
                rows = {
                    r.rev: r
                    for r in db.execute(
                        select(Revision).where(
                            Revision.artifact_id == art.artifact_id,
                            Revision.rev.in_([art.current_rev, expected_rev]),
                        )
                    ).scalars()
                }
                cfl = create_conflict(
                    db,
                    job.org_id,
                    art,
                    author_id=principal.user_id,
                    base_rev=expected_rev,
                    base_snapshot_version=int(expected_ver) if expected_ver is not None else None,
                    base_snapshot=(
                        rows[expected_rev].snapshot
                        if expected_rev in rows and expected_rev != art.current_rev
                        else {}
                    ),
                    local_snapshot=snapshot,
                    server_snapshot=rows[art.current_rev].snapshot if art.current_rev in rows else {},
                )
                _fail_operation(
                    db,
                    job,
                    op,
                    "PRECONDITION_FAILED",
                    f"Expected rev {expected_rev}, but current rev is {art.current_rev}.",
                    diagnostics={"conflictId": cfl.conflict_id, "serverRev": art.current_rev},
                )
                return True

            job.status = "completed"
            job.worker_id = None
            job.lease_until = None
            if op:
                op.status = "completed"
                op.progress_pct = 100
                op.result = result
            db.commit()
            return True

        # Fallback for generic jobs
        result = {"echo": payload, "processed": True}
        db.refresh(job)
        if op:
            db.refresh(op)
        job.status = "completed"
        job.worker_id = None
        job.lease_until = None
        if op:
            op.status = "completed"
            op.progress_pct = 100
            op.result = result
        db.commit()
    except OperationalError:
        # The database is unavailable or busy, the job itself did not fail: the lease returns it to the queue.
        db.rollback()
        raise
    except Exception as exc:
        logger.exception("Job %s failed", job.job_id)
        db.rollback()
        job_row = db.get(Job, job.job_id)
        op_row = db.get(Operation, job.operation_id)
        if job_row is not None:
            _fail_operation(db, job_row, op_row, "JOB_FAILED", str(exc))
    return True


def run_worker_loop(poll_interval_s: float = 0.5) -> None:
    validate_database_password()
    wid = f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    logger.info("OpenSolid background worker %s started (poll=%.2fs)", wid, poll_interval_s)
    pause = poll_interval_s
    while True:
        try:
            with db_sess.SessionLocal() as db:
                recover_expired_leases(db)
                did_work = process_one_job(db, worker_id=wid)
        except Exception:
            pause = min(max(pause, 0.5) * 2, 30.0)
            logger.exception("Worker cycle failed, next attempt in %.0f s", pause)
            time.sleep(pause)
            continue
        pause = poll_interval_s
        if not did_work:
            time.sleep(poll_interval_s)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_worker_loop()
