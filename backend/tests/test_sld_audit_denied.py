"""SLD-AUDIT-DENIED (D5): a refused action is in the audit log of the organization the caller belongs to."""

from __future__ import annotations

from sqlalchemy import select

from app.db import session as db_sess
from app.db.models import AuditLog

READER = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_reader", "X-User-Role": "reader"}
ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}


def _denied() -> list[AuditLog]:
    with db_sess.SessionLocal() as db:
        return list(db.execute(select(AuditLog).where(AuditLog.outcome == "denied")).scalars())


def test_refusals_are_recorded_without_the_content_of_the_request(client_ctx) -> None:
    client, _ = client_ctx
    assert client.post("/v1/transfers/trf-x/accept", headers=READER).status_code == 403
    assert client.post("/v1/projects", headers=READER, json={"name": "SECRET-WORDS"}).status_code == 403
    assert client.get("/v1/audit", headers=READER).status_code == 403
    rows = _denied()
    assert [(r.org_id, r.actor_id, r.action, r.target_type, r.target_id) for r in rows] == [
        ("org_alpha", "usr_reader", "POST /v1/transfers/{transfer_id}/accept", "transfers", "trf-x"),
        ("org_alpha", "usr_reader", "POST /v1/projects", "projects", "-"),
        ("org_alpha", "usr_reader", "GET /v1/audit", "audit", "-"),
    ]
    assert "SECRET-WORDS" not in str([r.meta for r in rows])
    listed = client.get("/v1/audit", headers=ADMIN).json()
    assert any(row["outcome"] == "denied" for row in (listed if isinstance(listed, list) else listed["items"]))


def test_a_stranger_writes_nothing_into_another_organization(client_ctx, monkeypatch) -> None:
    client, _ = client_ctx
    monkeypatch.setenv("OPENSOLID_ALLOW_TEST_SESSION_MINT", "true")
    res = client.post("/v1/auth/session", json={"orgId": "org_alpha", "userId": "usr_nobody"})
    assert res.status_code == 403 and _denied() == []
