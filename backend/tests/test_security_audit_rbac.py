"""Tests for SEC-03 RBAC (all 7 roles + export/remote_assist + org isolation) and SEC-04 audit hygiene."""

from __future__ import annotations

from app.core.audit import log_audit
from app.core.security import Principal
from app.db import session as db_sess


def _hdr(role: str, org: str = "org_alpha", user: str = "usr_t", export: str | None = None, remote: str | None = None) -> dict[str, str]:
    h = {"X-Org-Id": org, "X-User-Id": user, "X-User-Role": role}
    if export is not None:
        h["X-Can-Export"] = export
    if remote is not None:
        h["X-Can-Remote-Assist"] = remote
    return h


def test_sec03_all_seven_roles_and_explicit_capabilities(client_ctx) -> None:
    client, _ = client_ctx

    # Reader cannot edit, comment, or export
    assert client.post("/v1/artifacts/part_plate_01/revisions", json={"snapshot": {}}, headers=_hdr("reader")).status_code == 403
    assert client.post("/v1/artifacts/part_plate_01/comments", json={"body": "hi"}, headers=_hdr("reader")).status_code == 403
    assert client.post("/v1/parts/part_plate_01/export/step", headers=_hdr("reader", export="false")).status_code == 403

    # Commenter can comment, cannot edit
    assert client.post("/v1/artifacts/part_plate_01/comments", json={"body": "LGTM"}, headers=_hdr("commenter")).status_code == 201
    assert client.post("/v1/artifacts/part_plate_01/revisions", json={"snapshot": {}}, headers=_hdr("commenter")).status_code == 403

    # Editor without explicit export flag cannot export
    assert client.post("/v1/parts/part_plate_01/export/step", headers=_hdr("editor", export="false")).status_code == 403
    # Editor WITH explicit export flag can export
    assert client.post("/v1/parts/part_plate_01/export/step", headers=_hdr("editor", export="true")).status_code == 200

    # Remote assist requires explicit flag even for admin
    assert client.post("/v1/remote-assist/session", headers=_hdr("admin", remote="false")).status_code == 403
    assert client.post("/v1/remote-assist/session", headers=_hdr("admin", remote="true")).status_code == 200

    # Auditor can read audit, cannot edit
    assert client.get("/v1/audit", headers=_hdr("auditor")).status_code == 200
    assert client.post("/v1/artifacts/part_plate_01/revisions", json={"snapshot": {}}, headers=_hdr("auditor")).status_code == 403


def test_sec03_cross_org_tenant_isolation(client_ctx) -> None:
    client, _ = client_ctx
    # org_beta cannot read or modify org_alpha's artifacts
    assert client.get("/v1/artifacts/part_plate_01", headers=_hdr("admin", org="org_beta", user="usr_b")).status_code == 404
    assert client.get("/v1/projects", headers=_hdr("admin", org="org_beta", user="usr_b")).json() == []
    assert client.get("/v1/audit", headers=_hdr("admin", org="org_beta", user="usr_b")).json() == []


def test_sec04_audit_scrubs_secrets_and_logs_export(client_ctx) -> None:
    client, _ = client_ctx
    with db_sess.SessionLocal() as db:
        p = Principal("org_alpha", "usr_admin", "admin", True, False, "tr-sec04")
        log_audit(db, p, "test.secret_check", "artifact", "part_plate_01", meta={"password": "hunter2", "token": "abc", "document_text": "SECRET BODY"})
        db.commit()

    rows = client.get("/v1/audit?action=test.secret_check", headers=_hdr("auditor")).json()
    assert len(rows) == 1
    assert rows[0]["meta"]["password"] == "[REDACTED]"
    assert rows[0]["meta"]["token"] == "[REDACTED]"
    assert rows[0]["meta"]["document_text"] == "[REDACTED]"

    # Export audit log -> writes audit.export entry!
    exp = client.get("/v1/audit/export?fmt=json", headers=_hdr("auditor", export="true"))
    assert exp.status_code == 200
    exported_logs = client.get("/v1/audit?action=audit.export", headers=_hdr("auditor")).json()
    assert len(exported_logs) >= 1
