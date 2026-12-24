"""SLD-CONFLICT: ownership, access rights, stale comparisons, races and retries of conflict resolution."""

from __future__ import annotations

import copy
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient

PART = "part_plate_01"
ART = f"/v1/artifacts/{PART}"
REBUILD = f"/v1/parts/{PART}/rebuild"


def _h(user: str = "usr_a", role: str = "editor", org: str = "org_alpha", **extra: str) -> dict[str, str]:
    return {"X-Org-Id": org, "X-User-Id": user, "X-User-Role": role, **extra}


def _state(c: TestClient) -> dict[str, Any]:
    return c.get(ART, headers=_h("usr_view", "admin")).json()


def _model(snapshot: dict[str, Any], height: float) -> dict[str, Any]:
    s = copy.deepcopy(snapshot)
    s["features"][0]["parameters"]["distance"] = height
    return s


def _height(snapshot: dict[str, Any]) -> float:
    return snapshot["features"][0]["parameters"]["distance"]


def _rebuild(c: TestClient, base: dict[str, Any], height: float, key: str, **who: str):
    return c.post(
        REBUILD,
        json={"features": _model(base["snapshot"], height)["features"]},
        headers={
            **_h(**who),
            "If-Match": f'"{base["currentRev"]}"',
            "X-Snapshot-Version": str(base["snapshotVersion"]),
            "Idempotency-Key": key,
        },
    )


def _open_conflict(c: TestClient) -> tuple[str, dict[str, Any]]:
    """B saves 13 mm, A's 14 mm based on the older snapshot is refused."""
    base = _state(c)
    assert _rebuild(c, base, 13, "b13", user="usr_b").status_code == 200
    refused = _rebuild(c, base, 14, "a14")
    assert refused.status_code == 412, refused.text
    return refused.json()["diagnostics"]["conflictId"], base


def _merge(c: TestClient, cid: str, snapshot: dict[str, Any], seen: dict[str, Any], key: str = "", **who: str):
    headers = {
        **_h(**who),
        "If-Match": f'"{seen["serverRev"]}"',
        "X-Snapshot-Version": str(seen["serverSnapshotVersion"]),
    }
    if key:
        headers["Idempotency-Key"] = key
    return c.post(
        f"/v1/conflicts/{cid}/resolve",
        json={"action": "manual_merge", "mergedSnapshot": snapshot},
        headers=headers,
    )


def _mine(c: TestClient, cid: str, **who: str) -> dict[str, Any]:
    return next(x for x in c.get("/v1/conflicts", headers=_h(**who)).json() if x["conflictId"] == cid)


def _count(tmp: Path, sql: str, *args: Any) -> int:
    with sqlite3.connect(tmp / "test_opensolid.db") as conn:
        return conn.execute(sql, args).fetchone()[0]


def _revisions(tmp: Path, artifact_id: str = PART) -> int:
    return _count(tmp, "SELECT COUNT(*) FROM revisions WHERE artifact_id=?", artifact_id)


def test_conflict_keeps_both_versions_and_is_bound_to_author_project_and_document(client_ctx) -> None:
    c, _ = client_ctx
    cid, base = _open_conflict(c)
    rec = _mine(c, cid)
    assert (rec["authorId"], rec["projectId"], rec["artifactId"]) == ("usr_a", base["projectId"], PART)
    assert _height(rec["localSnapshot"]) == 14
    assert _height(rec["serverSnapshot"]) == 13
    assert (rec["serverRev"], rec["serverSnapshotVersion"]) == (1, 2)
    assert rec["comparisonStale"] is False
    # Rebuild overwrites a revision in place: the original 10 mm is gone and must not be faked
    assert rec["baseSnapshot"] == {}
    assert _height(_state(c)["snapshot"]) == 13


def test_sketches_of_the_refused_edit_are_not_replaced_by_server_sketches(client_ctx) -> None:
    c, _ = client_ctx
    base = _state(c)
    assert _rebuild(c, base, 13, "b13", user="usr_b").status_code == 200
    r = c.post(
        REBUILD,
        json={
            "features": _model(base["snapshot"], 14)["features"],
            "sketches": {"sk_mine": {"id": "sk_mine"}},
            "expectedRev": 1,
            "expectedSnapshotVersion": 1,
        },
        headers=_h(),
    )
    assert r.status_code == 412
    assert _mine(c, r.json()["diagnostics"]["conflictId"])["localSnapshot"]["sketches"] == {"sk_mine": {"id": "sk_mine"}}


def test_conflict_is_hidden_from_other_users_and_foreign_organization(client_ctx) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    merged = _model(base["snapshot"], 14)
    seen = _mine(c, cid)
    for who in (
        {"user": "usr_b", "role": "editor"},
        {"user": "usr_admin2", "role": "admin"},
        {"user": "usr_a", "role": "editor", "org": "org_beta"},
    ):
        listed = c.get("/v1/conflicts", headers=_h(**who))
        assert listed.status_code == 200 and listed.json() == []
        assert _merge(c, cid, merged, seen, **who).status_code == 404
        assert c.post(f"/v1/conflicts/{cid}/refresh", headers=_h(**who)).status_code == 404
        assert c.post(f"/v1/conflicts/{cid}/resolve", json={"action": "save_copy"}, headers=_h(**who)).status_code == 404
    assert _mine(c, cid)["status"] == "open"
    assert _revisions(tmp) == 1


def test_current_membership_decides_not_the_role_at_the_time_of_the_edit(client_ctx) -> None:
    c, _ = client_ctx
    admin = _h("usr_admin", "admin")
    grant = lambda role: c.post("/v1/memberships", json={"userId": "usr_a", "role": role}, headers=admin)  # noqa: E731
    assert grant("editor").status_code == 201
    cid, base = _open_conflict(c)
    seen, merged = _mine(c, cid), _model(base["snapshot"], 14)

    # Drafts closed to the author: neither the content nor any action (client headers still say "editor")
    assert grant("reader").status_code == 201
    assert c.get(ART, headers=_h()).status_code == 403
    assert c.get("/v1/conflicts", headers=_h()).json() == []
    assert _merge(c, cid, merged, seen).status_code == 403
    assert c.post(f"/v1/conflicts/{cid}/refresh", headers=_h()).status_code == 403
    assert c.post(ART + "/conflicts", json={"features": merged["features"]}, headers=_h()).status_code == 403

    # May read drafts, may not change them
    assert grant("commenter").status_code == 201
    assert _height(_mine(c, cid)["localSnapshot"]) == 14
    assert _merge(c, cid, merged, seen).status_code == 403
    assert c.post(f"/v1/conflicts/{cid}/resolve", json={"action": "save_copy"}, headers=_h()).status_code == 403

    # Rights returned: the edit is still there
    assert grant("editor").status_code == 201
    assert _merge(c, cid, merged, seen).status_code == 200


def test_rights_in_server_mode_come_from_the_signed_session(client_ctx, monkeypatch) -> None:
    c, _ = client_ctx
    admin = _h("usr_admin", "admin")
    for user, role in (("usr_a", "editor"), ("usr_b", "editor"), ("usr_r", "reader")):
        assert c.post("/v1/memberships", json={"userId": user, "role": role}, headers=admin).status_code == 201
    cid, _base = _open_conflict(c)
    from app.core.security import make_signed_session_token

    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", "synthetic-test-secret-0001")

    def as_user(user: str, role: str) -> dict[str, str]:
        # Forged identity headers must not matter next to a session of another user
        return {"X-Session-Token": make_signed_session_token("org_alpha", user, role), **_h("usr_a", "admin")}

    assert c.get("/v1/conflicts", headers=_h()).status_code == 401
    assert c.get("/v1/conflicts", headers=as_user("usr_b", "editor")).json() == []
    assert c.get("/v1/conflicts", headers=as_user("usr_r", "reader")).json() == []
    body = {"action": "save_copy"}
    assert c.post(f"/v1/conflicts/{cid}/resolve", json=body, headers=as_user("usr_r", "reader")).status_code == 403
    assert c.post(f"/v1/conflicts/{cid}/resolve", json=body, headers=as_user("usr_b", "editor")).status_code == 404
    assert c.post(f"/v1/conflicts/{cid}/resolve", json=body, headers=as_user("usr_a", "editor")).status_code == 200


def test_new_revision_requires_new_comparison(client_ctx) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    seen = _mine(c, cid)
    r = c.post(ART + "/revisions", json={"snapshot": _model(base["snapshot"], 15)}, headers=_h("usr_b", **{"If-Match": '"1"'}))
    assert r.status_code == 201
    before = _state(c)
    for headers in ({"If-Match": '"1"'}, {"If-Match": '"2"'}, {}):
        r = c.post(
            f"/v1/conflicts/{cid}/resolve",
            json={"action": "manual_merge", "mergedSnapshot": _model(base["snapshot"], 14)},
            headers={**_h(), **headers},
        )
        assert r.status_code == 412 and r.json()["code"] == "CONFLICT_STALE"
    assert _merge(c, cid, _model(base["snapshot"], 14), seen).status_code == 412
    after = _state(c)
    assert (after["currentRev"], after["snapshotVersion"], after["snapshot"]) == (
        before["currentRev"], before["snapshotVersion"], before["snapshot"],
    )
    assert _mine(c, cid)["comparisonStale"] is True

    fresh = c.post(f"/v1/conflicts/{cid}/refresh", headers=_h()).json()
    assert fresh["comparisonStale"] is False
    assert (_height(fresh["localSnapshot"]), _height(fresh["serverSnapshot"])) == (14, 15)
    assert _merge(c, cid, _model(base["snapshot"], 14), fresh).status_code == 200
    assert _revisions(tmp) == 3
    assert _height(_state(c)["snapshot"]) == 14


@pytest.mark.parametrize("send_version", [True, False])
def test_new_snapshot_version_of_the_same_revision_requires_new_comparison(client_ctx, send_version: bool) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    seen = _mine(c, cid)
    assert _rebuild(c, _state(c), 17, "b17", user="usr_b").status_code == 200
    assert _state(c)["currentRev"] == seen["serverRev"]
    headers = {**_h(), "If-Match": f'"{seen["serverRev"]}"'}
    if send_version:
        headers["X-Snapshot-Version"] = str(seen["serverSnapshotVersion"])
    r = c.post(
        f"/v1/conflicts/{cid}/resolve",
        json={"action": "manual_merge", "mergedSnapshot": _model(base["snapshot"], 14)},
        headers=headers,
    )
    assert r.status_code == 412 and r.json()["code"] == "CONFLICT_STALE"
    assert _height(_state(c)["snapshot"]) == 17 and _revisions(tmp) == 1

    fresh = c.post(f"/v1/conflicts/{cid}/refresh", headers=_h()).json()
    assert _height(fresh["serverSnapshot"]) == 17 and _height(fresh["localSnapshot"]) == 14
    # A window still showing the previous comparison is refused as well
    assert _merge(c, cid, _model(base["snapshot"], 14), seen).status_code == 412
    assert _merge(c, cid, _model(base["snapshot"], 14), fresh).status_code == 200


def test_overlapping_refreshes_never_label_an_old_snapshot_with_a_newer_version(client_ctx) -> None:
    from app.core.security import Principal
    from app.db import session as db_sess
    from app.db.models import Revision
    from app.services.revision_service import load_conflict_for_edit, refresh_conflict

    c, _ = client_ctx
    cid, _base = _open_conflict(c)
    me = Principal("org_alpha", "usr_a", "editor", True, False, "trc-test")
    with db_sess.SessionLocal() as slow:
        cfl, _ctx, art = load_conflict_for_edit(slow, me, cid)
        read_early = slow.query(Revision).filter_by(artifact_id=PART, rev=1).one()
        assert _height(read_early.snapshot) == 13
        slow.commit()
        assert _rebuild(c, _state(c), 17, "b17", user="usr_b").status_code == 200
        assert _height(c.post(f"/v1/conflicts/{cid}/refresh", headers=_h()).json()["serverSnapshot"]) == 17
        refresh_conflict(slow, me, cfl, art)
        slow.commit()
    rec = _mine(c, cid)
    # The slow request finished last with 13 mm: the record must say that this is not the current state
    assert _height(rec["serverSnapshot"]) == 13 and rec["comparisonStale"] is True


def test_every_in_place_edit_moves_the_snapshot_version(client_ctx) -> None:
    c, _ = client_ctx
    asm = "/v1/artifacts/asm_plates_01"
    v0 = c.get(asm, headers=_h()).json()["snapshotVersion"]
    occ = c.post("/v1/assemblies/asm_plates_01/occurrences", json={"partId": PART, "partRev": 1}, headers=_h())
    assert occ.status_code == 201
    r = c.patch(
        f"/v1/assemblies/asm_plates_01/occurrences/{occ.json()['occurrenceId']}", json={"visible": False}, headers=_h()
    )
    assert r.status_code == 200
    assert c.get(asm, headers=_h()).json()["snapshotVersion"] == v0 + 2


def test_save_with_outdated_snapshot_version_is_refused(client_ctx) -> None:
    c, tmp = client_ctx
    base = _state(c)
    assert _rebuild(c, base, 13, "b13", user="usr_b").status_code == 200
    r = c.post(
        ART + "/revisions",
        json={"snapshot": base["snapshot"]},
        headers=_h(**{"If-Match": '"1"', "X-Snapshot-Version": "1"}),
    )
    assert r.status_code == 412
    assert _height(_state(c)["snapshot"]) == 13 and _revisions(tmp) == 1


def _race(calls: list) -> list:
    gate = Barrier(len(calls))

    def run(fn):
        gate.wait()
        return fn()

    with ThreadPoolExecutor(len(calls)) as pool:
        return [f.result() for f in [pool.submit(run, fn) for fn in calls]]


def test_parallel_merges_of_one_conflict_create_one_revision(client_ctx) -> None:
    c, tmp = client_ctx
    for i in range(5):
        base = _state(c)
        assert _rebuild(c, base, 13 + i * 0.1, f"b{i}", user="usr_b").status_code == 200
        r = _rebuild(c, base, 14, f"a{i}")
        cid = r.json()["diagnostics"]["conflictId"]
        seen, n = _mine(c, cid), _revisions(tmp)
        out = _race([lambda v=v: _merge(c, cid, _model(base["snapshot"], v), seen) for v in (20 + i, 40 + i, 60 + i)])
        codes = sorted(r.status_code for r in out)
        assert codes[0] == 200 and all(x in (409, 412) for x in codes[1:]), [r.text[:200] for r in out]
        assert all(r.headers["content-type"].startswith("application/") and r.json() for r in out)
        assert _revisions(tmp) == n + 1
        winner = next(r for r in out if r.status_code == 200).json()
        assert winner["rev"] == _state(c)["currentRev"] == n + 1
        assert _count(tmp, "SELECT COUNT(*) FROM outbox_events WHERE operation_key=?", f"merge-{cid}") == 1


def test_parallel_merge_and_ordinary_write_keep_both_results_reachable(client_ctx) -> None:
    c, tmp = client_ctx
    for i in range(5):
        cid, base = (_open_conflict(c) if i == 0 else (None, _state(c)))
        if cid is None:
            assert _rebuild(c, base, 13, f"b13-{i}", user="usr_b").status_code == 200
            cid = _rebuild(c, base, 14, f"a14-{i}").json()["diagnostics"]["conflictId"]
        seen, cur = _mine(c, cid), _state(c)
        merge, write = _race(
            [
                lambda: _merge(c, cid, _model(base["snapshot"], 14), seen),
                lambda: _rebuild(c, cur, 17, f"race-{i}", user="usr_b"),
            ]
        )
        assert sorted((merge.status_code, write.status_code)) == [200, 412], (merge.text[:300], write.text[:300])
        assert _height(_state(c)["snapshot"]) == (14 if merge.status_code == 200 else 17)
        assert _mine(c, cid)["status"] == ("resolved_merge" if merge.status_code == 200 else "open")
        if write.status_code == 412:
            lost = _mine(c, write.json()["diagnostics"]["conflictId"], user="usr_b")
            assert _height(lost["localSnapshot"]) == 17


def test_parallel_copies_create_one_artifact(client_ctx) -> None:
    c, tmp = client_ctx
    cid, _ = _open_conflict(c)
    n = _count(tmp, "SELECT COUNT(*) FROM artifacts")
    call = lambda: c.post(f"/v1/conflicts/{cid}/resolve", json={"action": "save_copy"}, headers=_h())  # noqa: E731
    assert sorted(r.status_code for r in _race([call, call, call])) == [200, 409, 409]
    assert _count(tmp, "SELECT COUNT(*) FROM artifacts") == n + 1


def test_parallel_new_revisions_never_fail_with_500(client_ctx) -> None:
    c, tmp = client_ctx
    for i in range(4):
        cur = _state(c)
        n = _revisions(tmp)
        out = _race(
            [
                lambda v=v: c.post(
                    ART + "/revisions",
                    json={"snapshot": _model(cur["snapshot"], v)},
                    headers=_h(**{"If-Match": f'"{cur["currentRev"]}"', "Idempotency-Key": f"rev-{i}-{v}"}),
                )
                for v in (21, 22)
            ]
        )
        assert sorted(r.status_code for r in out) == [201, 412], [r.text[:200] for r in out]
        assert _revisions(tmp) == n + 1


def test_retry_with_same_key_replays_and_without_key_is_refused(client_ctx) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    seen, merged = _mine(c, cid), _model(base["snapshot"], 14)
    first = _merge(c, cid, merged, seen, key="res-1")
    again = _merge(c, cid, merged, seen, key="res-1")
    assert first.status_code == again.status_code == 200
    assert again.json()["replayed"] is True and again.json()["rev"] == first.json()["rev"]
    assert _merge(c, cid, _model(base["snapshot"], 15), seen, key="res-1").json()["code"] == "OP_MISMATCH"
    late = _merge(c, cid, merged, seen)
    assert late.status_code == 409 and late.json()["code"] == "CONFLICT_ALREADY_RESOLVED"
    assert late.json()["diagnostics"]["status"] == "resolved_merge"
    # The replay is not a way around the access check
    assert _merge(c, cid, merged, seen, key="res-1", user="usr_b").status_code == 404
    assert _revisions(tmp) == 2


def test_parallel_retries_with_same_key_all_get_the_same_result(client_ctx) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    seen, merged = _mine(c, cid), _model(base["snapshot"], 14)
    out = _race([lambda: _merge(c, cid, merged, seen, key="res-p")] * 3)
    assert [r.status_code for r in out] == [200] * 3, [r.text[:200] for r in out]
    assert {r.json()["rev"] for r in out} == {2} and _revisions(tmp) == 2

    cur = _state(c)
    out = _race([lambda: _rebuild(c, cur, 18, "same-edit")] * 3)
    assert [r.status_code for r in out] == [200] * 3, [r.text[:200] for r in out]
    assert _state(c)["snapshotVersion"] == cur["snapshotVersion"] + 1


def test_repeated_stale_edit_does_not_pile_up_conflicts(client_ctx) -> None:
    c, _ = client_ctx
    cid, base = _open_conflict(c)
    for key in ("a14", "a14", "a14-new-key"):
        assert _rebuild(c, base, 14, key).json()["diagnostics"]["conflictId"] == cid
    assert _rebuild(c, base, 16, "a16").json()["diagnostics"]["conflictId"] != cid
    assert len(c.get("/v1/conflicts", headers=_h()).json()) == 2


def test_failed_geometry_keeps_conflict_open(client_ctx) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    seen = _mine(c, cid)
    for bad in (_model(base["snapshot"], -5), {"features": [{"kind": "extrude"}]}, {"features": ["x"]}, []):
        r = _merge(c, cid, bad, seen)
        assert r.status_code == 422, r.text
    assert _mine(c, cid)["status"] == "open" and _revisions(tmp) == 1


def test_edit_refused_with_409_can_be_compared_and_merged(client_ctx) -> None:
    c, tmp = client_ctx
    base = _state(c)
    assert c.post(ART + "/status", json={"targetStatus": "in_review"}, headers=_h("usr_b")).status_code == 200
    r = _rebuild(c, base, 14, "a14")
    assert r.status_code == 409 and r.json()["code"] == "REVISION_IMMUTABLE"
    payload = {"features": _model(base["snapshot"], 14)["features"], "baseRev": 1, "baseSnapshotVersion": 1}
    opened = c.post(ART + "/conflicts", json=payload, headers=_h())
    assert opened.status_code == 201, opened.text
    cfl = opened.json()
    assert (_height(cfl["baseSnapshot"]), _height(cfl["localSnapshot"]), _height(cfl["serverSnapshot"])) == (10, 14, 10)
    assert c.post(ART + "/conflicts", json=payload, headers=_h()).json()["conflictId"] == cfl["conflictId"]
    assert _revisions(tmp) == 1 and _state(c)["status"] == "in_review"
    assert _merge(c, cfl["conflictId"], cfl["localSnapshot"], cfl).status_code == 200
    with sqlite3.connect(tmp / "test_opensolid.db") as conn:
        rows = conn.execute("SELECT rev, status FROM revisions WHERE artifact_id=? ORDER BY rev", (PART,)).fetchall()
    assert rows == [(1, "in_review"), (2, "draft")]


def test_conflict_from_rc3_without_author_is_open_to_admin_only(client_ctx) -> None:
    c, tmp = client_ctx
    cid, base = _open_conflict(c)
    with sqlite3.connect(tmp / "test_opensolid.db") as conn:
        conn.execute("DELETE FROM conflict_contexts")
    assert c.get("/v1/conflicts", headers=_h()).json() == []
    admin = {"user": "usr_admin", "role": "admin"}
    rec = _mine(c, cid, **admin)
    assert rec["authorId"] is None and rec["comparisonStale"] is True
    r = c.post(
        f"/v1/conflicts/{cid}/resolve",
        json={"action": "manual_merge", "mergedSnapshot": _model(base["snapshot"], 14)},
        headers={**_h(**admin), "If-Match": '"1"'},
    )
    assert r.status_code == 412
    fresh = c.post(f"/v1/conflicts/{cid}/refresh", headers=_h(**admin)).json()
    assert _height(fresh["localSnapshot"]) == 14 and fresh["authorId"] == "usr_admin"
    assert _merge(c, cid, _model(base["snapshot"], 14), fresh, **admin).status_code == 200


@pytest.mark.parametrize(
    "headers", [{"If-Match": '"abc"'}, {"If-Match": '"1"', "X-Snapshot-Version": "x"}]
)
def test_malformed_preconditions_are_422(client_ctx, headers: dict[str, str]) -> None:
    c, _ = client_ctx
    cid, base = _open_conflict(c)
    r = c.post(
        f"/v1/conflicts/{cid}/resolve",
        json={"action": "manual_merge", "mergedSnapshot": base["snapshot"]},
        headers={**_h(), **headers},
    )
    assert r.status_code == 422
