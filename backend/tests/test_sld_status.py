"""SLD-STATUS: a status change or a contour confirmation only applies to the exact state it was decided on,
and a new geometry always starts as an unconfirmed draft, whatever was committed while it was computed.

Runs on SQLite; with OPENSOLID_TEST_PG_URL (an admin URL of a disposable server) also on PostgreSQL.
"""
# ruff: noqa: F811

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from sqlalchemy import text
from test_sld_immutable import READER, STRANGER, _dump, _features, _rebuild, _rebuilt
from test_sld_rebind import (  # noqa: F401
    ADMIN,
    ART,
    EDITOR,
    PART,
    _get,
    _rebind,
    _status,
    _wait_until_blocked,
    body,
    client,
)

from app import main as app_main
from app.db import session as db_sess
from app.services import revision_service

CONTOUR = ("confirmed_contour_hash", "confirmed_contour_face_ref", "confirmed_contour_data")
# Where the document is, and the decision taken there
DECISIONS = [
    ([], "in_review"),
    (["in_review"], "approved"),
    (["in_review"], "draft"),
    (["in_review", "approved"], "published"),
    (["in_review", "approved"], "draft"),
    (["in_review", "approved", "published"], "archived"),
]
decisions = pytest.mark.parametrize("path,target", DECISIONS, ids=lambda v: v if isinstance(v, str) else (v or ["draft"])[-1])


def _change(c: Any, target: str, headers: dict[str, str] = ADMIN) -> Any:
    return c.post(ART + "/status", json={"targetStatus": target, "reason": "late"}, headers=headers)


def _revise(c: Any, headers: dict[str, str] | None = None) -> Any:
    return c.post(ART + "/revisions", json={"snapshot": {"features": _features(20.0)}}, headers={**EDITOR, **(headers or {})})


def _confirm(c: Any, headers: dict[str, str] = ADMIN) -> Any:
    return c.post(f"/v1/parts/{PART}/confirm-contour", json={}, headers=headers)


def _part(state: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    [art] = [r for r in state["artifacts"] if r["artifact_id"] == PART]
    return art, sorted((r for r in state["revisions"] if r["artifact_id"] == PART), key=lambda r: r["rev"])


def _statuses(state: dict[str, Any]) -> tuple[str, list[str]]:
    art, revs = _part(state)
    assert art["status"] == revs[-1]["status"] and art["current_rev"] == revs[-1]["rev"]
    return art["status"], [r["status"] for r in revs]


def _audit(state: dict[str, Any], prefix: str) -> list[str]:
    return [r["action"] for r in sorted(state["audit_logs"], key=lambda r: r["id"]) if r["action"].startswith(prefix)]


def _lost(r: Any) -> None:
    assert (r.status_code, r.json().get("code")) == (409, "CONCURRENT_WRITE"), r.text[:300]


def _overtake(monkeypatch: Any, owner: Any, step: str, rival: Callable[[], Any]) -> dict[str, Any]:
    """Commit `rival` right before `step` of the next request; returns the database as the rival left it."""
    real, seen = getattr(owner, step), {}

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(owner, step, real)
        r = rival()
        assert r is None or r.status_code in (200, 201), r.text[:300]
        seen.update(_dump())
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, step, interleaved)
    return seen


def _x32(c: Any, loops: dict[str, Any], ghash: str, rev: int, event: str) -> Any:
    keys = ("thicknessMm", "outerLoop", "innerLoops")
    return c.post("/v1/transfers", headers=ADMIN, json={
        "schemaVersion": "1.0", "eventId": event, "operationId": f"op-{event}", "projectId": "proj_opensolid_demo",
        "source": {"app": "OpenSolid", "artifactId": PART, "rev": rev}, "target": "OpenLaser",
        "kind": "FaceLoops", "occurredAt": "2026-12-25T00:00:00Z",
        "payload": {"isPlanar": True, "units": "mm", "contourHash": ghash, **{k: loops[k] for k in keys}},
    })


# ---------------- Status ----------------
@decisions
def test_status_change_overtaken_by_a_new_revision_writes_nothing(client, monkeypatch, path, target) -> None:
    _status(client, *path)
    seen = _overtake(monkeypatch, app_main, "transition_revision_status", lambda: _revise(client))
    r = _change(client, target)
    assert seen, "the interleaving did not happen"
    assert _dump() == seen
    _lost(r)
    assert _statuses(seen) == ("draft", [(path or ["draft"])[-1], "draft"])
    # The new draft goes through review on its own
    _status(client, "in_review", "approved", "published")
    assert _statuses(_dump())[0] == "published"


@pytest.mark.parametrize("path", [["in_review"], ["in_review", "approved"], ["in_review", "approved", "published"]], ids=lambda p: p[-1])
def test_new_revision_is_a_draft_after_a_status_change_overtook_it(client, monkeypatch, path) -> None:
    seen = _overtake(monkeypatch, revision_service, "claim_snapshot_write", lambda: _status(client, *path))
    key = {"Idempotency-Key": "new-rev-1"}
    r = _revise(client, key)
    assert seen, "the interleaving did not happen"
    assert r.status_code == 201, r.text[:300]
    after = _dump()
    assert _statuses(after) == ("draft", [path[-1], "draft"])
    assert _part(after)[1][0] == _part(seen)[1][0]
    again = _revise(client, key)
    assert again.json() == {**r.json(), "replayed": True} and _dump() == after


@pytest.mark.parametrize(
    "path,rival,target",
    [
        ([], "in_review", "in_review"),
        (["in_review"], "draft", "approved"),
        (["in_review"], "approved", "draft"),
        (["in_review"], "approved", "approved"),
        (["in_review", "approved"], "draft", "published"),
        (["in_review", "approved"], "published", "draft"),
        (["in_review", "approved"], "published", "published"),
    ],
    ids=lambda v: v if isinstance(v, str) else (v or ["draft"])[-1],
)
def test_only_one_of_two_status_changes_is_applied(client, monkeypatch, path, rival, target) -> None:
    _status(client, *path)
    seen = _overtake(monkeypatch, app_main, "transition_revision_status", lambda: _status(client, rival))
    r = _change(client, target)
    assert seen, "the interleaving did not happen"
    assert _dump() == seen
    _lost(r)
    assert _statuses(seen) == (rival, [rival])


def test_approval_does_not_cover_content_replaced_meanwhile(client, monkeypatch) -> None:
    """The status is `in_review` again, but the reviewer has not seen this geometry."""
    _status(client, "in_review")

    def rival() -> None:
        _status(client, "draft")
        _rebuilt(client, 20.0)
        _status(client, "in_review")

    seen = _overtake(monkeypatch, app_main, "transition_revision_status", rival)
    r = _change(client, "approved")
    assert seen and _dump() == seen
    _lost(r)
    assert _change(client, "approved").status_code == 200


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
@pytest.mark.parametrize("rival", ["revision", "status"])
def test_status_change_waits_for_a_write_in_flight(client, monkeypatch, rival, outcome) -> None:
    _status(client, "in_review")
    before, started, real = _dump(), Event(), app_main.transition_revision_status

    def transition(*args: Any, **kwargs: Any) -> Any:
        started.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "transition_revision_status", transition)
    with ThreadPoolExecutor(1) as pool, db_sess.engine.connect() as conn:
        if rival == "revision":
            conn.execute(text(f"UPDATE artifacts SET current_rev=2, snapshot_version=snapshot_version+1, status='draft' WHERE artifact_id='{PART}'"))
            conn.execute(text(
                "INSERT INTO revisions (org_id, artifact_id, rev, status, snapshot, metrics, author_id, release_blocked, created_at)"
                " SELECT org_id, artifact_id, 2, 'draft', snapshot, metrics, author_id, release_blocked, created_at"
                f" FROM revisions WHERE artifact_id='{PART}' AND rev=1"
            ))
        else:
            conn.execute(text(f"UPDATE artifacts SET status='draft' WHERE artifact_id='{PART}'"))
            conn.execute(text(f"UPDATE revisions SET status='draft' WHERE artifact_id='{PART}'"))
        fut = pool.submit(_change, client, "approved")
        try:
            assert started.wait(30)
            _wait_until_blocked(fut)
        finally:
            getattr(conn, outcome)()
        r = fut.result(30)
    after = _dump()
    if outcome == "commit":
        _lost(r)
        assert _statuses(after) == ("draft", ["in_review", "draft"] if rival == "revision" else ["draft"])
        assert after["audit_logs"] == before["audit_logs"]
        assert not any(rev["decision_signature"] for rev in _part(after)[1])
    else:
        assert r.status_code == 200, r.text[:300]
        assert _statuses(after) == ("approved", ["approved"])
        assert len(after["audit_logs"]) == len(before["audit_logs"]) + 1


def test_ordinary_status_changes_and_access_rules(client) -> None:
    before = _dump()
    for headers, code in ((READER, 403), (STRANGER, 404)):
        assert _change(client, "in_review", headers).status_code == code
    assert _part(_dump()) == _part(before)
    r = _change(client, "published")
    assert (r.status_code, r.json()["code"]) == (409, "INVALID_TRANSITION")

    assert _change(client, "in_review", EDITOR).status_code == 200
    assert _change(client, "approved", EDITOR).status_code == 403
    assert client.post(ART + "/status", json={"targetStatus": "draft"}, headers=ADMIN).status_code == 422
    _status(client, "draft", "in_review")
    r = _change(client, "approved")
    row = _part(_dump())[1][0]
    assert r.json()["previousStatus"] == "in_review" and r.json()["status"] == "approved"
    assert r.json()["decisionSignature"] == row["decision_signature"] and row["reviewer_id"] == "usr_admin"
    _status(client, "published", "published")  # repeating a publication one after the other stays allowed
    after = _dump()
    assert _statuses(after) == ("published", ["published"])
    want = ["in_review", "draft", "in_review", "approved", "published", "published"]
    assert _audit(after, "artifact.status.") == [f"artifact.status.{s}" for s in want]
    assert _part(after)[0]["snapshot_version"] == _part(before)[0]["snapshot_version"]


# ---------------- Contour ----------------
GEOMETRY_WRITES = {
    "rebuild": lambda c: _rebuild(c, _features(20.0)),
    "broken_rebuild": lambda c: _rebuild(c, _features(20.0, broken=True)),
    "empty_rebuild": lambda c: _rebuild(c, []),  # succeeds without a body
    "revision": _revise,
}
geometry_writes = pytest.mark.parametrize("write", list(GEOMETRY_WRITES))


@geometry_writes
@pytest.mark.parametrize("confirmed", [False, True], ids=["first", "repeated"])
@pytest.mark.parametrize("step", ["extract_face_loops", "compute_geometry_hash"])
def test_contour_of_replaced_geometry_is_not_confirmed(client, monkeypatch, step, confirmed, write) -> None:
    if confirmed:
        assert _confirm(client).status_code == 200
    seen = _overtake(monkeypatch, app_main, step, lambda: GEOMETRY_WRITES[write](client))
    r = _confirm(client)
    assert seen, "the interleaving did not happen"
    assert _dump() == seen
    _lost(r)
    assert [_part(seen)[0][k] for k in CONTOUR] == [None] * 3


def _assert_unconfirmed(c: Any, state: dict[str, Any], old: dict[str, Any]) -> None:
    art, revs = _part(state)
    assert [art[k] for k in CONTOUR] == [None] * 3 and art["is_stale"]
    r = _x32(c, old["loops"], old["geometryHash"], revs[-1]["rev"], "evt-old")
    assert (r.status_code, r.json()["code"]) in ((409, "CONTOUR_UNCONFIRMED"), (409, "RELEASE_BLOCKED")), r.text[:300]


@geometry_writes
def test_new_geometry_clears_a_contour_confirmed_meanwhile(client, monkeypatch, write) -> None:
    old: dict[str, Any] = {}
    owner = revision_service if write == "revision" else app_main
    seen = _overtake(monkeypatch, owner, "claim_snapshot_write", lambda: old.update(_confirm(client).json()))
    r = GEOMETRY_WRITES[write](client)
    assert seen and _part(seen)[0]["confirmed_contour_hash"] == old["geometryHash"]
    assert r.status_code in (200, 201), r.text[:300]
    _assert_unconfirmed(client, _dump(), old)


@geometry_writes
@pytest.mark.parametrize("decision", ["accept_draft", "defer", "pin_previous"])
def test_impact_decision_on_replaced_geometry_writes_nothing(client, monkeypatch, decision, write) -> None:
    """An old "accept" must not clear the stale flag set by the new geometry."""
    assert _confirm(client).status_code == 200
    seen = _overtake(monkeypatch, app_main, "apply_impact_decision", lambda: GEOMETRY_WRITES[write](client))
    r = client.post(ART + "/impact/decide", json={"decision": decision, "reason": "late"}, headers=EDITOR)
    assert seen and _dump() == seen
    _lost(r)
    assert _part(seen)[0]["is_stale"]


def test_ordinary_impact_decisions(client) -> None:
    for decision, stale, why in (("defer", True, "why"), ("pin_previous", True, "Pinned to previous revision: why"), ("accept_draft", False, None)):
        r = client.post(ART + "/impact/decide", json={"decision": decision, "reason": "why"}, headers=EDITOR)
        assert r.status_code == 200 and (r.json()["isStale"], r.json()["staleReason"]) == (stale, why), r.text
        art = _part(_dump())[0]
        assert (bool(art["is_stale"]), art["stale_reason"]) == (stale, why)


def test_rebind_clears_a_contour_confirmed_meanwhile(client, body, monkeypatch) -> None:
    cands = _get(client)["rebuild"]["diagnostics"][0]["candidateRefs"]
    other = {**body, "newFaceRef": next(ref for ref in cands if ref != body["newFaceRef"])}
    assert _rebind(client, body).status_code == 200
    old: dict[str, Any] = {}
    def confirm_one() -> None:
        # The split part has several faces that look up, so one has to be named (SLD-CONTOUR-DEFAULT)
        face = next(f["topoRef"] for f in _get(client)["metrics"]["faces"] if f["isPlanar"] and f["normal"][2] > 0.99)
        old.update(client.post(f"/v1/parts/{PART}/confirm-contour", json={"faceRef": face}, headers=ADMIN).json())

    seen = _overtake(monkeypatch, app_main, "claim_snapshot_write", confirm_one)
    r = _rebind(client, other)
    assert seen and r.status_code == 200, r.text[:300]
    assert r.json()["geometryHash"] != old["geometryHash"]
    _assert_unconfirmed(client, _dump(), old)


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
def test_contour_confirmation_waits_for_a_rebuild_in_flight(client, monkeypatch, outcome) -> None:
    before, computed, real = _dump(), Event(), app_main.compute_geometry_hash

    def compute(*args: Any, **kwargs: Any) -> Any:
        computed.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "compute_geometry_hash", compute)
    with ThreadPoolExecutor(1) as pool, db_sess.engine.connect() as conn:
        conn.execute(text(f"UPDATE artifacts SET snapshot_version=snapshot_version+1 WHERE artifact_id='{PART}'"))
        conn.execute(text(f"UPDATE revisions SET geometry_hash='newer' WHERE artifact_id='{PART}'"))
        fut = pool.submit(_confirm, client)
        try:
            assert computed.wait(30)
            _wait_until_blocked(fut)
        finally:
            getattr(conn, outcome)()
        r = fut.result(30)
    after = _dump()
    art, [rev] = _part(after)
    if outcome == "commit":
        _lost(r)
        assert [art[k] for k in CONTOUR] == [None] * 3 and rev["geometry_hash"] == "newer"
        assert after["audit_logs"] == before["audit_logs"]
    else:
        assert r.status_code == 200, r.text[:300]
        assert art["confirmed_contour_hash"] == rev["geometry_hash"] == r.json()["geometryHash"]


def test_contour_and_status_do_not_get_in_each_others_way(client, monkeypatch) -> None:
    seen = _overtake(monkeypatch, app_main, "extract_face_loops", lambda: _status(client, "in_review"))
    r = _confirm(client)
    assert seen and r.status_code == 200, r.text[:300]
    assert _statuses(_dump()) == ("in_review", ["in_review"])
    seen = _overtake(monkeypatch, app_main, "transition_revision_status", lambda: _confirm(client))
    assert _change(client, "approved").status_code == 200
    art, [rev] = _part(_dump())
    assert seen and art["status"] == rev["status"] == "approved"
    assert art["confirmed_contour_hash"] == rev["geometry_hash"] and not art["is_stale"]


def test_ordinary_confirmation_and_x32(client) -> None:
    for headers, code in ((EDITOR, 403), ({**ADMIN, "X-Org-Id": "org_beta"}, 404)):
        assert _confirm(client, headers).status_code == code
    before = _dump()
    r = _confirm(client)
    assert r.status_code == 200, r.text[:300]
    old, after = r.json(), _dump()
    art, [rev] = _part(after)
    assert art["confirmed_contour_hash"] == rev["geometry_hash"] == old["geometryHash"]
    assert art["confirmed_contour_data"]["rev"] == 1 and not art["is_stale"] and art["stale_reason"] is None
    assert art["snapshot_version"] == _part(before)[0]["snapshot_version"]
    assert len(after["audit_logs"]) == len(before["audit_logs"]) + 1
    ok = _x32(client, old["loops"], old["geometryHash"], 1, "evt-1")
    assert ok.status_code in (200, 201), ok.text[:300]
    # The same geometry again keeps the confirmation, another one needs a new contour
    assert _rebuild(client, client.get(ART, headers=ADMIN).json()["snapshot"]["features"]).status_code == 200
    assert _part(_dump())[0]["confirmed_contour_hash"] == old["geometryHash"]
    _rebuilt(client, 20.0)
    _assert_unconfirmed(client, _dump(), old)
    new = _confirm(client).json()
    ok = _x32(client, new["loops"], new["geometryHash"], 1, "evt-2")
    assert new["geometryHash"] != old["geometryHash"] and ok.status_code in (200, 201), ok.text[:300]
