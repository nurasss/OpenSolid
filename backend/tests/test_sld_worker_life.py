"""SLD-WORKER-LIFE: the worker outlives a database outage and keeps its lease on long work."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app import worker
from app.db import session as db_sess
from app.db.models import Operation, Revision

ROOT = Path(__file__).resolve().parents[2]


class _Stop(BaseException):
    pass


def _queued_part_revision() -> str:
    with db_sess.SessionLocal() as db:
        snapshot = db.execute(
            select(Revision.snapshot).where(Revision.artifact_id == "part_plate_01").order_by(Revision.rev.desc())
        ).scalars().first()
        op, _ = worker.enqueue_job(
            db, "org_alpha", kind="create_revision",
            payload={"artifactId": "part_plate_01", "snapshot": snapshot, "userId": "usr_admin", "role": "admin"},
        )
        db.commit()
        return op.operation_id


def _status(operation_id: str) -> str:
    with db_sess.SessionLocal() as db:
        return db.get(Operation, operation_id).status


def test_loop_survives_a_database_error(client_ctx, monkeypatch) -> None:
    calls = []

    def flaky(*_args, **_kwargs) -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("select", {}, Exception("server closed the connection"))
        raise _Stop

    monkeypatch.setattr(worker, "process_one_job", flaky)
    monkeypatch.setattr(worker.time, "sleep", lambda _s: None)
    with pytest.raises(_Stop):
        worker.run_worker_loop()
    assert len(calls) == 2


def test_database_error_during_a_job_leaves_it_to_be_retried(client_ctx, monkeypatch) -> None:
    monkeypatch.setattr(worker, "DEFAULT_LEASE_SECONDS", 0.5)
    op_id = _queued_part_revision()
    real = worker.rebuild_part

    def outage(_features):
        raise OperationalError("select", {}, Exception("server closed the connection"))

    monkeypatch.setattr(worker, "rebuild_part", outage)
    with db_sess.SessionLocal() as db, pytest.raises(OperationalError):
        worker.process_one_job(db)
    assert _status(op_id) == "running"
    monkeypatch.setattr(worker, "rebuild_part", real)
    time.sleep(0.7)
    with db_sess.SessionLocal() as db:
        assert worker.process_one_job(db) is True
    assert _status(op_id) == "completed"


def test_long_job_is_computed_once(client_ctx, monkeypatch) -> None:
    monkeypatch.setattr(worker, "DEFAULT_LEASE_SECONDS", 0.9)
    op_id = _queued_part_revision()
    real = worker.rebuild_part
    calls = []

    def slow(features):
        calls.append(1)
        time.sleep(2.5)
        return real(features)

    monkeypatch.setattr(worker, "rebuild_part", slow)

    def first() -> None:
        with db_sess.SessionLocal() as db:
            worker.process_one_job(db, worker_id="worker-a")

    thread = threading.Thread(target=first)
    thread.start()
    time.sleep(1.6)  # past the first lease
    with db_sess.SessionLocal() as db:
        worker.recover_expired_leases(db)
        taken = worker.process_one_job(db, worker_id="worker-b")
    thread.join(timeout=20)
    assert taken is False
    assert len(calls) == 1
    assert _status(op_id) == "completed"


def test_compose_restarts_stopped_services() -> None:
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    for name in ("postgres", "api", "worker", "web"):
        assert services[name].get("restart") == "unless-stopped", name
