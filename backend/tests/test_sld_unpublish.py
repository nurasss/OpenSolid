"""SLD-UNPUBLISH: a withdrawal only applies to the revision, status and earlier withdrawal it has read.

Runs on SQLite; with OPENSOLID_TEST_PG_URL (an admin URL of a disposable server) also on PostgreSQL.
"""
# ruff: noqa: F811

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from typing import Any

import pytest
from sqlalchemy import text
from test_sld_immutable import READER, STRANGER, _dump, _rebuilt
from test_sld_rebind import (  # noqa: F401
    ADMIN,
    ART,
    EDITOR,
    PART,
    _status,
    _wait_until_blocked,
    client,
)
from test_sld_status import _audit, _confirm, _lost, _overtake, _part, _revise, _statuses

from app import main as app_main
from app.db import session as db_sess
from app.services import revision_service

PUBLISHED = ("in_review", "approved", "published")
PUBLISHER = {**EDITOR, "X-User-Id": "usr_p", "X-User-Role": "publisher"}
FLAGS = ("is_stale", "stale_reason", "unpublished_reason")


def _withdraw(c: Any, reason: str = "late", headers: dict[str, str] = PUBLISHER) -> Any:
    return c.post(ART + "/unpublish", json={"reason": reason}, headers=headers)


def _flags(state: dict[str, Any]) -> tuple[bool, str | None, str | None]:
    art = _part(state)[0]
    return bool(art["is_stale"]), art["stale_reason"], art["unpublished_reason"]


def _withdrawals(state: dict[str, Any]) -> list[tuple[int, str]]:
    rows = sorted(state["audit_logs"], key=lambda r: r["id"])
    return [(r["prev_rev"], r["actor_id"]) for r in rows if r["action"] == "artifact.unpublish"]


@pytest.mark.parametrize("republished", [False, True], ids=["draft", "published"])
def test_withdrawal_does_not_mark_a_revision_created_meanwhile(client, monkeypatch, republished) -> None:
    _status(client, *PUBLISHED)

    def rival() -> None:
        assert _revise(client).status_code == 201
        if republished:  # the same status again, but another revision with its own signature
            _status(client, *PUBLISHED)

    seen = _overtake(monkeypatch, app_main, "unpublish_artifact", rival)
    r = _withdraw(client)
    assert seen, "the interleaving did not happen"
    assert _dump() == seen
    _lost(r)
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["allowedAction"] and r.json()["traceId"]
    assert _flags(seen)[2] is None and _withdrawals(seen) == []
    # After a reload the same person can withdraw what they now see
    assert _withdraw(client).json()["rev"] == 2
    assert _withdrawals(_dump()) == [(2, "usr_p")]


@pytest.mark.parametrize(
    "path,rival", [(PUBLISHED, "archived"), (PUBLISHED[:2], "published"), (PUBLISHED[:2], "draft")], ids=lambda v: v if isinstance(v, str) else v[-1]
)
def test_withdrawal_overtaken_by_a_status_change_writes_nothing(client, monkeypatch, path, rival) -> None:
    _status(client, *path)
    seen = _overtake(monkeypatch, app_main, "unpublish_artifact", lambda: _status(client, rival))
    r = _withdraw(client)
    assert seen and _dump() == seen
    _lost(r)
    assert _statuses(seen) == (rival, [rival])


def test_withdrawal_does_not_replace_a_reason_given_meanwhile(client, monkeypatch) -> None:
    _status(client, *PUBLISHED)
    seen = _overtake(monkeypatch, app_main, "unpublish_artifact", lambda: _withdraw(client, "first", ADMIN))
    r = _withdraw(client, "second")
    assert seen and _dump() == seen
    _lost(r)
    assert _flags(seen) == (True, "Unpublished: first", "first") and _withdrawals(seen) == [(1, "usr_admin")]


def test_withdrawal_does_not_cover_content_replaced_meanwhile(client, monkeypatch) -> None:
    """Withdrawing is not limited to published documents; the same guard holds for a draft rebuilt in place."""

    def rival() -> None:
        _rebuilt(client, 20.0)

    seen = _overtake(monkeypatch, app_main, "unpublish_artifact", rival)
    r = _withdraw(client)
    assert seen and _dump() == seen
    _lost(r)


@pytest.mark.parametrize("outcome", ["commit", "rollback"])
@pytest.mark.parametrize("rival", ["revision", "status"])
def test_withdrawal_waits_for_a_write_in_flight(client, monkeypatch, rival, outcome) -> None:
    _status(client, *PUBLISHED)
    before, started, real = _dump(), Event(), app_main.unpublish_artifact

    def withdraw(*args: Any, **kwargs: Any) -> Any:
        started.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "unpublish_artifact", withdraw)
    with ThreadPoolExecutor(1) as pool, db_sess.engine.connect() as conn:
        if rival == "revision":
            conn.execute(text(f"UPDATE artifacts SET current_rev=2, snapshot_version=snapshot_version+1, status='draft' WHERE artifact_id='{PART}'"))
            conn.execute(text(
                "INSERT INTO revisions (org_id, artifact_id, rev, status, snapshot, metrics, author_id, release_blocked, created_at)"
                " SELECT org_id, artifact_id, 2, 'draft', snapshot, metrics, author_id, release_blocked, created_at"
                f" FROM revisions WHERE artifact_id='{PART}' AND rev=1"
            ))
        else:
            conn.execute(text(f"UPDATE artifacts SET status='archived' WHERE artifact_id='{PART}'"))
            conn.execute(text(f"UPDATE revisions SET status='archived' WHERE artifact_id='{PART}'"))
        fut = pool.submit(_withdraw, client)
        try:
            assert started.wait(30)
            _wait_until_blocked(fut)
        finally:
            getattr(conn, outcome)()
        r = fut.result(30)
    after = _dump()
    if outcome == "commit":
        _lost(r)
        assert _flags(after) == _flags(before) and after["audit_logs"] == before["audit_logs"]
        assert _part(after)[1][0]["decision_signature"] == _part(before)[1][0]["decision_signature"]
    else:
        assert r.status_code == 200, r.text[:300]
        assert _flags(after) == (True, "Unpublished: late", "late") and _withdrawals(after) == [(1, "usr_p")]
        assert _part(after)[1] == _part(before)[1]


@pytest.mark.parametrize("rival", ["revision", "archived", "withdrawal"])
def test_simultaneous_requests_leave_one_consistent_result(client, monkeypatch, rival) -> None:
    """Both requests have read the published revision before either writes."""
    _status(client, *PUBLISHED)
    barrier = Barrier(2)

    def meet(owner: Any, step: str) -> None:
        real = getattr(owner, step)

        def wait(*args: Any, **kwargs: Any) -> Any:
            barrier.wait(30)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, step, wait)

    meet(app_main, "unpublish_artifact")
    if rival == "revision":
        meet(app_main, "commit_revision_transaction")
        other = lambda: _revise(client)  # noqa: E731
    elif rival == "archived":
        meet(app_main, "transition_revision_status")
        other = lambda: client.post(ART + "/status", json={"targetStatus": "archived"}, headers=ADMIN)  # noqa: E731
    else:
        other = lambda: _withdraw(client, "other", ADMIN)  # noqa: E731
    with ThreadPoolExecutor(2) as pool:
        mine, theirs = pool.submit(_withdraw, client), pool.submit(other)
        r, o = mine.result(60), theirs.result(60)
    after = _dump()
    if rival == "withdrawal":
        assert sorted([r.status_code, o.status_code]) == [200, 409]
        _lost(r if r.status_code == 409 else o)
        reason, actor = ("late", "usr_p") if r.status_code == 200 else ("other", "usr_admin")
        assert _flags(after)[2] == reason and _withdrawals(after) == [(1, actor)]
        return
    assert o.status_code in (200, 201), o.text[:300]  # a withdrawal does not stop the other operation
    if r.status_code == 200:  # it was first, so it was about revision 1 while that was published
        assert (r.json()["rev"], r.json()["status"]) == (1, "published") and _withdrawals(after) == [(1, "usr_p")]
    else:
        _lost(r)
        assert _flags(after)[2] is None and _withdrawals(after) == []


def test_failure_after_the_write_rolls_the_withdrawal_back(client, monkeypatch) -> None:
    _status(client, *PUBLISHED)
    before, reached = _dump(), []

    def broken(db: Any, *args: Any, **kwargs: Any) -> None:
        row = db.execute(text(f"SELECT unpublished_reason FROM artifacts WHERE artifact_id='{PART}'"))
        reached.append(row.scalar_one())
        raise RuntimeError("audit is not available")

    with monkeypatch.context() as m:
        m.setattr(revision_service, "log_audit", broken)
        with pytest.raises(RuntimeError, match="audit is not available"):
            _withdraw(client)
    assert reached == ["late"], "the failure must come after the write"
    assert _dump() == before
    assert _withdraw(client).status_code == 200


def test_ordinary_withdrawal_and_access_rules(client) -> None:
    _status(client, *PUBLISHED)
    before = _dump()
    for headers, code in ((READER, 403), (EDITOR, 403), ({**STRANGER, "X-User-Role": "publisher"}, 404)):
        assert _withdraw(client, headers=headers).status_code == code
    r = _withdraw(client, "  ")
    assert (r.status_code, r.json()["code"]) == (422, "REASON_REQUIRED")
    assert _part(_dump()) == _part(before) and _withdrawals(_dump()) == []

    r = _withdraw(client, " Material recall ")
    assert r.status_code == 200 and r.json() == {
        "artifactId": PART, "rev": 1, "status": "published", "isStale": True, "unpublishedReason": "Material recall",
    }
    after = _dump()
    assert _flags(after) == (True, "Unpublished: Material recall", "Material recall")
    changed = {k for k, v in _part(after)[0].items() if v != _part(before)[0][k]}
    assert changed == {*FLAGS, "updated_at"}
    assert _part(after)[1] == _part(before)[1] and _part(after)[1][0]["decision_signature"]
    # Correcting the reason one after the other stays allowed, and so does the rest of the lifecycle
    assert _withdraw(client, "Wrong alloy").json()["unpublishedReason"] == "Wrong alloy"
    assert _withdrawals(_dump()) == [(1, "usr_p")] * 2
    _status(client, "archived")
    assert _audit(_dump(), "artifact.status.")[-1] == "artifact.status.archived"


def test_contour_confirmed_meanwhile_does_not_stop_a_withdrawal(client, monkeypatch) -> None:
    _status(client, *PUBLISHED)
    seen = _overtake(monkeypatch, app_main, "unpublish_artifact", lambda: _confirm(client))
    r = _withdraw(client)
    assert seen and r.status_code == 200, r.text[:300]
    after = _dump()
    assert _flags(after) == (True, "Unpublished: late", "late")
    assert _part(after)[0]["confirmed_contour_hash"] == _part(seen)[0]["confirmed_contour_hash"] is not None


# ---------------- Explicit revision: If-Match / expectedRev ----------------
def _withdraw_if(c: Any, where: str, value: Any, headers: dict[str, str] = PUBLISHER, reason: str = "late") -> Any:
    if where == "header":
        return c.post(ART + "/unpublish", json={"reason": reason}, headers={**headers, "If-Match": value})
    return c.post(ART + "/unpublish", json={"reason": reason, "expectedRev": value}, headers=headers)


def _publish_second_revision(c: Any) -> None:
    _status(c, *PUBLISHED)
    assert _revise(c).status_code == 201
    _status(c, *PUBLISHED)


@pytest.mark.parametrize(
    "where,value,expected",
    [("header", '"1"', 1), ("header", 'W/"1"', 1), ("header", '"rev-1"', 1), ("header", '"3"', 3), ("body", 1, 1), ("body", "1", 1), ("body", 0, 0)],
)
def test_withdrawal_of_another_revision_is_refused(client, where, value, expected) -> None:
    """The person looked at revision 1; revision 2 was published before the request was sent."""
    _publish_second_revision(client)
    before = _dump()
    r = _withdraw_if(client, where, value)
    assert (r.status_code, r.json().get("code")) == (412, "PRECONDITION_FAILED"), r.text[:300]
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["diagnostics"] == {"expectedRev": expected, "currentRev": 2}
    assert r.json()["allowedAction"] and r.json()["traceId"]
    assert _dump() == before and _flags(before)[2] is None and _withdrawals(before) == []
    assert client.get("/v1/conflicts", headers=ADMIN).json() == []
    # After a reload the same person can withdraw what they now see
    assert _withdraw_if(client, "header", '"2"').json()["rev"] == 2
    assert _withdrawals(_dump()) == [(2, "usr_p")]


@pytest.mark.parametrize(
    "where,value", [("header", '"2"'), ("header", "2"), ("header", 'W/"2"'), ("header", "*"), ("body", 2), ("body", "2"), ("body", None)]
)
def test_withdrawal_of_the_current_revision_is_accepted(client, where, value) -> None:
    _publish_second_revision(client)
    r = _withdraw_if(client, where, value)
    assert r.status_code == 200 and r.json() == {
        "artifactId": PART, "rev": 2, "status": "published", "isStale": True, "unpublishedReason": "late",
    }
    assert _flags(_dump()) == (True, "Unpublished: late", "late") and _withdrawals(_dump()) == [(2, "usr_p")]


def test_withdrawal_without_a_condition_applies_to_the_current_revision(client) -> None:
    _publish_second_revision(client)
    r = _withdraw(client)
    assert (r.status_code, r.json()["rev"]) == (200, 2)
    assert _withdrawals(_dump()) == [(2, "usr_p")]


@pytest.mark.parametrize(
    "where,value",
    [("header", '"abc"'), ("header", ""), ("header", '""'), ("header", '"1", "2"'), ("body", "abc"), ("body", ""), ("body", 1.5), ("body", True), ("body", [1])],
)
def test_malformed_revision_is_refused(client, where, value) -> None:
    _status(client, *PUBLISHED)
    before = _dump()
    r = _withdraw_if(client, where, value)
    assert (r.status_code, r.json().get("code")) == (422, "INVALID_IF_MATCH"), r.text[:300]
    assert r.headers["content-type"].startswith("application/problem+json")
    assert _dump() == before


def test_header_wins_over_the_body(client) -> None:
    _publish_second_revision(client)
    before = _dump()
    for header, body, code in (('"1"', 2, 412), ('"2"', 1, 200)):
        r = client.post(
            ART + "/unpublish", json={"reason": "late", "expectedRev": body}, headers={**PUBLISHER, "If-Match": header}
        )
        assert r.status_code == code, r.text[:300]
        assert (_dump() == before) is (code == 412)


@pytest.mark.parametrize("value", ['"1"', '"2"', '"abc"'], ids=["old", "current", "malformed"])
def test_access_is_checked_before_the_revision(client, value) -> None:
    _publish_second_revision(client)
    before = _dump()
    for headers, code in ((READER, 403), (EDITOR, 403), ({**STRANGER, "X-User-Role": "publisher"}, 404)):
        r = _withdraw_if(client, "header", value, headers=headers)
        assert r.status_code == code and "diagnostics" not in r.json(), r.text[:300]
    assert _dump() == before


def test_current_revision_still_needs_a_reason(client) -> None:
    _status(client, *PUBLISHED)
    before = _dump()
    r = _withdraw_if(client, "header", '"1"', reason="  ")
    assert (r.status_code, r.json()["code"]) == (422, "REASON_REQUIRED") and _dump() == before


def test_revision_replaced_after_the_condition_was_read_is_409(client, monkeypatch) -> None:
    """The condition held when the request read the document, so this is the race inside the request."""
    _status(client, *PUBLISHED)
    seen = _overtake(monkeypatch, app_main, "unpublish_artifact", lambda: _revise(client))
    r = _withdraw_if(client, "header", '"1"')
    assert seen and _dump() == seen
    _lost(r)
    assert _flags(seen)[2] is None and _withdrawals(seen) == []
