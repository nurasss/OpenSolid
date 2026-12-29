"""SLD-PUBLISH-LINKS: an assembly with a broken part link cannot be published, and a refusal changes nothing.

Runs on SQLite; with OPENSOLID_TEST_PG_URL (an admin URL of a disposable server) also on PostgreSQL.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url, text

from app.core.ratelimit import rate_limiter
from app.db import session as db_sess
from app.main import app
from app.services import publish_links

ADMIN = {"X-Org-Id": "org_a", "X-User-Id": "usr_a", "X-User-Role": "admin"}
OTHER = {"X-Org-Id": "org_b", "X-User-Id": "usr_b", "X-User-Role": "admin"}
ASM = "asm"
SECRET = "secret_part_b"


@pytest.fixture(params=["sqlite", "postgresql"])
def client(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("OPENSOLID_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OPENSOLID_AUTO_SEED", "false")
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    admin = None
    url = f"sqlite:///{tmp_path / 't.db'}"
    if request.param == "postgresql":
        if not (pg := os.environ.get("OPENSOLID_TEST_PG_URL")):
            pytest.skip("OPENSOLID_TEST_PG_URL is not set")
        name = f"links_{uuid.uuid4().hex[:12]}"
        admin = create_engine(pg, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(text(f"CREATE DATABASE {name}"))
        url = make_url(pg).set(database=name).render_as_string(hide_password=False)
    db_sess.configure_database(url)
    db_sess.Base.metadata.create_all(bind=db_sess.engine)
    rate_limiter.reset()
    with TestClient(app) as c:
        for headers, part in ((ADMIN, "part_ok"), (OTHER, SECRET)):
            project = f"proj_{headers['X-Org-Id']}"
            assert c.post("/v1/projects", json={"projectId": project}, headers=headers).status_code == 201
            _create(c, part, "part", {"features": []}, headers)
        yield c
    db_sess.engine.dispose()
    if admin is not None:
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        admin.dispose()


def _create(c: Any, aid: str, kind: str, snapshot: dict[str, Any], headers: dict[str, str] = ADMIN) -> None:
    body = {"artifactId": aid, "kind": kind, "snapshot": snapshot}
    r = c.post(f"/v1/projects/proj_{headers['X-Org-Id']}/artifacts", json=body, headers=headers)
    assert (r.status_code, r.json()["status"]) == (201, "draft"), r.text


def _occ(part: Any = "part_ok", rev: Any = 1, **extra: Any) -> dict[str, Any]:
    return {"occurrenceId": "o1", "partId": part, "partRev": rev, "article": "A", **extra}


def _snap(*occs: Any) -> dict[str, Any]:
    return {"occurrences": list(occs), "mates": []}


def _revise(c: Any, rev: int, *occs: Any) -> None:
    r = c.post(f"/v1/artifacts/{ASM}/revisions", json={"snapshot": _snap(*occs)}, headers={**ADMIN, "If-Match": f'"{rev}"'})
    assert (r.status_code, r.json()["rev"]) == (201, rev + 1), r.text


def _to(c: Any, target: str, aid: str = ASM, headers: dict[str, str] = ADMIN) -> Any:
    return c.post(f"/v1/artifacts/{aid}/status", json={"targetStatus": target, "reason": "qa"}, headers=headers)


def _approve(c: Any, aid: str = ASM) -> None:
    for target in ("in_review", "approved"):
        assert _to(c, target, aid).status_code == 200


def _sql(statement: str, **params: Any) -> None:
    with db_sess.engine.begin() as conn:
        assert conn.execute(text(statement), params).rowcount == 1


def _is_pg() -> bool:
    return db_sess.engine.dialect.name == "postgresql"


def _store_snapshot(raw: str) -> None:
    value = "CAST(:s AS JSON)" if _is_pg() else ":s"
    _sql(f"UPDATE revisions SET snapshot = {value} WHERE artifact_id = 'asm'", s=raw)


def _dump() -> dict[str, list[str]]:
    """The whole database as raw values, so that damaged JSON can be compared too."""
    with db_sess.engine.connect() as conn:
        return {
            # A refusal for lack of rights is itself recorded (SLD-AUDIT-DENIED) and is not a change
            t.name: sorted(
                repr(tuple(r)) for r in conn.execute(text(f"SELECT * FROM {t.name}")) if getattr(r, "outcome", "") != "denied"
            )
            for t in db_sess.Base.metadata.sorted_tables
        }


def _refused(c: Any, *codes: str) -> dict[str, Any]:
    """Publishing is refused for exactly these reasons and the database stays as it was."""
    before = _dump()
    r = _to(c, "published")
    assert (r.status_code, r.json()["code"]) == (409, "ASSEMBLY_LINKS_BROKEN"), r.text
    assert r.headers["content-type"] == "application/problem+json"
    assert "decisionSignature" not in r.json()
    assert _dump() == before
    problem = r.json()
    assert [i["code"] for i in problem["diagnostics"]["issues"]] == list(codes)
    return problem


# ---------------- The three cases of SLD-LINK-QA ----------------
@pytest.mark.parametrize(
    ("occ", "code"), [(_occ(rev=99), "PART_REVISION_NOT_FOUND"), (_occ("part_absent"), "PART_NOT_FOUND")],
    ids=["missing_rev", "missing_part"],
)
def test_broken_first_revision_is_refused(client: Any, occ: dict[str, Any], code: str) -> None:
    _create(client, ASM, "assembly", _snap(occ))
    _approve(client)
    issue = _refused(client, code)["diagnostics"]["issues"][0]
    assert issue == {"code": code, "occurrenceId": "o1", "partId": occ["partId"], "partRev": occ["partRev"]}


def test_only_the_current_revision_counts(client: Any) -> None:
    """Good rev 1, broken rev 2: refused. Corrected rev 3: published, rev 2 stays as it was."""
    _create(client, ASM, "assembly", _snap(_occ()))
    _revise(client, 1, _occ(rev=77))
    _approve(client)
    _refused(client, "PART_REVISION_NOT_FOUND")
    old = [r for r in _dump()["revisions"] if "'asm'" in r]
    assert len(old) == 2

    _revise(client, 2, _occ())
    _approve(client)
    r = _to(client, "published")
    assert (r.status_code, r.json()["status"], r.json()["rev"]) == (200, "published", 3), r.text
    assert r.json()["decisionSignature"]
    assert client.get(f"/v1/assemblies/{ASM}/bom", headers=ADMIN).status_code == 200
    assert set(old) < set(_dump()["revisions"])


def test_refused_assembly_can_return_to_draft_and_be_corrected(client: Any) -> None:
    _create(client, ASM, "assembly", _snap(_occ(rev=99)))
    _approve(client)
    _refused(client, "PART_REVISION_NOT_FOUND")
    assert _to(client, "draft").status_code == 200
    assert client.patch(f"/v1/assemblies/{ASM}/occurrences/o1", json={"partRev": 1}, headers=ADMIN).status_code == 200
    _approve(client)
    assert _to(client, "published").status_code == 200


# ---------------- Tenant and target type ----------------
def test_part_of_another_organization_looks_absent(client: Any) -> None:
    _create(client, ASM, "assembly", _snap(_occ(SECRET)))
    _approve(client)
    foreign = _refused(client, "PART_NOT_FOUND")
    _revise(client, 1, _occ("part_absentee"))
    _approve(client)
    absent = _refused(client, "PART_NOT_FOUND")
    for p in (foreign, absent):
        p.pop("traceId")
        p["diagnostics"]["issues"][0].pop("partId")  # the caller's own value
    absent["detail"] = absent["detail"].replace("Revision 2", "Revision 1")
    absent["diagnostics"]["rev"] = 1
    assert foreign == absent
    assert "org_b" not in json.dumps(foreign)


def test_revision_row_of_another_organization_does_not_count(client: Any) -> None:
    _create(client, ASM, "assembly", _snap(_occ()))
    _approve(client)
    _sql("UPDATE revisions SET org_id = 'org_b' WHERE artifact_id = 'part_ok'")
    _refused(client, "PART_REVISION_NOT_FOUND")


@pytest.mark.parametrize("kind", ["assembly", "sketch", "bom"])
def test_target_must_be_a_part(client: Any, kind: str) -> None:
    _create(client, "other", kind, {})
    _create(client, ASM, "assembly", _snap(_occ("other")))
    _approve(client)
    _refused(client, "TARGET_NOT_A_PART")


def test_rights_are_checked_first(client: Any) -> None:
    _create(client, ASM, "assembly", _snap(_occ(rev=99)))
    _approve(client)
    before = _dump()
    r = _to(client, "published", headers={**ADMIN, "X-User-Role": "editor"})
    assert r.status_code == 403 and "diagnostics" not in r.json()
    r = _to(client, "published", headers=OTHER)
    assert (r.status_code, r.json()["code"]) == (404, "ARTIFACT_NOT_FOUND")
    assert _dump() == before


# ---------------- Hidden and damaged links ----------------
def test_every_occurrence_is_checked_including_hidden(client: Any) -> None:
    _create(client, ASM, "assembly", _snap(_occ(), _occ(rev=5, visible=False), _occ("gone", visible=False)))
    _approve(client)
    _refused(client, "PART_REVISION_NOT_FOUND", "PART_NOT_FOUND")


DAMAGED = [
    None, "x", {}, _occ(None), _occ(""), _occ(7), _occ(["part_ok"]), _occ("a\x00b"), _occ("\ud800"), _occ(rev=None), _occ(rev="x"),
    _occ(rev=True), _occ(rev=1.5), _occ(rev=float("nan")), _occ(rev=float("inf")), _occ(rev={"a": 1}),
]  # fmt: skip


def test_damaged_links_are_refused(client: Any) -> None:
    _create(client, ASM, "assembly", _snap())
    _approve(client)
    # PostgreSQL does not store NaN and Infinity in a JSON column
    damaged = [d for d in DAMAGED if not (_is_pg() and ("NaN" in json.dumps(d) or "Infinity" in json.dumps(d)))]
    assert len(damaged) == len(DAMAGED) - 2 * _is_pg()
    _store_snapshot(json.dumps(_snap(*damaged, _occ(rev=10**30))))
    _refused(client, *["LINK_INVALID"] * len(damaged), "PART_REVISION_NOT_FOUND")


@pytest.mark.parametrize("raw", ["{broken", "null", "[]", '{"occurrences": null}', '{"occurrences": {"a": 1}}'])
def test_unreadable_snapshot_is_refused(client: Any, raw: str) -> None:
    _create(client, ASM, "assembly", _snap(_occ()))
    _approve(client)
    if _is_pg() and raw == "{broken":
        pytest.skip("PostgreSQL does not store invalid JSON")
    _store_snapshot(raw)
    _refused(client, "SNAPSHOT_UNREADABLE")


def test_missing_revision_row_is_refused(client: Any) -> None:
    _create(client, ASM, "assembly", _snap(_occ()))
    _approve(client)
    _sql("DELETE FROM revisions WHERE artifact_id = 'asm'")
    _refused(client, "CURRENT_REVISION_MISSING")


def test_long_list_is_counted_in_full_but_reported_in_part(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(publish_links, "_IDS_PER_QUERY", 7)
    _create(client, ASM, "assembly", _snap(_occ(), *(_occ(f"gone_{i}") for i in range(30))))
    _approve(client)
    problem = _refused(client, *["PART_NOT_FOUND"] * publish_links.MAX_REPORTED)
    assert problem["diagnostics"]["issueCount"] == 30


# ---------------- What must keep working ----------------
@pytest.mark.parametrize("occs", [[], [_occ()], [_occ(rev="1"), _occ(visible=False)]], ids=["empty", "one", "text_rev"])
def test_valid_assembly_is_published(client: Any, occs: list[Any]) -> None:
    _create(client, ASM, "assembly", _snap(*occs))
    _approve(client)
    r = _to(client, "published")
    assert r.status_code == 200 and r.json()["decisionSignature"], r.text
    assert client.get(f"/v1/assemblies/{ASM}/bom", headers=ADMIN).status_code == 200


def test_other_kinds_and_steps_are_not_affected(client: Any) -> None:
    _approve(client, "part_ok")
    assert _to(client, "published", "part_ok").status_code == 200
    # Published before this check existed: it can be archived, but not published once more
    _create(client, ASM, "assembly", _snap(_occ(rev=99)))
    _approve(client)
    _sql("UPDATE artifacts SET status = 'published' WHERE artifact_id = 'asm'")
    _sql("UPDATE revisions SET status = 'published' WHERE artifact_id = 'asm'")
    _refused(client, "PART_REVISION_NOT_FOUND")
    assert _to(client, "archived").status_code == 200
