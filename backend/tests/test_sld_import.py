"""SLD-PKG-IMPORT (FMT-03): a transferred project opens as an independent copy."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import func, select
from test_sld_package import _damaged, _export, _holes, _rewritten

from app.cad.mate_refs import check_evidence
from app.db import session as db_sess
from app.db.models import Artifact, AuditLog, Project, Revision

ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}
DEMO = "proj_opensolid_demo"


def _import(client, data: bytes, headers: dict | None = None):
    return client.post(
        "/v1/projects/import-package", headers=headers or ADMIN, files={"file": ("p.zip", data, "application/zip")}
    )


def _state() -> tuple[int, int, int, int]:
    with db_sess.SessionLocal() as db:
        return tuple(db.scalar(select(func.count()).select_from(t)) for t in (Project, Artifact, Revision, AuditLog))  # type: ignore[return-value]


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


@pytest.mark.parametrize("holes", [0, 200])
def test_a_project_with_holes_opens(client_ctx, holes: int) -> None:
    client, _ = client_ctx
    made = client.post("/v1/projects", headers=ADMIN, json={"name": f"holes {holes}"}).json()["projectId"]
    client.post(f"/v1/projects/{made}/artifacts", headers=ADMIN, json={"kind": "part", "snapshot": {"features": _holes(holes)}})
    res = _import(client, _export(client, made))
    assert res.status_code == 201, res.text


def test_an_imported_project_is_an_independent_copy(client_ctx) -> None:
    client, _ = client_ctx
    source = {a["artifactId"]: a for a in client.get(f"/v1/projects/{DEMO}/artifacts", headers=ADMIN).json()}
    data = _export(client)
    with db_sess.SessionLocal() as db:
        before_rows = {
            (r.artifact_id, r.rev): json.dumps(r.snapshot, sort_keys=True) for r in db.execute(select(Revision)).scalars()
        }
    first, second = _import(client, data).json(), _import(client, data).json()
    assert first["projectId"] != second["projectId"] != DEMO
    ids = first["artifactIds"]
    assert set(ids) == set(source) and not set(ids.values()) & set(source)
    assert first["missingLinks"] == 0
    with db_sess.SessionLocal() as db:
        for (aid, rev), snapshot in before_rows.items():
            original = db.execute(select(Revision).where(Revision.artifact_id == aid, Revision.rev == rev)).scalar_one()
            assert json.dumps(original.snapshot, sort_keys=True) == snapshot, "the source changed"
            copy = db.execute(select(Revision).where(Revision.artifact_id == ids[aid], Revision.rev == rev)).scalar_one()
            assert (copy.status, copy.metrics.get("volumeMm3"), copy.geometry_hash) == (
                original.status, original.metrics.get("volumeMm3"), original.geometry_hash,
            )
            assert copy.author_id == f"pkg:{original.author_id}" and copy.decision_signature is None
            assert not (set(source) & set(_strings(copy.snapshot))), "a link still points at the source"
            for mate in copy.snapshot.get("mates", []):
                for side in ("refA", "refB"):
                    ref = mate.get(side) or {}
                    if "evidence" in ref:
                        check_evidence(ref["canonical"], ref["evidence"])
        for aid, was in source.items():
            now = db.get(Artifact, ids[aid])
            assert (now.current_rev, now.status) == (was["currentRev"], was["status"])
            if was.get("derivedFrom"):
                old, rev = was["derivedFrom"].split("@")
                assert now.derived_from == f"{ids[old]}@{rev}"
        audit = db.execute(select(AuditLog).where(AuditLog.action == "project.import_package")).scalars().first()
        assert audit.meta["sourceProjectId"] == DEMO and len(audit.meta["packageSha256"]) == 64
    listed = client.get(f"/v1/artifacts/{ids['part_plate_01']}/revisions", headers=ADMIN).json()
    assert all(r["imported"] for r in listed)
    # and it can be passed on again
    assert _import(client, _export(client, first["projectId"])).status_code == 201


def test_a_refused_package_changes_nothing(client_ctx) -> None:
    client, _ = client_ctx
    data = _export(client)
    before = _state()
    for name, bad in _damaged(data).items():
        res = _import(client, bad)
        assert res.status_code == 422, (name, res.status_code, res.text)
    assert _import(client, data, {**ADMIN, "X-User-Id": "usr_reader", "X-User-Role": "reader"}).status_code == 403
    assert _state()[:3] == before[:3]


def test_a_package_of_the_earlier_format_opens(client_ctx) -> None:
    client, _ = client_ctx

    def old(name: str, raw: bytes) -> bytes:
        if not name.endswith(".json") or name.startswith(("refs/", "releases/")):
            return raw
        value = json.loads(raw)
        if name == "project.json":
            value["schemaVersion"] = "1.0"
            value.pop("ownerId"), value.pop("description")
            for att in value["attachments"]:
                if att["path"] in shrunk:
                    att["byteLength"], att["sha256"] = shrunk[att["path"]]
        else:
            for key in ("isStale", "staleReason", "unpublishedReason", "comments"):
                value.pop(key)
            for r in value["revisions"]:
                r.pop("createdAt")
        return json.dumps(value).encode()

    import hashlib

    data = _export(client)
    shrunk = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            if name.startswith("documents/"):
                raw = old(name, zf.read(name))
                shrunk[name] = (len(raw), hashlib.sha256(raw).hexdigest())
    res = _import(client, _rewritten(data, old))
    assert res.status_code == 201, res.text
    future = _rewritten(data, lambda n, b: b.replace(b'"schemaVersion": "1.1"', b'"schemaVersion": "9.0"') if n == "project.json" else b)
    assert _import(client, future).json()["code"] == "UNSUPPORTED_VERSION"
