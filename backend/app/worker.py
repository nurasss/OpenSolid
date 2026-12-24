"""Background job queue & standalone worker process (TZ p. 5, PERF-03 cancel support)."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cad.rebuild_engine import Feature, rebuild_part
from app.db.models import Job, Operation
from app.db.session import SessionLocal

logger = logging.getLogger("opensolid.worker")


def enqueue_job(
    db: Session,
    org_id: str,
    kind: str,
    payload: dict[str, Any],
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
    )
    db.add(op)
    db.flush()
    db.add(job)
    db.flush()
    return op, job


def process_one_job(db: Session, org_id: str | None = None) -> bool:
    """Claim and process a single queued job. Returns True if a job was processed."""
    stmt = select(Job).where(Job.status == "queued")
    if org_id:
        stmt = stmt.where(Job.org_id == org_id)
    stmt = stmt.order_by(Job.created_at.asc()).limit(1)
    job = db.execute(stmt).scalar_one_or_none()
    if job is None:
        return False

    op = db.get(Operation, job.operation_id)
    if job.cancel_requested or (op and op.cancel_requested):
        job.status = "canceled"
        if op:
            op.status = "canceled"
            op.progress_pct = 0
        db.commit()
        return True

    job.status = "running"
    job.attempts += 1
    if op:
        op.status = "running"
        op.progress_pct = 20
    db.commit()

    try:
        if job.kind == "rebuild_part":
            feats = [Feature.from_dict(f) for f in job.payload.get("features", [])]
            report = rebuild_part(feats)
            result: dict[str, Any] = report.to_dict()
            if report.body is not None:
                result["metrics"] = report.body.to_metrics_dict()
        elif job.kind == "create_revision":
            result = {
                "artifactId": job.payload.get("artifactId"),
                "rev": job.payload.get("rev"),
                "status": "committed",
            }
        else:
            result = {"echo": job.payload, "processed": True}

        db.refresh(job)
        if op:
            db.refresh(op)
        if job.cancel_requested or (op and op.cancel_requested):
            job.status = "canceled"
            if op:
                op.status = "canceled"
        else:
            job.status = "completed"
            if op:
                op.status = "completed"
                op.progress_pct = 100
                op.result = result
        db.commit()
    except Exception as exc:
        logger.exception("Job %s failed", job.job_id)
        job.status = "failed"
        if op:
            op.status = "failed"
            op.error = {"code": "JOB_FAILED", "detail": str(exc)}
        db.commit()
    return True


def run_worker_loop(poll_interval_s: float = 0.5) -> None:
    logger.info("OpenSolid background worker started (poll=%.2fs)", poll_interval_s)
    while True:
        with SessionLocal() as db:
            did_work = process_one_job(db)
        if not did_work:
            time.sleep(poll_interval_s)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_worker_loop()
