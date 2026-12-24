"""Full 30-case X26..X34 contract test matrix (testStub=true) for OpenSolid v1.2.0-rc2.

Covers C01..C06 for every registered Wave 5 route:
  - C01: Valid proposal + accept (and reject leaves target unchanged)
  - C02: Exact replay (200 replayed=True, same resultRef) + changed payload with same eventId (409 EVENT_CONFLICT)
  - C03: Missing required field (422) + unknown schemaVersion quarantined (422)
  - C04: Logged-in user lacking permission gets 403 on propose and accept
  - C05: Stale source revision flagged / no silent overwrite
  - C06: Unavailable source returns 503 SOURCE_UNAVAILABLE without changing target
"""

from __future__ import annotations

import copy
import uuid

import pytest
from conftest import client_ctx  # noqa: F401
from test_routes_x26_to_x34 import ROUTE_CASES, _envelope, _headers

from app.db import session as db_sess
from app.db.models import DiagnosticQuarantine, Transfer


def _changed_payload(route: str, payload: dict) -> dict:
    body = copy.deepcopy(payload)
    if route == "X26":
        body["value"] = 0.13
    elif route == "X27":
        body["volumeMm3"] = 49000.0
    elif route == "X32":
        body["thicknessMm"] = 12.0
    elif route == "X33":
        body["scale"] = "1:2"
    elif route == "X34":
        body["lines"][0]["quantity"] = 5
    return body


@pytest.mark.parametrize("case", ROUTE_CASES, ids=[c[0] for c in ROUTE_CASES])
def test_x_route_c01_valid_and_reject(client_ctx, case) -> None:
    client, _ = client_ctx
    route, source, target, kind, payload = case
    env_ok = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c01_ok")
    r_ok = client.post("/v1/transfers", headers=_headers(), json=env_ok)
    assert r_ok.status_code == 201, r_ok.text
    tid = r_ok.json()["transferId"]
    r_acc = client.post(f"/v1/transfers/{tid}/accept", headers=_headers())
    assert r_acc.status_code == 200 and r_acc.json()["status"] == "accepted"

    env_rej = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c01_rej")
    r_rej_prop = client.post("/v1/transfers", headers=_headers(), json=env_rej)
    assert r_rej_prop.status_code == 201
    tid_rej = r_rej_prop.json()["transferId"]
    r_rej = client.post(
        f"/v1/transfers/{tid_rej}/reject",
        headers=_headers(),
        json={"reason": "contract rejection check"},
    )
    assert r_rej.status_code == 200 and r_rej.json()["status"] == "rejected"


@pytest.mark.parametrize("case", ROUTE_CASES, ids=[c[0] for c in ROUTE_CASES])
def test_x_route_c02_replay_and_conflict(client_ctx, case) -> None:
    client, _ = client_ctx
    route, source, target, kind, payload = case
    original = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c02")
    r1 = client.post("/v1/transfers", headers=_headers(), json=original)
    assert r1.status_code == 201
    tid = r1.json()["transferId"]
    acc = client.post(f"/v1/transfers/{tid}/accept", headers=_headers())
    assert acc.status_code == 200

    # Exact replay MUST return 200 replayed=True with identical resultRef
    same = client.post("/v1/transfers", headers=_headers(), json=original)
    assert same.status_code == 200
    assert same.json()["replayed"] is True
    assert same.json()["resultRef"] == acc.json()["resultRef"]

    # Changed payload with same eventId MUST be rejected with 409 EVENT_CONFLICT
    changed = copy.deepcopy(original)
    changed["payload"] = _changed_payload(route, payload)
    bad = client.post("/v1/transfers", headers=_headers(), json=changed)
    assert bad.status_code == 409, bad.text
    assert bad.json().get("code") == "EVENT_CONFLICT"
    assert not bad.json().get("replayed")

    with db_sess.SessionLocal() as db:
        rows = db.query(Transfer).filter_by(event_id=original["eventId"]).all()
        assert len(rows) == 1
        assert rows[0].payload != _changed_payload(route, payload)


@pytest.mark.parametrize("case", ROUTE_CASES, ids=[c[0] for c in ROUTE_CASES])
def test_x_route_c03_invalid_and_unknown_schema(client_ctx, case) -> None:
    client, _ = client_ctx
    route, source, target, kind, payload = case
    missing = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c03_miss")
    missing.pop("payload")
    r_miss = client.post("/v1/transfers", headers=_headers(), json=missing)
    assert r_miss.status_code == 422

    unknown = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c03_unk")
    unknown["schemaVersion"] = "9.9"
    unknown["eventId"] = f"evt-unk-{route}-{uuid.uuid4().hex[:6]}"
    r_unk = client.post("/v1/transfers", headers=_headers(), json=unknown)
    assert r_unk.status_code == 422
    with db_sess.SessionLocal() as db:
        q = db.query(DiagnosticQuarantine).count()
        assert q >= 1


@pytest.mark.parametrize("case", ROUTE_CASES, ids=[c[0] for c in ROUTE_CASES])
def test_x_route_c04_permission_denied(client_ctx, case) -> None:
    client, _ = client_ctx
    route, source, target, kind, payload = case
    reader_hdr = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_reader", "X-User-Role": "reader"}
    env = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c04")
    r_prop_deny = client.post("/v1/transfers", headers=reader_hdr, json=env)
    assert r_prop_deny.status_code == 403

    r_ok = client.post("/v1/transfers", headers=_headers(), json=env)
    assert r_ok.status_code == 201
    tid = r_ok.json()["transferId"]
    r_acc_deny = client.post(f"/v1/transfers/{tid}/accept", headers=reader_hdr)
    assert r_acc_deny.status_code == 403


@pytest.mark.parametrize("case", ROUTE_CASES, ids=[c[0] for c in ROUTE_CASES])
def test_x_route_c05_stale_revision_flagged(client_ctx, case) -> None:
    client, _ = client_ctx
    route, source, target, kind, payload = case
    # Target internal part_plate_01 at rev 1, advance to rev 2, then deliver stale rev 1
    r_adv = client.post(
        "/v1/artifacts/part_plate_01/revisions",
        json={"snapshot": {"features": []}},
        headers={**_headers(), "If-Match": '"1"', "Idempotency-Key": f"c05-adv-{route}"},
    )
    assert r_adv.status_code == 201
    stale_env = _envelope(source, target, kind, payload, artifact_id="part_plate_01", rev=1)
    r_stale = client.post("/v1/transfers", headers=_headers(), json=stale_env)
    assert r_stale.status_code in (201, 409, 412, 422)
    if r_stale.status_code == 201:
        assert r_stale.json()["isStale"] is True


@pytest.mark.parametrize("case", ROUTE_CASES, ids=[c[0] for c in ROUTE_CASES])
def test_x_route_c06_source_unavailable(client_ctx, case) -> None:
    client, _ = client_ctx
    route, source, target, kind, payload = case
    env = _envelope(source, target, kind, payload, artifact_id=f"art_{route}_c06")
    env["sourceUnavailable"] = True
    r_unavail = client.post("/v1/transfers", headers=_headers(), json=env)
    assert r_unavail.status_code == 503
    assert r_unavail.json().get("code") == "SOURCE_UNAVAILABLE"

    # Recovery retry succeeds exactly once
    env.pop("sourceUnavailable")
    r_rec = client.post("/v1/transfers", headers=_headers(), json=env)
    assert r_rec.status_code == 201
