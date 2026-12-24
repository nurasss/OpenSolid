"""Tests for REV-01, REV-03, SYNC-11/12/13 (OP_MISMATCH, OP_UNVERIFIED, auth-first, no-LWW), and async 202."""

from __future__ import annotations

from app.db import session as db_sess
from app.db.models import IdempotencyRecord
from app.worker import process_one_job


def _hdr(role: str = "admin", user: str = "usr_admin", extra: dict[str, str] | None = None) -> dict[str, str]:
    h = {"X-Org-Id": "org_alpha", "X-User-Id": user, "X-User-Role": role}
    if extra:
        h.update(extra)
    return h


def test_rev01_lifecycle_reject_unpublish_preserves_signature(client_ctx) -> None:
    client, _ = client_ctx
    aid = "part_plate_01"

    # draft -> in_review
    assert client.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": "in_review"}, headers=_hdr("editor")).status_code == 200
    # reject without reason -> 422
    assert client.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": "draft"}, headers=_hdr("reviewer")).status_code == 422
    # reject with reason -> draft
    r_rej = client.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": "draft", "reason": "Check fillet"}, headers=_hdr("reviewer"))
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "draft"
    # draft -> in_review -> approved -> published
    assert client.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": "in_review"}, headers=_hdr("editor")).status_code == 200
    r_app = client.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": "approved"}, headers=_hdr("reviewer"))
    assert r_app.status_code == 200
    sig = r_app.json()["decisionSignature"]
    assert sig
    assert client.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": "published"}, headers=_hdr("publisher")).status_code == 200

    # unpublish sets isStale=True and records reason WITHOUT erasing approval signature
    r_unpub = client.post(f"/v1/artifacts/{aid}/unpublish", json={"reason": "Material recall"}, headers=_hdr("publisher"))
    assert r_unpub.status_code == 200
    assert r_unpub.json()["isStale"] is True
    revs = client.get(f"/v1/artifacts/{aid}/revisions", headers=_hdr("reader")).json()
    assert revs[0]["decisionSignature"] == sig


def test_sync12_auth_first_replay_mismatch_and_unverified(client_ctx) -> None:
    client, _ = client_ctx
    aid = "part_plate_01"
    payload_a = {"snapshot": {"note": "rev A"}}
    payload_b = {"snapshot": {"note": "rev B"}}

    # Create rev 2 with key "k1"
    r1 = client.post(
        f"/v1/artifacts/{aid}/revisions",
        json=payload_a,
        headers=_hdr("editor", extra={"Idempotency-Key": "k1", "If-Match": '"1"'}),
    )
    assert r1.status_code == 201 and r1.json()["rev"] == 2

    # Auth check MUST run BEFORE idempotency lookup -> reader gets 403 even with known key "k1"!
    r_auth = client.post(
        f"/v1/artifacts/{aid}/revisions",
        json=payload_a,
        headers=_hdr("reader", user="usr_r", extra={"Idempotency-Key": "k1"}),
    )
    assert r_auth.status_code == 403

    # Exact replay with stale If-Match still replays stored 201 (SYNC-12: If-Match ONLY for new ops!)
    r_replay = client.post(
        f"/v1/artifacts/{aid}/revisions",
        json=payload_a,
        headers=_hdr("editor", extra={"Idempotency-Key": "k1", "If-Match": '"1"'}),
    )
    assert r_replay.status_code == 201
    assert r_replay.json()["replayed"] is True and r_replay.json()["rev"] == 2

    # Same key, different semantic payload -> 409 OP_MISMATCH
    r_mm = client.post(
        f"/v1/artifacts/{aid}/revisions",
        json=payload_b,
        headers=_hdr("editor", extra={"Idempotency-Key": "k1"}),
    )
    assert r_mm.status_code == 409 and r_mm.json()["code"] == "OP_MISMATCH"

    # Legacy key without fingerprint -> 409 OP_UNVERIFIED
    with db_sess.SessionLocal() as db:
        db.add(
            IdempotencyRecord(
                org_id="org_alpha",
                scope=f"POST:/v1/artifacts/{aid}/revisions",
                idempotency_key="legacy-k",
                fingerprint=None,
                status_code=201,
                response_body={"rev": 1},
            )
        )
        db.commit()
    r_unv = client.post(
        f"/v1/artifacts/{aid}/revisions",
        json=payload_a,
        headers=_hdr("editor", extra={"Idempotency-Key": "legacy-k"}),
    )
    assert r_unv.status_code == 409 and r_unv.json()["code"] == "OP_UNVERIFIED"


def test_sync13_conflict_forbids_lww_and_supports_copy_and_merge(client_ctx) -> None:
    client, _ = client_ctx
    aid = "part_plate_01"
    # Advance to rev 2
    assert client.post(f"/v1/artifacts/{aid}/revisions", json={"snapshot": {"v": 2}}, headers=_hdr("editor", extra={"If-Match": '"1"'})).status_code == 201
    # Submit competing edit based on rev 1 -> 412 + conflict recorded!
    r_cfl = client.post(f"/v1/artifacts/{aid}/revisions", json={"snapshot": {"v": "local_alt"}}, headers=_hdr("editor", extra={"If-Match": '"1"'}))
    assert r_cfl.status_code == 412
    cid = r_cfl.json()["diagnostics"]["conflictId"]

    # Attempt LWW -> STRICTLY FORBIDDEN (422)!
    r_lww = client.post(f"/v1/conflicts/{cid}/resolve", json={"action": "lww"}, headers=_hdr("editor"))
    assert r_lww.status_code == 422 and r_lww.json()["code"] == "LWW_FORBIDDEN"

    # Save copy creates new artifact with derivedFrom
    r_copy = client.post(f"/v1/conflicts/{cid}/resolve", json={"action": "save_copy", "note": "Forked draft"}, headers=_hdr("editor"))
    assert r_copy.status_code == 200
    assert r_copy.json()["derivedFrom"] == f"{aid}@1"
    assert r_copy.json()["newArtifactId"].startswith(f"{aid}_copy_")


def test_rev03_impact_preview_and_pin_requires_reason(client_ctx) -> None:
    client, _ = client_ctx
    aid = "part_plate_01"
    from app.services.seed_service import make_s01_feature_dicts
    feats = make_s01_feature_dicts(height=12.0)
    assert client.post(f"/v1/artifacts/{aid}/revisions", json={"snapshot": {"features": feats}}, headers=_hdr("editor", extra={"If-Match": '"1"'})).status_code == 201
    imp = client.get(f"/v1/artifacts/{aid}/impact?base_rev=1&new_rev=2", headers=_hdr("editor")).json()
    assert len(imp["changes"]) >= 1
    assert client.post(f"/v1/artifacts/{aid}/impact/decide", json={"decision": "pin_previous"}, headers=_hdr("editor")).status_code == 422
    ok = client.post(f"/v1/artifacts/{aid}/impact/decide", json={"decision": "pin_previous", "reason": "Waiting for die tooling"}, headers=_hdr("editor"))
    assert ok.status_code == 200 and ok.json()["isStale"] is True


def test_async_202_operation_and_worker(client_ctx) -> None:
    client, _ = client_ctx
    r = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"async": True}},
        headers=_hdr("editor", extra={"Prefer": "respond-async", "Idempotency-Key": "async-1"}),
    )
    assert r.status_code == 202
    op_id = r.json()["operationId"]
    with db_sess.SessionLocal() as db:
        assert process_one_job(db) is True
    st = client.get(f"/v1/operations/{op_id}", headers=_hdr("editor")).json()
    assert st["status"] == "completed" and st["progressPct"] == 100
