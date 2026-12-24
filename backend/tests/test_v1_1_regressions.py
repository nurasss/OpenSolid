"""Check Tauri v2 crate availability and prepare backend v1.1 regression tests."""

from __future__ import annotations

import math
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.security import make_signed_session_token
from app.db import session as db_sess
from app.db.models import Membership
from app.main import app
from app.services.seed_service import make_s01_feature_dicts, seed_demo_project


def _hdr(role: str = "admin", org: str = "org_alpha", user: str = "usr_admin") -> dict[str, str]:
    return {"X-Org-Id": org, "X-User-Id": user, "X-User-Role": role}


def test_v1_1_server_mode_rejects_forged_headers_and_requires_membership(tmp_path: Path, monkeypatch) -> None:
    """Server mode (OPENSOLID_LOCAL_MODE=false) MUST reject forged role headers & non-members."""
    db_file = tmp_path / "server_mode.db"
    from app.db.session import Base, configure_database

    configure_database(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=db_sess.engine)
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", "prod-test-secret-xyz")
    monkeypatch.setenv("OPENSOLID_AUTO_SEED", "false")

    with db_sess.SessionLocal() as db:
        seed_demo_project(db, org_id="org_srv", user_id="usr_member")

    with TestClient(app) as client:
        # 1. Forged X-User-Role header without token -> 401 UNAUTHENTICATED
        r_no_tok = client.get(
            "/v1/projects",
            headers={"X-Org-Id": "org_srv", "X-User-Id": "usr_member", "X-User-Role": "admin"},
        )
        assert r_no_tok.status_code == 401
        assert r_no_tok.json()["code"] == "UNAUTHENTICATED"

        # 2. Signed token for user WITHOUT active membership -> 403 NO_MEMBERSHIP
        non_member_tok = make_signed_session_token("org_srv", "usr_outsider", "admin")
        r_non_mem = client.get("/v1/projects", headers={"X-Session-Token": non_member_tok})
        assert r_non_mem.status_code == 403
        assert r_non_mem.json()["code"] == "NO_MEMBERSHIP"

        # 3. Valid token for active member -> 200 OK using DB role (even if forged header says reader!)
        mem_tok = make_signed_session_token("org_srv", "usr_member", "reader")
        r_ok = client.get("/v1/projects", headers={"X-Session-Token": mem_tok})
        assert r_ok.status_code == 200
        assert len(r_ok.json()) == 1

        # 4. Tampered token -> 403 INVALID_SESSION
        r_bad = client.get("/v1/projects", headers={"X-Session-Token": mem_tok[:-2] + "ff"})
        assert r_bad.status_code == 403
        assert r_bad.json()["code"] == "INVALID_SESSION"

        # 5. v1.2.0 contract upgrade: bare orgId/userId session issuance MUST be rejected in server mode
        r_login = client.post("/v1/auth/session", json={"orgId": "org_srv", "userId": "usr_member"})
        assert r_login.status_code == 403
        assert r_login.json()["code"] == "OIDC_REQUIRED"
        r_login_bad = client.post("/v1/auth/session", json={"orgId": "org_srv", "userId": "usr_outsider"})
        assert r_login_bad.status_code == 403

        # 6. Check DB membership role takes precedence over token role
        with db_sess.SessionLocal() as db:
            m = db.query(Membership).filter_by(org_id="org_srv", user_id="usr_member").one()
            m.role = "reader"
            db.commit()
        r_edit = client.post(
            "/v1/projects",
            json={"name": "Blocked"},
            headers={"X-Session-Token": mem_tok},
        )
        assert r_edit.status_code == 403


def test_v1_1_arbitrary_project_part_and_assembly_crud(client_ctx) -> None:
    """Empty project -> arbitrary custom part (polygon/circle/box) -> save -> reopen -> assembly."""
    client, _ = client_ctx
    hdr = _hdr()

    p = client.post("/v1/projects", json={"name": "Custom Bracket Project", "defaultUnit": "mm"}, headers=hdr)
    assert p.status_code == 201
    pid = p.json()["projectId"]

    # Create arbitrary part from L-shaped polygon + circular hole
    features = [
        {
            "featureId": "f_poly",
            "kind": "extrude",
            "parentIds": [],
            "parameters": {
                "profile": {
                    "kind": "polygon",
                    "vertices": [[0, 0], [80, 0], [80, 20], [20, 20], [20, 60], [0, 60]],
                },
                "distance": 10.0,
            },
            "unit": "mm",
        },
        {
            "featureId": "f_hole",
            "kind": "cut",
            "parentIds": ["f_poly"],
            "parameters": {
                "profile": {"kind": "circle", "center": [10.0, 45.0], "radius": 4.0},
                "throughAll": True,
            },
            "unit": "mm",
        },
    ]
    part = client.post(
        f"/v1/projects/{pid}/artifacts",
        json={"kind": "part", "title": "L-Bracket", "article": "BRK-L01", "snapshot": {"features": features}},
        headers=hdr,
    )
    assert part.status_code == 201
    aid = part.json()["artifactId"]
    # Area of L = 80*20 + 20*40 = 2400 mm^2; minus pi*4^2 = 50.2655 -> 2349.7345; * 10 = 23497.35 mm^3
    expected_vol = (2400.0 - math.pi * 16.0) * 10.0
    assert math.isclose(part.json()["metrics"]["volumeMm3"], expected_vol, rel_tol=1e-3)

    # Confirm contour & fetch real face loops
    loops = client.get(f"/v1/parts/{aid}/face-loops", headers=hdr)
    assert loops.status_code == 200
    assert loops.json()["loopCount"] == 2
    assert math.isclose(loops.json()["thicknessMm"], 10.0, abs_tol=1e-2)

    # Create assembly & add occurrence referencing real (aid, rev=1)
    asm = client.post(
        f"/v1/projects/{pid}/artifacts",
        json={"kind": "assembly", "title": "Bracket Assembly", "article": "ASM-BRK"},
        headers=hdr,
    )
    assert asm.status_code == 201
    asm_id = asm.json()["artifactId"]
    occ = client.post(
        f"/v1/assemblies/{asm_id}/occurrences",
        json={"partId": aid, "partRev": 1},
        headers=hdr,
    )
    assert occ.status_code == 201
    bom = client.get(f"/v1/assemblies/{asm_id}/bom", headers=hdr)
    assert bom.status_code == 200
    assert bom.json()["volumesVerifiedFromBodies"] is True
    assert math.isclose(bom.json()["lines"][0]["unitVolumeMm3"], expected_vol, rel_tol=1e-3)


def test_v1_1_immutable_rev_blocks_rebuild_and_rebind(client_ctx) -> None:
    client, _ = client_ctx
    hdr = _hdr()
    for st in ("in_review", "approved", "published"):
        assert client.post("/v1/artifacts/part_plate_01/status", json={"targetStatus": st}, headers=hdr).status_code == 200

    # Direct rebuild mutation MUST be rejected (409 REVISION_IMMUTABLE)
    r_mut = client.post("/v1/parts/part_plate_01/rebuild", json={"features": make_s01_feature_dicts(12)}, headers=hdr)
    assert r_mut.status_code == 409 and r_mut.json()["code"] == "REVISION_IMMUTABLE"

    # Preview mode MUST still succeed without mutating rev 1
    r_prev = client.post("/v1/parts/part_plate_01/rebuild", json={"features": make_s01_feature_dicts(12), "preview": True}, headers=hdr)
    assert r_prev.status_code == 200 and r_prev.json()["preview"] is True
    assert math.isclose(r_prev.json()["metrics"]["volumeMm3"], 57600.0, rel_tol=1e-4)

    # Stored rev 1 remains 48 000 mm^3
    after = client.get("/v1/artifacts/part_plate_01?rev=1", headers=hdr).json()
    assert math.isclose(after["metrics"]["volumeMm3"], 48000.0, rel_tol=1e-4)
    assert after["status"] == "published"


def test_v1_1_missing_part_rev_in_section_returns_404(client_ctx) -> None:
    client, _ = client_ctx
    hdr = _hdr()
    r = client.post(
        "/v1/assemblies/asm_plates_01/section",
        json={
            "planeOrigin": [0, 0, 5],
            "occurrences": [{"occurrenceId": "bad", "partId": "part_plate_01", "partRev": 99}],
        },
        headers=hdr,
    )
    assert r.status_code == 404
    assert r.json()["code"] == "PART_REVISION_NOT_FOUND"
