"""SLD-REBIND: a rebind must not change a revision whose status became immutable while it was running.

Runs on SQLite; with OPENSOLID_TEST_PG_URL (an admin URL of a disposable server) also on PostgreSQL.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, text

from app import main as app_main
from app.core.ratelimit import rate_limiter
from app.db import session as db_sess
from app.services.seed_service import make_s01_feature_dicts, seed_demo_project

PART = "part_plate_01"
ART = f"/v1/artifacts/{PART}"
ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}
EDITOR = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_a", "X-User-Role": "editor"}
REVIEW = ["in_review"]
PATHS = [REVIEW, ["in_review", "approved"], ["in_review", "approved", "published"]]


@pytest.fixture(params=["sqlite", "postgresql"])
def client(request, tmp_path, monkeypatch) -> Iterator[TestClient]:
    monkeypatch.setenv("OPENSOLID_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENSOLID_AUTO_SEED", "false")
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    admin = None
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'rebind.db'}"
    else:
        if not (pg := os.environ.get("OPENSOLID_TEST_PG_URL")):
            pytest.skip("OPENSOLID_TEST_PG_URL is not set")
        name = f"rebind_{uuid.uuid4().hex[:12]}"
        admin = create_engine(pg, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(text(f"CREATE DATABASE {name}"))
        url = make_url(pg).set(database=name).render_as_string(hide_password=False)
    db_sess.configure_database(url)
    try:
        app_main._PART_CACHES.clear()
        rate_limiter.reset()
        db_sess.Base.metadata.create_all(bind=db_sess.engine)
        with db_sess.SessionLocal() as db:
            seed_demo_project(db, org_id="org_alpha", user_id="usr_admin")
        with TestClient(app_main.app) as c:
            yield c
    finally:
        db_sess.engine.dispose()
        if admin is not None:
            with admin.connect() as conn:
                conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
            admin.dispose()


@pytest.fixture()
def body(client: TestClient) -> dict[str, Any]:
    """Draft revision 2 with a chamfer on a split face, and the request that repairs it."""
    top = {"featureId": "f_base", "localKey": "top", "entityType": "face"}
    feats = make_s01_feature_dicts(height=10.0)
    feats[0]["parameters"]["profile"]["width"] = 120.0
    feats += [
        {"featureId": "f_split", "kind": "face_split", "parentIds": ["f_cut_2"], "unit": "mm",
         "parameters": {"targetFaceRef": top, "splitOrigin": [60.0, 25.0, 5.0], "splitNormal": [1.0, 0.0, 0.0]}},
        {"featureId": "f_chamfer", "kind": "chamfer", "parentIds": ["f_split"], "unit": "mm",
         "parameters": {"distance": 1.0, "targetFaceRef": top}},
    ]
    r = client.post(ART + "/revisions", json={"snapshot": {"features": feats}}, headers={**ADMIN, "If-Match": '"1"'})
    assert r.status_code == 201 and r.json()["releaseBlocked"] is True, r.text
    cands = _get(client)["rebuild"]["diagnostics"][0]["candidateRefs"]
    return {"featureId": "f_chamfer", "newFaceRef": cands[0]}


def _get(c: TestClient) -> dict[str, Any]:
    r = c.get(ART, headers=ADMIN)
    assert r.status_code == 200, r.text
    return r.json()


def _rebind(c: TestClient, body: dict[str, Any], headers: dict[str, str] = EDITOR):
    return c.post(f"/v1/parts/{PART}/rebind", json=body, headers=headers)


def _status(c: TestClient, *path: str) -> None:
    for target in path:
        r = c.post(ART + "/status", json={"targetStatus": target, "reason": "qa"}, headers=ADMIN)
        assert r.status_code == 200, r.text


def _db() -> dict[str, Any]:
    """Everything a rebind may touch, read past the application."""
    with db_sess.engine.connect() as conn:
        def q(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(text(sql)).mappings()]

        return {
            "artifact": q(f"SELECT * FROM artifacts WHERE artifact_id='{PART}'"),
            "revisions": q(f"SELECT * FROM revisions WHERE artifact_id='{PART}' ORDER BY rev"),
            "rebinds": q("SELECT id FROM audit_logs WHERE action='part.rebind'"),
        }


def _content(state: dict[str, Any]) -> list[Any]:
    keys = ("rev", "snapshot", "metrics", "geometry_hash", "release_blocked")
    return [[r[k] for k in keys] for r in state["revisions"]]


def _refused(r: Any) -> None:
    assert (r.status_code, r.json().get("code")) == (409, "REVISION_IMMUTABLE"), r.text[:300]


def _wait_until_blocked(fut: Future[Any]) -> None:
    """Let the other writer reach the lock. PostgreSQL reports the wait, SQLite only polls it."""
    if db_sess.engine.dialect.name == "sqlite":
        time.sleep(0.3)
    else:
        deadline = time.monotonic() + 10
        sql = text("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock'")
        while True:
            with db_sess.engine.connect() as conn:
                if conn.execute(sql).scalar_one():
                    break
            assert time.monotonic() < deadline, "the other writer never waited"
            time.sleep(0.02)
    assert not fut.done()


@pytest.mark.parametrize("path", PATHS, ids=lambda p: p[-1])
@pytest.mark.parametrize("step", ["rebind_feature_reference", "claim_snapshot_write"])
def test_status_committed_during_the_rebind_wins(client, body, monkeypatch, step: str, path: list[str]) -> None:
    """The status change commits after the geometry was computed, or right before the write is claimed."""
    if "published" in path:  # publishing needs an unblocked revision
        assert _rebind(client, body).status_code == 200
    real, seen = getattr(app_main, step), {}

    def interleaved(*args: Any, **kwargs: Any):
        monkeypatch.setattr(app_main, step, real)
        if step == "claim_snapshot_write":
            _status(client, *path)
            seen.update(_db())
            return real(*args, **kwargs)
        rep = real(*args, **kwargs)
        _status(client, *path)
        seen.update(_db())
        return rep

    shown = _get(client)
    monkeypatch.setattr(app_main, step, interleaved)
    r = _rebind(client, body)
    assert seen, "the interleaving did not happen"
    assert _db() == seen
    _refused(r)
    # The geometry cache is shared by requests: the refused one must not show through it either
    after = _get(client)
    assert {k: after[k] for k in ("snapshot", "geometryHash", "metrics", "mesh", "releaseBlocked", "snapshotVersion")} == {
        k: shown[k] for k in ("snapshot", "geometryHash", "metrics", "mesh", "releaseBlocked", "snapshotVersion")
    }
    _refused(_rebind(client, body))
    assert _db() == seen


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
def test_rebind_waits_for_a_status_change_in_flight(client, body, monkeypatch, outcome: str) -> None:
    before, claiming, real = _db(), Event(), app_main.claim_snapshot_write

    def claim(*args: Any, **kwargs: Any):
        claiming.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "claim_snapshot_write", claim)
    with ThreadPoolExecutor(1) as pool, db_sess.engine.connect() as conn:
        # Same statements and order as transition_revision_status
        conn.execute(text(f"UPDATE artifacts SET status='in_review' WHERE artifact_id='{PART}'"))
        conn.execute(text(f"UPDATE revisions SET status='in_review' WHERE artifact_id='{PART}' AND rev=2"))
        fut = pool.submit(_rebind, client, body)
        try:
            assert claiming.wait(30)
            _wait_until_blocked(fut)
        finally:
            getattr(conn, outcome)()
        r = fut.result(30)
    after = _db()
    if outcome == "commit":
        _refused(r)
        assert _content(after) == _content(before)
        assert after["artifact"][0]["snapshot_version"] == before["artifact"][0]["snapshot_version"]
        assert after["revisions"][1]["status"] == "in_review" and not after["rebinds"]
    else:
        assert r.status_code == 200, r.text[:300]
        assert after["revisions"][1]["status"] == "draft" and len(after["rebinds"]) == 1


def test_status_change_waits_for_a_claimed_rebind(client, body, monkeypatch) -> None:
    """Reverse order: the rebind owns the row first, so review starts with its complete result."""
    real, pool, futs = app_main.claim_snapshot_write, ThreadPoolExecutor(1), []

    def claim(*args: Any, **kwargs: Any):
        res = real(*args, **kwargs)
        futs.append(pool.submit(_status, client, "in_review"))
        _wait_until_blocked(futs[0])
        return res

    monkeypatch.setattr(app_main, "claim_snapshot_write", claim)
    with pool:
        r = _rebind(client, body)
        assert r.status_code == 200, r.text[:300]
        futs[0].result(30)
    state = _db()
    assert state["artifact"][0]["status"] == state["revisions"][1]["status"] == "in_review"
    assert state["revisions"][1]["geometry_hash"] == r.json()["geometryHash"]
    assert len(state["rebinds"]) == 1
    monkeypatch.setattr(app_main, "claim_snapshot_write", real)
    _refused(_rebind(client, body))
    assert _db() == state


def test_ordinary_rebind_and_access_rules(client, body) -> None:
    before = _db()
    for headers, code in (({**EDITOR, "X-User-Id": "usr_r", "X-User-Role": "reader"}, 403), ({**EDITOR, "X-Org-Id": "org_beta"}, 404)):
        assert _rebind(client, body, headers).status_code == code
    assert _db() == before

    ver = before["artifact"][0]["snapshot_version"]
    first = _rebind(client, body)
    assert first.status_code == 200, first.text[:300]
    assert first.json()["rebuild"]["ok"] is True and first.json()["snapshotVersion"] == ver + 1
    after, shown = _db(), _get(client)
    assert _content(after)[0] == _content(before)[0]  # revision 1 is not involved
    assert shown["geometryHash"] == first.json()["geometryHash"] and shown["releaseBlocked"] is False
    chamfer = next(f for f in shown["snapshot"]["features"] if f["featureId"] == "f_chamfer")
    assert chamfer["parameters"]["targetFaceRef"] == body["newFaceRef"]
    # Review and rejection leave the content alone, and the returned draft can be rebound again
    _status(client, "in_review")
    _refused(_rebind(client, body))
    _status(client, "draft")
    assert _content(_db()) == _content(after)
    again = _rebind(client, body)
    assert again.status_code == 200 and again.json()["geometryHash"] == first.json()["geometryHash"]
    assert len(_db()["rebinds"]) == 2
