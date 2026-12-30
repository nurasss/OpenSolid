"""v1.2.0 regression suite covering JOB-01..03, AUTH-01/03, and exact 50-feature geometry."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.cad.rebuild_engine import Feature, PartRebuildCache, rebuild_part
from app.core.security import make_signed_session_token, validate_server_config
from app.db import session as db_sess
from app.db.models import Artifact, Membership, Revision, User
from app.main import app
from app.services.seed_service import make_s01_feature_dicts, seed_demo_project
from app.worker import process_one_job


def _setup_demo() -> None:
    with db_sess.SessionLocal() as db:
        seed_demo_project(db)


def test_auth_server_mode_requires_secret_and_forbids_id_only_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.delenv("OPENSOLID_SESSION_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="OPENSOLID_SESSION_SECRET"):
        validate_server_config()

    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", "super-strong-prod-secret-v1-2")
    validate_server_config()

    with TestClient(app) as c:
        r = c.post("/v1/auth/session", json={"orgId": "org_local", "userId": "usr_local_admin"})
        assert r.status_code == 403
        assert r.json()["code"] == "OIDC_REQUIRED"


def test_auth_logout_revokes_token_and_disabled_user_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_demo()
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", "super-strong-prod-secret-v1-2")

    tok = make_signed_session_token("org_local", "usr_local_admin", "admin")
    with TestClient(app) as c:
        assert c.get("/v1/projects", headers={"X-Session-Token": tok}).status_code == 200
        assert c.post("/v1/auth/logout", headers={"X-Session-Token": tok}).status_code == 200
        revoked = c.get("/v1/projects", headers={"X-Session-Token": tok})
        assert revoked.status_code == 403
        assert revoked.json()["code"] == "SESSION_REVOKED"

        # New token for disabled user must be rejected (distinct TTL so token string differs from revoked tok)
        tok2 = make_signed_session_token("org_local", "usr_local_admin", "admin", ttl_seconds=3600)
        with db_sess.SessionLocal() as db:
            u = db.get(User, "usr_local_admin")
            assert u is not None
            u.is_active = False
            db.commit()
        try:
            dis = c.get("/v1/projects", headers={"X-Session-Token": tok2})
            assert dis.status_code == 403
            assert dis.json()["code"] == "USER_DISABLED"
        finally:
            with db_sess.SessionLocal() as db:
                u = db.get(User, "usr_local_admin")
                assert u is not None
                u.is_active = True
                db.commit()


def test_readyz_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    with TestClient(app) as c:
        r = c.get("/readyz")
        assert r.status_code == 200
        assert r.json()["status"] == "ready"
        assert r.json()["db"] == "ok"


def test_job03_async_revision_fails_safely_when_base_changed_or_revoked(client_ctx: tuple[TestClient, object]) -> None:
    client, _tmp = client_ctx
    hdr = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}
    # 1. Enqueue async save from rev 1
    r = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"features": make_s01_feature_dicts(12)}},
        headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "job03-base-change", "Prefer": "respond-async"},
    )
    assert r.status_code == 202
    op_id = r.json()["operationId"]

    # 2. Competing sync save advances rev 1 -> rev 2 before worker runs
    r_sync = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"features": make_s01_feature_dicts(11)}},
        headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "job03-competing-sync"},
    )
    assert r_sync.status_code == 201

    # 3. Worker runs stale async job -> MUST fail with PRECONDITION_FAILED, NOT false completed
    with db_sess.SessionLocal() as db:
        assert process_one_job(db)
    op = client.get(f"/v1/operations/{op_id}", headers=hdr).json()
    assert op["status"] == "failed"
    assert op["error"]["code"] == "PRECONDITION_FAILED"

    # 4. Rev 2 stays the competing 11 mm revision (52800 mm3)
    rev2 = client.get("/v1/artifacts/part_plate_01?rev=2", headers=hdr).json()
    assert rev2["metrics"]["volumeMm3"] == pytest.approx(52800.0, abs=0.5)

    # 5. Enqueue another async save from rev 2, then demote user to reader before worker commits
    r2 = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"features": make_s01_feature_dicts(13)}},
        headers={**hdr, "If-Match": '"2"', "Idempotency-Key": "job03-revoked-role", "Prefer": "respond-async"},
    )
    assert r2.status_code == 202
    op_id2 = r2.json()["operationId"]
    with db_sess.SessionLocal() as db:
        mem = db.query(Membership).filter_by(org_id="org_alpha", user_id="usr_admin").one()
        mem.role = "reader"
        db.commit()
    try:
        with db_sess.SessionLocal() as db:
            assert process_one_job(db)
        op2 = client.get(f"/v1/operations/{op_id2}", headers=hdr).json()
        assert op2["status"] == "failed"
        assert op2["error"]["code"] == "FORBIDDEN"
        with db_sess.SessionLocal() as db:
            art = db.get(Artifact, "part_plate_01")
            assert art is not None and art.current_rev == 2
            assert db.query(Revision).filter_by(artifact_id="part_plate_01", rev=3).first() is None
    finally:
        with db_sess.SessionLocal() as db:
            mem = db.query(Membership).filter_by(org_id="org_alpha", user_id="usr_admin").one()
            mem.role = "admin"
            db.commit()


def test_perf01_50_feature_batched_exact_geometry() -> None:
    feats = [
        Feature(
            "f_00",
            "extrude",
            parameters={"profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 500.0, "height": 100.0}, "distance": 10.0},
        )
    ]
    prev = "f_00"
    for i in range(1, 50):
        feats.append(
            Feature(
                f"f_{i:02d}",
                "cut",
                parent_ids=[prev],
                parameters={"profile": {"kind": "rect", "x": 5.0 + (i - 1) * 9.5, "y": 20.0, "width": 4.0, "height": 10.0}, "throughAll": True},
            )
        )
        prev = f"f_{i:02d}"
    rep = rebuild_part(feats, cache=PartRebuildCache())
    assert rep.ok and rep.body is not None
    assert rep.body.volume_mm3 == pytest.approx(480400.0, abs=0.5)
    top = next(fc for fc in rep.body.face_summaries if fc.is_planar and fc.normal[2] > 0.99)
    assert top.loop_count == 50
    assert len(rep.recomputed_feature_ids) == 50
