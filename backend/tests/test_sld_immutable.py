"""SLD-IMMUTABLE: occurrence edits must not change an immutable assembly revision, and the shared geometry
cache may only show committed results, in the order they were committed.

Runs on SQLite; with OPENSOLID_TEST_PG_URL (an admin URL of a disposable server) also on PostgreSQL.
"""
# ruff: noqa: F811

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from copy import deepcopy
from threading import Event
from typing import Any

import pytest
from sqlalchemy import event, text
from test_sld_rebind import (  # noqa: F401
    ADMIN,
    EDITOR,
    PART,
    PATHS,
    _get,
    _rebind,
    _refused,
    _status,
    _wait_until_blocked,
    body,
    client,
)

from app import main as app_main
from app.db import session as db_sess
from app.services.seed_service import make_s01_feature_dicts

ASM = "asm_plates_01"
OCC = f"/v1/assemblies/{ASM}/occurrences"
READER = {**EDITOR, "X-User-Id": "usr_r", "X-User-Role": "reader"}
STRANGER = {**EDITOR, "X-Org-Id": "org_beta"}


def _add(c: Any, headers: dict[str, str] = EDITOR) -> Any:
    return c.post(OCC, json={"partId": PART, "partRev": 1, "occurrenceId": "occ_new"}, headers=headers)


def _update(c: Any, headers: dict[str, str] = EDITOR) -> Any:
    return c.patch(f"{OCC}/occ_2", json={"partRev": 1, "name": "changed", "visible": False}, headers=headers)


both_edits = pytest.mark.parametrize("edit", [_add, _update], ids=["add", "update"])


def _asm_status(c: Any, *path: str) -> None:
    for target in path:
        r = c.post(f"/v1/artifacts/{ASM}/status", json={"targetStatus": target, "reason": "qa"}, headers=ADMIN)
        assert r.status_code == 200, r.text


def _dump() -> dict[str, list[dict[str, Any]]]:
    """The whole database, so that no stray record of a refused request goes unnoticed. The one record that belongs
    to a refusal is the `denied` line of the audit log (SLD-AUDIT-DENIED)."""
    with db_sess.engine.connect() as conn:
        return {
            t.name: sorted((dict(r) for r in conn.execute(t.select()).mappings() if r.get("outcome") != "denied"), key=repr)
            for t in db_sess.Base.metadata.sorted_tables
        }


def _asm(state: dict[str, list[dict[str, Any]]]) -> tuple[dict[str, Any], dict[str, Any]]:
    [art] = [r for r in state["artifacts"] if r["artifact_id"] == ASM]
    [rev] = [r for r in state["revisions"] if r["artifact_id"] == ASM]
    return art, rev


def _edited(edit: Callable[..., Any], before: dict[str, Any], after: dict[str, Any]) -> None:
    """`after` holds this one edit and nothing else."""
    want = deepcopy(_asm(before)[1]["snapshot"]["occurrences"])
    got = _asm(after)[1]["snapshot"]["occurrences"]
    if edit is _add:
        assert got[:-1] == want and (got[-1]["occurrenceId"], got[-1]["partId"]) == ("occ_new", PART)
    else:
        next(o for o in want if o["occurrenceId"] == "occ_2").update(name="changed", visible=False)
        assert got == want
    assert _asm(after)[0]["snapshot_version"] == _asm(before)[0]["snapshot_version"] + 1


# ---------------- Occurrences ----------------
@both_edits
@pytest.mark.parametrize("path", PATHS, ids=lambda p: p[-1])
@pytest.mark.parametrize("step", ["_load_part_revision_or_404", "claim_snapshot_write"])
def test_status_committed_during_an_occurrence_edit_wins(client, monkeypatch, step, path, edit) -> None:
    real, seen = getattr(app_main, step), {}

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(app_main, step, real)
        _asm_status(client, *path)
        seen.update(_dump())
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, step, interleaved)
    r = edit(client)
    assert seen, "the interleaving did not happen"
    assert _dump() == seen
    _refused(r)
    _refused(edit(client))
    assert _dump() == seen


@both_edits
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
def test_occurrence_edit_waits_for_a_status_change_in_flight(client, monkeypatch, outcome, edit) -> None:
    before, claiming, real = _dump(), Event(), app_main.claim_snapshot_write

    def claim(*args: Any, **kwargs: Any) -> Any:
        claiming.set()
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "claim_snapshot_write", claim)
    with ThreadPoolExecutor(1) as pool, db_sess.engine.connect() as conn:
        # Same statements and order as transition_revision_status
        conn.execute(text(f"UPDATE artifacts SET status='in_review' WHERE artifact_id='{ASM}'"))
        conn.execute(text(f"UPDATE revisions SET status='in_review' WHERE artifact_id='{ASM}' AND rev=1"))
        fut = pool.submit(edit, client)
        try:
            assert claiming.wait(30)
            _wait_until_blocked(fut)
        finally:
            getattr(conn, outcome)()
        r = fut.result(30)
    after = _dump()
    if outcome == "commit":
        _refused(r)
        for row in _asm(before):
            row["status"] = "in_review"
        assert after == before
    else:
        assert r.status_code == (201 if edit is _add else 200), r.text[:300]
        assert [row["status"] for row in _asm(after)] == ["draft", "draft"]
        _edited(edit, before, after)


@both_edits
def test_status_change_waits_for_a_claimed_occurrence_edit(client, monkeypatch, edit) -> None:
    before, real, pool, futs = _dump(), app_main.claim_snapshot_write, ThreadPoolExecutor(1), []

    def claim(*args: Any, **kwargs: Any) -> Any:
        res = real(*args, **kwargs)
        futs.append(pool.submit(_asm_status, client, "in_review"))
        _wait_until_blocked(futs[0])
        return res

    monkeypatch.setattr(app_main, "claim_snapshot_write", claim)
    with pool:
        r = edit(client)
        assert r.status_code == (201 if edit is _add else 200), r.text[:300]
        futs[0].result(30)
    monkeypatch.setattr(app_main, "claim_snapshot_write", real)
    after = _dump()
    assert [row["status"] for row in _asm(after)] == ["in_review", "in_review"]
    _edited(edit, before, after)
    _refused(edit(client))
    assert _dump() == after


@both_edits
def test_ordinary_occurrence_edits_and_access_rules(client, monkeypatch, edit) -> None:
    before = _dump()
    assert [edit(client, h).status_code for h in (READER, STRANGER)] == [403, 404]
    after = _dump()
    assert (after["artifacts"], after["revisions"]) == (before["artifacts"], before["revisions"])

    # A parallel edit that got there first is still reported as such, and only that one is kept
    real = app_main.claim_snapshot_write

    def overtaken(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(app_main, "claim_snapshot_write", real)
        assert client.patch(f"{OCC}/occ_1", json={"name": "first"}, headers=EDITOR).status_code == 200
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "claim_snapshot_write", overtaken)
    r = edit(client)
    assert (r.status_code, r.json()["code"]) == (409, "CONCURRENT_WRITE")
    first = _dump()
    names = [o["name"] for o in _asm(first)[1]["snapshot"]["occurrences"]]
    assert names[0] == "first" and "changed" not in names and len(names) == 4

    # Review and rejection leave the content alone, and the returned draft can be edited again
    _asm_status(client, "in_review")
    _refused(edit(client))
    _asm_status(client, "draft")
    assert edit(client).status_code == (201 if edit is _add else 200)
    _edited(edit, first, _dump())


# ---------------- Geometry cache ----------------
def _features(height: float, *, broken: bool = False) -> list[dict[str, Any]]:
    feats = make_s01_feature_dicts(height=height)
    if broken:
        gone = {"featureId": "f_base", "localKey": "gone", "entityType": "face"}
        feats.append({"featureId": "f_chamfer", "kind": "chamfer", "parentIds": ["f_cut_2"], "unit": "mm",
                      "parameters": {"distance": 1.0, "targetFaceRef": gone}})
    return feats


def _rebuild(c: Any, feats: list[dict[str, Any]], headers: dict[str, str] | None = None, **extra: Any) -> Any:
    return c.post(f"/v1/parts/{PART}/rebuild", json={"features": feats, **extra}, headers={**EDITOR, **(headers or {})})


def _rebuilt(c: Any, height: float, *, broken: bool = False) -> dict[str, Any]:
    r = _rebuild(c, _features(height, broken=broken))
    assert r.status_code == 200 and r.json()["rebuild"]["ok"] is not broken, r.text[:300]
    return r.json()


def _shown(c: Any) -> dict[str, Any]:
    data = _get(c)
    return {k: data[k] for k in ("snapshot", "geometryHash", "metrics", "mesh", "releaseBlocked", "snapshotVersion")}


@pytest.fixture(params=[False, True], ids=["valid", "broken"])
def shown(request, client) -> dict[str, Any]:
    """What the draft shows; a broken one shows its last valid body, which lives in the cache."""
    _rebuilt(client, 10.0)
    if request.param:
        _rebuilt(client, 10.0, broken=True)
    data = _shown(client)
    assert data["metrics"]["volumeMm3"] == pytest.approx(48000.0)
    return data


@pytest.mark.parametrize("broken_edit", [False, True], ids=["valid_edit", "broken_edit"])
@pytest.mark.parametrize("winner", ["status", "write"])
def test_refused_rebuild_does_not_show_through_the_cache(client, shown, monkeypatch, winner, broken_edit) -> None:
    real, seen = app_main.claim_snapshot_write, {}
    key = {"Idempotency-Key": "refused-1"}
    edit = _features(20.0, broken=broken_edit)

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(app_main, "claim_snapshot_write", real)
        if winner == "status":
            _status(client, "in_review")
        else:
            assert _rebuild(client, shown["snapshot"]["features"]).status_code == 200
        seen.update(_dump())
        return real(*args, **kwargs)

    monkeypatch.setattr(app_main, "claim_snapshot_write", interleaved)
    r = _rebuild(client, edit, key)
    assert seen, "the interleaving did not happen"
    now = _dump()
    if winner == "status":
        _refused(r)
        assert now == seen
    else:  # HTTP-01: the edit itself is kept as a conflict record
        assert (r.status_code, r.json()["code"]) == (412, "PRECONDITION_FAILED")
        assert (now["artifacts"], now["revisions"]) == (seen["artifacts"], seen["revisions"])
    after = _shown(client)
    assert after == {**shown, "snapshotVersion": shown["snapshotVersion"] + (winner == "write")}

    if winner == "status":  # the key was not used up by the refusal: it works once, then replays
        _status(client, "draft")
        done = _rebuild(client, edit, key)
        assert done.status_code == 200 and "replayed" not in done.json(), done.text[:300]
        state = _dump()
        again = _rebuild(client, edit, key)
        assert again.json() == {**done.json(), "replayed": True} and _dump() == state


def test_failed_commit_and_preview_do_not_show_through_the_cache(client, shown, monkeypatch) -> None:
    state = _dump()
    for broken in (False, True):
        r = _rebuild(client, _features(20.0, broken=broken), preview=True)
        assert r.status_code == 200 and r.json()["preview"] is True
        assert _shown(client) == shown and _dump() == state

    class CommitFailed(Exception):
        pass

    def fail(_session: Any) -> None:
        raise CommitFailed

    event.listen(db_sess.SessionLocal, "before_commit", fail)
    try:
        with pytest.raises(CommitFailed):
            _rebuild(client, _features(20.0))
    finally:
        event.remove(db_sess.SessionLocal, "before_commit", fail)
    assert _dump() == state and _shown(client) == shown


def test_slow_reader_does_not_replace_a_later_write(client, monkeypatch) -> None:
    real, later = app_main.rebuild_part, {}

    def slow(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(app_main, "rebuild_part", real)
        _rebuilt(client, 20.0)
        later.update(_rebuilt(client, 20.0, broken=True))
        return real(*args, **kwargs)

    app_main._PART_CACHES.clear()
    monkeypatch.setattr(app_main, "rebuild_part", slow)
    assert _get(client)["metrics"]["volumeMm3"] == pytest.approx(48000.0)  # what it read is still consistent
    assert later["metrics"]["volumeMm3"] == pytest.approx(96000.0)
    now = _get(client)
    assert (now["metrics"], now["geometryHash"]) == (later["metrics"], later["geometryHash"])


@pytest.mark.parametrize("first", ["rebuild", "rebind"])
def test_cache_follows_the_commit_order(client, body, first) -> None:
    """A later write arrives after the first one is committed, but before its request has finished."""
    pool, futs = ThreadPoolExecutor(1), []

    def later() -> dict[str, Any]:
        _rebuilt(client, 20.0)
        return _rebuilt(client, 20.0, broken=True)

    def after_commit(_session: Any) -> None:
        if not futs:
            futs.append(pool.submit(later))
            wait_futures(futs, timeout=1.5)

    event.listen(db_sess.SessionLocal, "after_commit", after_commit)
    try:
        with pool:
            r = _rebuild(client, _features(10.0)) if first == "rebuild" else _rebind(client, body)
            assert r.status_code == 200, r.text[:300]
            last: Future[dict[str, Any]] = futs[0]
            res = last.result(30)
    finally:
        event.remove(db_sess.SessionLocal, "after_commit", after_commit)
    now = _get(client)
    assert res["metrics"]["volumeMm3"] == pytest.approx(96000.0)
    assert (now["metrics"], now["geometryHash"]) == (res["metrics"], res["geometryHash"])
    assert now["snapshotVersion"] == res["snapshotVersion"]


def test_ordinary_rebuilds_still_use_the_cache(client) -> None:
    ver = _get(client)["snapshotVersion"]
    assert not _get(client)["rebuild"]["recomputedFeatureIds"]
    done = _rebuilt(client, 20.0)
    now = _get(client)
    assert not now["rebuild"]["recomputedFeatureIds"]
    assert (now["metrics"], now["geometryHash"], now["mesh"]) == (done["metrics"], done["geometryHash"], done["mesh"])
    assert now["snapshotVersion"] == done["snapshotVersion"] == ver + 1
    assert len(app_main._PART_CACHES) == 1
