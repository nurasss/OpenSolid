"""SLD-STATUS + SLD-PUBLISH-LINKS: the link check and the publication are one step on one state of the assembly,
and of several simultaneous decisions exactly one is applied.

Runs on SQLite; with OPENSOLID_TEST_PG_URL (an admin URL of a disposable server) also on PostgreSQL.
"""
# ruff: noqa: F811

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier, Event
from typing import Any

import pytest
from test_sld_immutable import ASM, _asm_status, _dump
from test_sld_rebind import ADMIN, EDITOR, PART, _wait_until_blocked, client  # noqa: F401
from test_sld_status import _lost, _overtake

from app import main as app_main
from app.services import revision_service

URL = f"/v1/artifacts/{ASM}"


def _snap(part_rev: int) -> dict[str, Any]:
    return {"occurrences": [{"occurrenceId": "o1", "partId": PART, "partRev": part_rev, "article": "A"}], "mates": []}


def _revise(c: Any, part_rev: int) -> Any:
    return c.post(URL + "/revisions", json={"snapshot": _snap(part_rev)}, headers=EDITOR)


def _to(c: Any, target: str) -> Any:
    return c.post(URL + "/status", json={"targetStatus": target, "reason": "qa"}, headers=ADMIN)


def _state(rev_count: int) -> tuple[str, list[str]]:
    state = _dump()
    [art] = [r for r in state["artifacts"] if r["artifact_id"] == ASM]
    revs = sorted((r for r in state["revisions"] if r["artifact_id"] == ASM), key=lambda r: r["rev"])
    assert len(revs) == rev_count and art["current_rev"] == revs[-1]["rev"] and art["status"] == revs[-1]["status"]
    return art["status"], [r["status"] for r in revs]


def _is_broken(r: Any) -> None:
    assert (r.status_code, r.json().get("code")) == (409, "ASSEMBLY_LINKS_BROKEN"), r.text[:300]


@pytest.mark.parametrize("decided_on,replaced_by", [(1, 99), (99, 1)], ids=["good_to_broken", "broken_to_good"])
def test_publication_does_not_cover_links_replaced_meanwhile(client, monkeypatch, decided_on, replaced_by) -> None:
    """Another revision went through review completely: the status is `approved` again, the links are not the same."""
    assert _revise(client, decided_on).status_code == 201
    _asm_status(client, "in_review", "approved")

    def rival() -> None:
        assert _revise(client, replaced_by).status_code == 201
        _asm_status(client, "in_review", "approved")

    seen = _overtake(monkeypatch, app_main, "transition_revision_status", rival)
    r = _to(client, "published")
    assert seen and _dump() == seen
    _lost(r)
    assert _state(3) == ("approved", ["draft", "approved", "approved"])
    r = _to(client, "published")
    if replaced_by == 1:
        assert r.status_code == 200, r.text[:300]
    else:
        _is_broken(r)
        assert _dump() == seen


@pytest.mark.parametrize("part_rev", [1, 99], ids=["good", "broken"])
def test_new_revision_waits_for_the_link_check(client, monkeypatch, part_rev) -> None:
    """The check runs while the publication owns the assembly, so nothing can change between them."""
    assert _revise(client, part_rev).status_code == 201
    _asm_status(client, "in_review", "approved")
    real_check, real_claim = revision_service.ensure_assembly_links_publishable, revision_service.claim_snapshot_write
    writing, futs = Event(), []

    def claim(*args: Any, **kwargs: Any) -> Any:
        writing.set()
        return real_claim(*args, **kwargs)

    with ThreadPoolExecutor(1) as pool:
        def check(*args: Any) -> None:
            futs.append(pool.submit(_revise, client, 1))
            assert writing.wait(30)
            _wait_until_blocked(futs[0])
            real_check(*args)

        monkeypatch.setattr(revision_service, "claim_snapshot_write", claim)
        monkeypatch.setattr(revision_service, "ensure_assembly_links_publishable", check)
        r = _to(client, "published")
        rival = futs[0].result(30)
    assert rival.status_code == 201, rival.text[:300]
    if part_rev == 1:
        assert r.status_code == 200, r.text[:300]
        assert _state(3) == ("draft", ["draft", "published", "draft"])
    else:
        _is_broken(r)
        assert _state(3) == ("draft", ["draft", "approved", "draft"])


def _at_once(c: Any, monkeypatch: Any, *targets: str) -> list[Any]:
    """Both requests have read the assembly before either of them writes."""
    barrier, real = Barrier(len(targets), timeout=30), app_main.transition_revision_status

    def together(*args: Any, **kwargs: Any) -> Any:
        barrier.wait()
        return real(*args, **kwargs)

    with monkeypatch.context() as m, ThreadPoolExecutor(len(targets)) as pool:
        m.setattr(app_main, "transition_revision_status", together)
        futs: list[Future[Any]] = [pool.submit(_to, c, t) for t in targets]
        return [f.result(60) for f in futs]


@pytest.mark.parametrize(
    "path,targets",
    [
        ([], ("in_review", "in_review")),
        (["in_review"], ("approved", "draft")),
        (["in_review"], ("approved", "approved")),
        (["in_review", "approved"], ("published", "draft")),
        (["in_review", "approved"], ("published", "published")),
    ],
    ids=lambda v: "-".join(v) or "draft",
)
def test_one_of_two_simultaneous_decisions_is_applied(client, monkeypatch, path, targets) -> None:
    for i in range(3):
        assert _revise(client, 1).status_code == 201
        _asm_status(client, *path)
        audit = len(_dump()["audit_logs"])
        answers = _at_once(client, monkeypatch, *targets)
        assert sorted(r.status_code for r in answers) == [200, 409], [r.text[:200] for r in answers]
        [won] = [r for r in answers if r.status_code == 200]
        _lost(next(r for r in answers if r.status_code == 409))
        assert _state(i + 2)[0] == won.json()["status"]
        assert len(_dump()["audit_logs"]) == audit + 1


def test_simultaneous_publications_of_a_broken_assembly_are_both_refused(client, monkeypatch) -> None:
    assert _revise(client, 99).status_code == 201
    _asm_status(client, "in_review", "approved")
    before = _dump()
    for r in _at_once(client, monkeypatch, "published", "published"):
        _is_broken(r)
    assert _dump() == before
    assert _revise(client, 1).status_code == 201
    _asm_status(client, "in_review", "approved", "published")
    assert _state(3) == ("published", ["draft", "approved", "published"])
