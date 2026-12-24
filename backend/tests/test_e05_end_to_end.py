"""End-to-end E05 test: 12 cm -> 120 mm, rebuild, split/delete face blocks laser release, rebind unblocks."""

from __future__ import annotations

import math

from app.services.seed_service import make_s01_feature_dicts


def test_e05_full_change_and_recovery_lifecycle(client_ctx) -> None:
    client, _ = client_ctx
    hdr = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}

    # 1. X26 proposes 12 cm -> 120 mm
    r_x26 = client.post(
        "/v1/transfers",
        json={
            "schemaVersion": "1.0",
            "eventId": "evt-e05-x26",
            "operationId": "op-e05-x26",
            "projectId": "proj_opensolid_demo",
            "source": {"app": "OpenMath", "artifactId": "math_calc_01", "rev": 1},
            "target": "OpenSolid",
            "kind": "ParameterSet",
            "occurredAt": "2026-12-24T10:00:00Z",
            "payload": {"parameter": "length", "value": 12.0, "unit": "cm", "targetArtifactId": "part_plate_01"},
            "testStub": True,
        },
        headers=hdr,
    )
    assert r_x26.status_code == 201
    assert math.isclose(r_x26.json()["payload"]["proposedValueMm"], 120.0, abs_tol=1e-4)

    # 2. Update part length to 120 mm (and confirm contour)
    feats = make_s01_feature_dicts(height=10.0)
    feats[0]["parameters"]["profile"]["width"] = 120.0
    r_rev2 = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"features": feats}},
        headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "e05-rev2"},
    )
    assert r_rev2.status_code == 201
    # (120 * 50 - 2 * 10 * 10) * 10 = 58,000 mm^3
    assert math.isclose(r_rev2.json()["metrics"]["volumeMm3"], 58000.0, rel_tol=1e-4)

    # 3. Attempt X32 OpenLaser release BEFORE confirming contour -> BLOCKED (409)!
    r_block_unconf = client.post(
        "/v1/transfers",
        json={
            "schemaVersion": "1.0",
            "eventId": "evt-e05-x32-blocked-1",
            "operationId": "op-e05-x32-b1",
            "projectId": "proj_opensolid_demo",
            "source": {"app": "OpenSolid", "artifactId": "part_plate_01", "rev": 2},
            "target": "OpenLaser",
            "kind": "FaceLoops",
            "occurredAt": "2026-12-24T10:05:00Z",
            "payload": {"outerLoop": [], "innerLoops": [], "thicknessMm": 10.0, "isPlanar": True},
        },
        headers=hdr,
    )
    assert r_block_unconf.status_code == 409
    assert r_block_unconf.json()["code"] == "CONTOUR_UNCONFIRMED"

    # 4. Split top face + dependent chamfer -> AMBIGUOUS_REF & releaseBlocked = True!
    feats_split = make_s01_feature_dicts(height=10.0)
    feats_split[0]["parameters"]["profile"]["width"] = 120.0
    top_ref = {"featureId": "f_base", "localKey": "top", "entityType": "face"}
    feats_split.append({
        "featureId": "f_split",
        "kind": "face_split",
        "parentIds": ["f_cut_2"],
        "parameters": {"targetFaceRef": top_ref, "splitOrigin": [60.0, 25.0, 5.0], "splitNormal": [1.0, 0.0, 0.0]},
        "unit": "mm",
    })
    feats_split.append({
        "featureId": "f_chamfer",
        "kind": "chamfer",
        "parentIds": ["f_split"],
        "parameters": {"distance": 1.0, "targetFaceRef": top_ref},
        "unit": "mm",
    })
    r_rev3 = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"features": feats_split}},
        headers={**hdr, "If-Match": '"2"', "Idempotency-Key": "e05-rev3"},
    )
    assert r_rev3.status_code == 201
    assert r_rev3.json()["releaseBlocked"] is True

    # Confirming contour while blocked MUST fail (409)
    r_cf_fail = client.post("/v1/parts/part_plate_01/confirm-contour", json={}, headers=hdr)
    assert r_cf_fail.status_code == 409
    assert r_cf_fail.json()["code"] == "RELEASE_BLOCKED"

    # 5. Rebind chamfer to explicit candidate split face -> unblocked!
    part_state = client.get("/v1/artifacts/part_plate_01", headers=hdr).json()
    cands = part_state["rebuild"]["diagnostics"][0]["candidateRefs"]
    assert len(cands) == 2

    r_rebind = client.post(
        "/v1/parts/part_plate_01/rebind",
        json={"featureId": "f_chamfer", "newFaceRef": cands[0]},
        headers=hdr,
    )
    assert r_rebind.status_code == 200
    assert r_rebind.json()["rebuild"]["ok"] is True
    assert r_rebind.json()["rebuild"]["releaseBlocked"] is False

    # 6. Confirm planar contour & export X32 FaceLoops -> SUCCESS!
    r_cf_ok = client.post("/v1/parts/part_plate_01/confirm-contour", json={"faceRef": cands[0]}, headers=hdr)
    assert r_cf_ok.status_code == 200
    ghash = r_cf_ok.json()["geometryHash"]
    r_x32_ok = client.post(
        "/v1/transfers",
        json={
            "schemaVersion": "1.0",
            "eventId": "evt-e05-x32-ok",
            "operationId": "op-e05-x32-ok",
            "projectId": "proj_opensolid_demo",
            "source": {"app": "OpenSolid", "artifactId": "part_plate_01", "rev": 3},
            "target": "OpenLaser",
            "kind": "FaceLoops",
            "occurredAt": "2026-12-24T10:15:00Z",
            "payload": {
                "outerLoop": r_cf_ok.json()["loops"]["outerLoop"],
                "innerLoops": r_cf_ok.json()["loops"]["innerLoops"],
                "thicknessMm": 10.0,
                "isPlanar": True,
                "contourHash": ghash,
            },
        },
        headers=hdr,
    )
    assert r_x32_ok.status_code == 201
