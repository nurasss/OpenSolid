"""Shared pytest fixtures spinning up an isolated SQLite DB & TestClient per test module."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.ratelimit import rate_limiter
from app.db.session import Base, SessionLocal, configure_database
from app.main import app
from app.services.seed_service import seed_demo_project


@pytest.fixture()
def client_ctx(tmp_path: Path, monkeypatch) -> Iterator[tuple[TestClient, Path]]:
    db_file = tmp_path / "test_opensolid.db"
    monkeypatch.setenv("OPENSOLID_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENSOLID_AUTO_SEED", "false")
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    configure_database(f"sqlite:///{db_file}")
    from app import main as app_main
    from app.db import session as db_sess

    app_main._PART_CACHES.clear()
    Base.metadata.create_all(bind=db_sess.engine)
    rate_limiter.reset()
    with db_sess.SessionLocal() as db:
        seed_demo_project(db, org_id="org_alpha", user_id="usr_admin")
    with TestClient(app) as client:
        yield client, tmp_path
    _ = SessionLocal
