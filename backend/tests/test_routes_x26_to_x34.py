"""Contract & negative-matrix tests for ALL 5 routes X26, X27, X32, X33, X34 (PKG-02, API-02/03)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest


def _headers(role: str = "admin", org: str = "org_alpha", user: str = "usr_admin") -> dict[str, str]:
    return {"X-Org-Id": org, "X-User-Id": user, "X-User-Role": role}


def _envelope(
    src_app: str,
    target: str,
    kind: str,
    payload: dict[str, Any],
    artifact_id: str = "ext_01",
    rev: int = 1,
    schema_version: str = "1.0",
    event_id: str | None = None,
    source_unavailable: bool = False,
) -> dict[str, Any]:
    return {
        "schemaVersion": schema_version,
        "eventId": event_id or f"evt-{uuid.uuid4().hex[:10]}",
        "operationId": f"op-{uuid.uuid4().hex[:10]}",
        "projectId": "proj_opensolid_demo",
        "source": {"app": src_app, "artifactId": artifact_id, "rev": rev},
        "target": target,
        "kind": kind,
        "occurredAt": "2026-12-24T10:00:00Z",
        "payload": payload,
        "sourceUnavailable": source_unavailable,
        "testStub": True,
    }


ROUTE_CASES = [
    (
        "X26",
        "OpenMath",
        "OpenSolid",
        "ParameterSet",
        {"parameter": "length", "value": 0.12, "unit": "m", "toleranceMm": 0.05, "runId": "run-1"},
    ),
    (
        "X27",
        "OpenSolid",
        "OpenMath",
        "BodyMetrics",
        {"surfaceAreaMm2": 13400.0, "volumeMm3": 48000.0, "materialCode": "STEEL_S235", "bodyVersion": 1},
    ),
    (
        "X32",
        "OpenSolid",
        "OpenLaser",
        "FaceLoops",
        {"outerLoop": [[0, 0], [100, 0], [100, 50], [0, 50]], "innerLoops": [[[20, 20], [30, 20], [30, 30], [20, 30]], [[70, 20], [80, 20], [80, 30], [70, 30]]], "thicknessMm": 10.0, "isPlanar": True},
    ),
    (
        "X33",
        "OpenSolid",
        "OpenCad",
        "PartViews",
        {"views": ["front", "top", "right"], "scale": "1:1", "edgeRefs": [{"ref": "f_base:edge:e_0", "status": "ACTIVE"}]},
    ),
    (
        "X34",
        "OpenSolid",
        "OpenERP",
        "AssemblyBOM",
        {"lines": [{"article": "PLT-100x50", "materialCode": "STEEL_S235", "partRev": 1, "quantity": 4}]},
    ),
]


@pytest.mark.parametrize("route_id,src_app,target,kind,payload", ROUTE_CASES)
def test_route_six_mandatory_scenarios(
    client_ctx, route_id: str, src_app: str, target: str, kind: str, payload: dict[str, Any]
) -> None:
    client, _ = client_ctx
    hdr = _headers("admin")

    # 1. Success (propose -> accept)
    env_ok = _envelope(src_app, target, kind, payload, artifact_id=f"art_{route_id}")
    r_prop = client.post("/v1/transfers", json=env_ok, headers=hdr)
    assert r_prop.status_code == 201, r_prop.text
    body = r_prop.json()
    assert body["routeId"] == route_id
    assert body["status"] == "proposed"
    assert body["testStub"] is True

    if route_id == "X26":
        # 0.12 m -> 120 mm!
        assert body["payload"]["proposedValueMm"] == 120.0
    if route_id == "X32":
        assert body["payload"]["innerLoopCount"] == 2
        assert body["payload"]["totalLoopCount"] == 3
    if route_id == "X34":
        assert body["payload"]["totalQuantity"] == 4

    r_acc = client.post(f"/v1/transfers/{body['transferId']}/accept", headers=hdr)
    assert r_acc.status_code == 200
    assert r_acc.json()["status"] == "accepted"

    # 2. Duplicate retry returns 200 replayed with exact same transferId
    r_dup = client.post("/v1/transfers", json=env_ok, headers=hdr)
    assert r_dup.status_code == 200
    assert r_dup.json()["replayed"] is True
    assert r_dup.json()["transferId"] == body["transferId"]

    # 3. Bad schema / unknown profile quarantined without applying (422 Problem JSON)
    env_bad = _envelope(src_app, target, kind, payload, schema_version="99.9")
    r_bad = client.post("/v1/transfers", json=env_bad, headers=hdr)
    assert r_bad.status_code == 422
    assert "application/problem+json" in r_bad.headers["content-type"]
    assert r_bad.json()["code"] == "UNKNOWN_PROFILE"
    q_rows = client.get("/v1/diagnostics/quarantine", headers=hdr).json()
    assert any("99.9" in q["reason"] for q in q_rows)

    # 4. Access denied (403 Problem JSON) for reader role
    r_den = client.post("/v1/transfers", json=_envelope(src_app, target, kind, payload), headers=_headers("reader", user="usr_reader"))
    assert r_den.status_code == 403
    assert "application/problem+json" in r_den.headers["content-type"]
    assert r_den.json()["code"] == "FORBIDDEN"

    # 5. Late / stale revision check (412)
    r_stale = client.post(
        "/v1/transfers",
        json=_envelope(src_app, target, kind, payload, artifact_id="part_plate_01", rev=1),
        headers={**hdr, "If-Match": '"99"'},
    )
    assert r_stale.status_code == 412
    assert r_stale.json()["code"] == "PRECONDITION_FAILED"

    # 6. Unavailable source (503)
    r_unavail = client.post(
        "/v1/transfers",
        json=_envelope(src_app, target, kind, payload, source_unavailable=True),
        headers=hdr,
    )
    assert r_unavail.status_code == 503
    assert r_unavail.json()["code"] == "SOURCE_UNAVAILABLE"


def test_x26_reject_does_not_mutate_part(client_ctx) -> None:
    client, _ = client_ctx
    hdr = _headers("admin")
    before = client.get("/v1/artifacts/part_plate_01", headers=hdr).json()
    env = _envelope(
        "OpenMath", "OpenSolid", "ParameterSet",
        {"parameter": "width", "value": 0.12, "unit": "m"},
        artifact_id="math_01",
    )
    tr = client.post("/v1/transfers", json=env, headers=hdr).json()
    rej = client.post(f"/v1/transfers/{tr['transferId']}/reject", json={"reason": "Out of spec"}, headers=hdr)
    assert rej.status_code == 200 and rej.json()["status"] == "rejected"
    after = client.get("/v1/artifacts/part_plate_01", headers=hdr).json()
    assert after["currentRev"] == before["currentRev"]
    assert after["metrics"]["volumeMm3"] == before["metrics"]["volumeMm3"]


def test_x27_auto_feedback_loop_forbidden(client_ctx) -> None:
    client, _ = client_ctx
    env = _envelope(
        "OpenSolid", "OpenMath", "BodyMetrics",
        {"surfaceAreaMm2": 100.0, "volumeMm3": 48000.0, "materialCode": "STEEL_S235", "bodyVersion": 1, "autoFeedbackLoop": True},
    )
    r = client.post("/v1/transfers", json=env, headers=_headers("admin"))
    assert r.status_code == 409
    assert r.json()["code"] == "AUTO_LOOP_FORBIDDEN"


def test_x33_lost_face_marks_stale_dimension(client_ctx) -> None:
    client, _ = client_ctx
    env = _envelope(
        "OpenSolid", "OpenCad", "PartViews",
        {"views": ["top"], "scale": "1:1", "edgeRefs": [{"ref": "f_base:face:top", "status": "SPLIT"}]},
    )
    r = client.post("/v1/transfers", json=env, headers=_headers("admin"))
    assert r.status_code == 201
    assert r.json()["payload"]["hasStaleRefs"] is True
    assert r.json()["payload"]["staleDimensionsCount"] == 1


def test_x26_external_revision_history(client_ctx) -> None:
    client, _ = client_ctx
    headers = _headers()

    def proposal(rev, **extra):
        packet = _envelope("OpenMath", "OpenSolid", "ParameterSet", ROUTE_CASES[0][4], "sheet", rev)
        packet.update(extra)
        response = client.post("/v1/transfers", headers=headers, json=packet)
        assert response.status_code == 201, response.text
        return packet, response.json()

    def decide(record, action="accept"):
        return client.post(
            f"/v1/transfers/{record['transferId']}/{action}", headers=headers, json={"reason": "review"}
        )

    _, accepted = proposal(1)
    assert decide(accepted).status_code == 200
    pending_packet, pending = proposal(1)
    assert not pending["isStale"]
    _, newer = proposal(2)
    assert decide(newer, "reject").status_code == 200
    late_packet, late = proposal(1)
    assert late["isStale"]
    for packet, record in [(pending_packet, pending), (late_packet, late)]:
        retry = client.post("/v1/transfers", headers=headers, json=packet).json()
        assert retry["transferId"] == record["transferId"] and retry["isStale"]
        response = decide(record)
        assert response.status_code == 412
        assert response.json()["code"] == "STALE_TRANSFER_REVISION"
    assert decide(accepted).json()["replayed"]
    for rev, options in [(1, {"projectId": "other"}), (2, {}), (3, {})]:
        _, current = proposal(rev, **options)
        assert not current["isStale"]
        assert decide(current).status_code == 200


@pytest.mark.parametrize("rev", [False, True, 1.5, "2", None, 2**63])
def test_invalid_revision_cannot_advance_history(client_ctx, rev) -> None:
    client, _ = client_ctx
    packet = _envelope("OpenMath", "OpenSolid", "ParameterSet", ROUTE_CASES[0][4], rev=rev)
    response = client.post("/v1/transfers", headers=_headers(), json=packet)
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REVISION"
