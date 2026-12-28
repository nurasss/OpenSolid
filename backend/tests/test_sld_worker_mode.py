"""SLD-WORKER-MODE: the worker applies the same rights as the API."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from sqlalchemy import delete, select

from app.db import session as db_sess
from app.db.models import Membership, Operation, Revision, User
from app.worker import enqueue_job, process_one_job

ROOT = Path(__file__).resolve().parents[2]


def test_compose_runs_api_and_worker_in_the_same_mode() -> None:
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    api = services["api"]["environment"].get("OPENSOLID_LOCAL_MODE")
    assert api == "false"
    assert services["worker"]["environment"].get("OPENSOLID_LOCAL_MODE") == api


def _queued_revision(user_id: str) -> str:
    with db_sess.SessionLocal() as db:
        op, _ = enqueue_job(
            db,
            "org_alpha",
            kind="create_revision",
            payload={"artifactId": "part_plate_01", "snapshot": {"name": "x", "features": []}, "userId": user_id, "role": "admin"},
        )
        db.commit()
        return op.operation_id


def _outcome(operation_id: str) -> tuple[str, str | None, int]:
    with db_sess.SessionLocal() as db:
        assert process_one_job(db) is True
    with db_sess.SessionLocal() as db:
        op = db.get(Operation, operation_id)
        revisions = len(db.execute(select(Revision).where(Revision.artifact_id == "part_plate_01")).all())
        return op.status, (op.error or {}).get("code"), revisions


def _revisions() -> int:
    with db_sess.SessionLocal() as db:
        return len(db.execute(select(Revision).where(Revision.artifact_id == "part_plate_01")).all())


@pytest.mark.parametrize("mode", ["false", "true"])
def test_job_of_a_disabled_user_without_membership_is_refused(client_ctx, monkeypatch, mode: str) -> None:
    before = _revisions()
    op_id = _queued_revision("usr_admin")
    with db_sess.SessionLocal() as db:
        db.execute(delete(Membership).where(Membership.user_id == "usr_admin"))
        db.get(User, "usr_admin").is_active = False
        db.commit()
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", mode)
    assert _outcome(op_id) == ("failed", "FORBIDDEN", before)


def test_job_of_a_removed_member_is_refused_in_server_mode(client_ctx, monkeypatch) -> None:
    before = _revisions()
    op_id = _queued_revision("usr_admin")
    with db_sess.SessionLocal() as db:
        db.execute(delete(Membership).where(Membership.user_id == "usr_admin"))
        db.commit()
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    assert _outcome(op_id) == ("failed", "FORBIDDEN", before)
