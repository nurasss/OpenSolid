"""SLD-REJECT-ACCEPTED (D4): a decided transfer keeps its decision, also when two decisions arrive at once."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select

from app.db import session as db_sess
from app.db.models import OutboxEvent, Transfer
from app.services import transfer_service

ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}


def _propose(client, event: str) -> str:
    res = client.post(
        "/v1/transfers",
        headers=ADMIN,
        json={
            "schemaVersion": "1.0", "eventId": event, "operationId": f"op-{event}", "projectId": "proj_opensolid_demo",
            "source": {"app": "OpenSolid", "artifactId": "part_plate_01", "rev": 1}, "target": "OpenERP",
            "kind": "AssemblyBOM", "occurredAt": "2026-12-29T10:00:00Z",
            "payload": {"lines": [{"article": "PLT", "quantity": 2}]},
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["transferId"]


def _outbox(transfer: str) -> int:
    with db_sess.SessionLocal() as db:
        return sum(e.payload["transferId"] == transfer for e in db.execute(select(OutboxEvent)).scalars())


def test_the_opposite_decision_is_refused_and_the_same_one_replayed(client_ctx) -> None:
    client, _ = client_ctx
    accepted, rejected = _propose(client, "a"), _propose(client, "r")
    assert client.post(f"/v1/transfers/{accepted}/accept", headers=ADMIN).status_code == 200
    assert client.post(f"/v1/transfers/{rejected}/reject", headers=ADMIN, json={"reason": "no"}).status_code == 200
    assert client.post(f"/v1/transfers/{accepted}/reject", headers=ADMIN, json={"reason": "late"}).status_code == 409
    assert client.post(f"/v1/transfers/{rejected}/accept", headers=ADMIN).status_code == 409
    again = client.post(f"/v1/transfers/{rejected}/reject", headers=ADMIN, json={"reason": "other"}).json()
    assert again["replayed"] and again["decisionReason"] == "no"
    listed = {t["transferId"]: t["status"] for t in client.get("/v1/transfers", headers=ADMIN).json()}
    assert (listed[accepted], listed[rejected]) == ("accepted", "rejected")
    assert (_outbox(accepted), _outbox(rejected)) == (1, 0)


def test_accept_and_reject_at_once_leave_one_decision(client_ctx, monkeypatch) -> None:
    client, _ = client_ctx
    real = transfer_service._decide
    for i in range(5):
        transfer = _propose(client, f"race{i}")
        both_read = Barrier(2, timeout=20)

        def together(db, tr, **values):
            both_read.wait()  # both have seen "proposed"
            return real(db, tr, **values)

        monkeypatch.setattr(transfer_service, "_decide", together)
        with ThreadPoolExecutor(2) as pool:
            codes = sorted(
                f.result().status_code
                for f in (
                    pool.submit(client.post, f"/v1/transfers/{transfer}/accept", headers=ADMIN),
                    pool.submit(client.post, f"/v1/transfers/{transfer}/reject", headers=ADMIN),
                )
            )
        assert codes in ([200, 409], [200, 503]), codes
        with db_sess.SessionLocal() as db:
            status = db.get(Transfer, transfer).status
        assert status in ("accepted", "rejected") and _outbox(transfer) == (status == "accepted")


@pytest.mark.parametrize("route", ["X27", "X33"])
def test_a_waiting_proposal_of_an_older_revision_is_not_accepted(client_ctx, route: str) -> None:
    client, _ = client_ctx
    from test_routes_x26_to_x34 import ROUTE_CASES, _envelope

    _, source, target, kind, payload = next(c for c in ROUTE_CASES if c[0] == route)
    part = "part_plate_01"
    made = client.post("/v1/transfers", headers=ADMIN, json=_envelope(source, target, kind, payload, artifact_id=part, rev=1))
    assert made.status_code == 201 and made.json()["isStale"] is False, made.text
    snapshot = client.get(f"/v1/artifacts/{part}", headers=ADMIN).json()["snapshot"]
    assert client.post(f"/v1/artifacts/{part}/revisions", headers=ADMIN, json={"snapshot": snapshot}).status_code == 201
    [seen] = [t for t in client.get("/v1/transfers", headers=ADMIN).json() if t["transferId"] == made.json()["transferId"]]
    assert seen["isStale"] is True
    r = client.post(f"/v1/transfers/{seen['transferId']}/accept", headers=ADMIN)
    assert (r.status_code, r.json()["code"]) == (412, "STALE_TRANSFER_REVISION")
    assert client.post(f"/v1/transfers/{seen['transferId']}/reject", headers=ADMIN).json()["status"] == "rejected"
