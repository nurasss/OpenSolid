"""SLD-REPLAY (HTTP-01D): a retried rebuild is replayed even after its revision became immutable."""

from __future__ import annotations

import copy
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app.core.security import make_signed_session_token

PART = "part_plate_01"
ART = f"/v1/artifacts/{PART}"
REBUILD = f"/v1/parts/{PART}/rebuild"
KEY = "k-replay"
ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}


def _h(user: str = "usr_a", role: str = "editor", org: str = "org_alpha") -> dict[str, str]:
    return {"X-Org-Id": org, "X-User-Id": user, "X-User-Role": role}


def _body(c: TestClient, height: float) -> dict[str, Any]:
    """Same shape as HTTP-01D: explicit features plus the expected base in the body."""
    a = c.get(ART, headers=ADMIN).json()
    feats = copy.deepcopy(a["snapshot"]["features"])
    feats[0]["parameters"]["distance"] = height
    return {"features": feats, "expectedRev": a["currentRev"], "expectedSnapshotVersion": a["snapshotVersion"]}


def _post(c: TestClient, body: dict[str, Any], key: str | None = KEY, headers: dict[str, str] | None = None):
    h = dict(headers or _h())
    if key:
        h["Idempotency-Key"] = key
    return c.post(REBUILD, json=body, headers=h)


def _status(c: TestClient, target: str) -> None:
    r = c.post(ART + "/status", json={"targetStatus": target, "reason": "qa"}, headers=ADMIN)
    assert r.status_code == 200, r.text


def _db(tmp: Path) -> dict[str, Any]:
    """Everything a rebuild may touch, read past the application."""
    with sqlite3.connect(tmp / "test_opensolid.db") as conn:
        def q(sql: str) -> list[Any]:
            return conn.execute(sql).fetchall()

        return {
            "artifact": q(f"SELECT * FROM artifacts WHERE artifact_id='{PART}'"),
            "revisions": q(f"SELECT * FROM revisions WHERE artifact_id='{PART}' ORDER BY rev"),
            "rebuild_audit": q("SELECT COUNT(*) FROM audit_logs WHERE action='part.rebuild'")[0][0],
            "keys": q("SELECT scope, idempotency_key, fingerprint FROM idempotency_records ORDER BY id"),
            "conflicts": q("SELECT COUNT(*) FROM conflicts")[0][0],
        }


def _replayed(r: Any, original: dict[str, Any]) -> None:
    assert r.status_code == 200, r.text
    assert r.json() == {**original, "replayed": True}


@pytest.mark.parametrize(
    "path", [["in_review"], ["in_review", "approved"], ["in_review", "approved", "published"],
             ["in_review", "approved", "published", "archived"]], ids=lambda p: p[-1],
)
def test_retry_after_lost_response_is_replayed_in_every_immutable_status(client_ctx, path: list[str]) -> None:
    c, tmp = client_ctx
    start, body = _db(tmp), _body(c, 14)
    first = _post(c, body)  # committed on the server; the client is assumed to have lost this response
    assert first.status_code == 200 and "replayed" not in first.json()
    for target in path:
        _status(c, target)
    before = _db(tmp)
    assert before["rebuild_audit"] == start["rebuild_audit"] + 1
    for _ in range(3):
        _replayed(_post(c, body), first.json())
    assert _db(tmp) == before


def test_retry_is_replayed_after_a_newer_revision_was_sent_to_review(client_ctx) -> None:
    c, tmp = client_ctx
    body = _body(c, 14)
    first = _post(c, body).json()
    _status(c, "in_review")
    snap = c.get(ART, headers=ADMIN).json()["snapshot"]
    snap["features"][0]["parameters"]["distance"] = 21
    r = c.post(ART + "/revisions", json={"snapshot": snap}, headers={**_h("usr_b"), "If-Match": '"1"'})
    assert r.status_code == 201, r.text
    _status(c, "in_review")
    before = _db(tmp)
    _replayed(_post(c, body), first)
    assert _db(tmp) == before


def test_retry_without_features_is_equivalent_to_itself(client_ctx) -> None:
    """The omitted field must not be fingerprinted as whatever the server stores at that moment."""
    c, tmp = client_ctx
    with sqlite3.connect(tmp / "test_opensolid.db") as conn:  # features as an API client may have saved them
        snap = json.loads(conn.execute("SELECT snapshot FROM revisions WHERE artifact_id=?", (PART,)).fetchone()[0])
        for f in snap["features"]:
            f.pop("diagnostics", None)
        conn.execute("UPDATE revisions SET snapshot=? WHERE artifact_id=?", (json.dumps(snap), PART))
    body = {"expectedRev": 1, "expectedSnapshotVersion": 1}
    first = _post(c, body)
    assert first.status_code == 200, first.text
    _status(c, "in_review")
    before = _db(tmp)
    _replayed(_post(c, body), first.json())
    r = _post(c, _body(c, 33))
    assert (r.status_code, r.json()["code"]) == (409, "OP_MISMATCH")
    assert _db(tmp) == before


def test_new_operations_never_touch_an_immutable_revision(client_ctx) -> None:
    c, tmp = client_ctx
    body = _body(c, 14)
    assert _post(c, body).status_code == 200
    _status(c, "in_review")
    before = _db(tmp)
    fresh = _body(c, 15)
    for key, payload in (("k-new", fresh), (None, fresh), ("k-new", body), (None, body)):
        r = _post(c, payload, key)
        assert (r.status_code, r.json()["code"]) == (409, "REVISION_IMMUTABLE"), r.text
    # The key of another part's operation is not a pass for this one
    r = c.post("/v1/parts/part_plate_02/rebuild", json={}, headers={**_h(), "Idempotency-Key": "k-02"})
    assert r.status_code == 200, r.text
    assert _post(c, fresh, "k-02").json()["code"] == "REVISION_IMMUTABLE"
    after = _db(tmp)
    assert (after["artifact"], after["revisions"]) == (before["artifact"], before["revisions"])
    # A refused request does not consume its key: it works once the revision is a draft again
    _status(c, "draft")
    r = _post(c, fresh, "k-new")
    assert r.status_code == 200 and "replayed" not in r.json()


@pytest.mark.parametrize("status", ["draft", "in_review"])
def test_other_payload_with_the_same_key_is_refused(client_ctx, status: str) -> None:
    c, tmp = client_ctx
    body = _body(c, 14)
    assert _post(c, body).status_code == 200
    if status != "draft":
        _status(c, status)
    before = _db(tmp)
    for other in (
        {**body, "features": _body(c, 15)["features"]},
        {**body, "expectedSnapshotVersion": 2},
        {**body, "sketches": {}},
        {k: v for k, v in body.items() if k != "features"},
    ):
        r = _post(c, other)
        assert (r.status_code, r.json()["code"]) == (409, "OP_MISMATCH"), r.text
    assert _db(tmp) == before


def test_unverifiable_key_is_not_replayed(client_ctx) -> None:
    c, tmp = client_ctx
    body = _body(c, 14)
    assert _post(c, body).status_code == 200
    _status(c, "in_review")
    with sqlite3.connect(tmp / "test_opensolid.db") as conn:
        conn.execute("UPDATE idempotency_records SET fingerprint=NULL")
    before = _db(tmp)
    r = _post(c, body)
    assert (r.status_code, r.json()["code"]) == (409, "OP_UNVERIFIED")
    assert _db(tmp) == before


def test_access_is_checked_before_the_stored_result_is_returned(client_ctx, monkeypatch) -> None:
    """Server mode with signed sessions: every refusal wins over a replay that would otherwise succeed."""
    c, tmp = client_ctx
    for user in ("usr_a", "usr_b", "usr_c", "usr_d"):
        r = c.post("/v1/memberships", json={"userId": user, "role": "editor"}, headers=ADMIN)
        assert r.status_code == 201, r.text
    body = _body(c, 14)
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")
    monkeypatch.setenv("OPENSOLID_SESSION_SECRET", "synthetic-test-secret-0001")

    def session(user: str, org: str = "org_alpha") -> dict[str, str]:
        # Forged identity headers next to the session must not matter
        return {**ADMIN, "X-Session-Token": make_signed_session_token(org, user, "editor")}

    sess = {u: session(u) for u in ("usr_a", "usr_b", "usr_c", "usr_d")}
    first = _post(c, body, headers=sess["usr_a"])
    assert first.status_code == 200, first.text
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    _status(c, "in_review")
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "false")

    for s in sess.values():  # all of them could replay until their access is withdrawn
        _replayed(_post(c, body, headers=s), first.json())

    with sqlite3.connect(tmp / "test_opensolid.db") as conn:
        conn.execute("UPDATE memberships SET role='reader' WHERE user_id='usr_a'")
        conn.execute("UPDATE users SET is_active=0 WHERE user_id='usr_c'")
        conn.execute("DELETE FROM memberships WHERE user_id='usr_d'")
        conn.execute(
            "INSERT INTO organizations(org_id,name,created_at) VALUES('org_beta','Beta','2026-01-01 00:00:00')"
        )
        cols = [r[1] for r in conn.execute("PRAGMA table_info(memberships)") if r[1] != "id"]
        sel = ",".join({"org_id": "'org_beta'"}.get(x, x) for x in cols)
        conn.execute(
            f"INSERT INTO memberships({','.join(cols)}) SELECT {sel} FROM memberships WHERE user_id='usr_admin'"
        )
    assert c.post("/v1/auth/logout", headers=sess["usr_b"]).status_code == 200

    before = _db(tmp)
    got = {
        "downgraded": _post(c, body, headers=sess["usr_a"]),
        "logged out": _post(c, body, headers=sess["usr_b"]),
        "disabled": _post(c, body, headers=sess["usr_c"]),
        "removed": _post(c, body, headers=sess["usr_d"]),
        "other org": _post(c, body, headers=session("usr_admin", "org_beta")),
        "no session": _post(c, body, headers=ADMIN),
    }
    assert {k: (r.status_code, r.json()["code"]) for k, r in got.items()} == {
        "downgraded": (403, "FORBIDDEN"),
        "logged out": (403, "SESSION_REVOKED"),
        "disabled": (403, "USER_DISABLED"),
        "removed": (403, "NO_MEMBERSHIP"),
        "other org": (404, "ARTIFACT_NOT_FOUND"),
        "no session": (401, "UNAUTHENTICATED"),
    }
    assert all("rebuild" not in r.json() and "mesh" not in r.json() for r in got.values())
    assert _db(tmp) == before


def _race(calls: list) -> list:
    gate = Barrier(len(calls))

    def run(fn):
        gate.wait()
        return fn()

    with ThreadPoolExecutor(len(calls)) as pool:
        return [f.result() for f in [pool.submit(run, fn) for fn in calls]]


def test_parallel_retries_on_an_immutable_revision_are_all_replayed(client_ctx) -> None:
    c, tmp = client_ctx
    body = _body(c, 14)
    first = _post(c, body).json()
    _status(c, "in_review")
    before = _db(tmp)
    for r in _race([lambda: _post(c, body)] * 6):
        _replayed(r, first)
    assert _db(tmp) == before


def test_parallel_copies_and_a_status_change_have_one_effect(client_ctx) -> None:
    c, tmp = client_ctx
    for i in range(8):
        before, body, key = _db(tmp), _body(c, 14 + i), f"race-{i}"
        *copies, moved = _race(
            [lambda b=body, k=key: _post(c, b, k)] * 3
            + [lambda: c.post(ART + "/status", json={"targetStatus": "in_review"}, headers=ADMIN)]
        )
        assert moved.status_code == 200, moved.text
        after = _db(tmp)
        ok = [r for r in copies if r.status_code == 200]
        effect = after["rebuild_audit"] - before["rebuild_audit"]
        assert len(after["keys"]) - len(before["keys"]) == effect == (1 if ok else 0)
        assert sum("replayed" not in r.json() for r in ok) == effect
        assert all(r.json()["code"] == "REVISION_IMMUTABLE" for r in copies if r not in ok), [r.text for r in copies]
        assert after["conflicts"] == before["conflicts"]
        if ok:
            assert _post(c, body, key).json()["replayed"] is True
        else:
            assert after["revisions"][0][5] == before["revisions"][0][5]
        _status(c, "draft")


def test_revision_that_became_immutable_during_the_rebuild_is_not_changed(client_ctx, monkeypatch) -> None:
    """Deterministic interleaving: the status change commits while the geometry is being computed."""
    c, tmp = client_ctx
    real, seen = app_main.rebuild_part, {}

    def slow_rebuild(*args: Any, **kwargs: Any):
        monkeypatch.setattr(app_main, "rebuild_part", real)
        rep = real(*args, **kwargs)
        _status(c, "in_review")
        seen.update(_db(tmp))
        return rep

    body = _body(c, 14)
    monkeypatch.setattr(app_main, "rebuild_part", slow_rebuild)
    r = _post(c, body)
    assert (r.status_code, r.json().get("code")) == (409, "REVISION_IMMUTABLE")
    assert _db(tmp) == seen
    _status(c, "draft")  # nothing was stored under the key, so the same request can still succeed
    again = _post(c, body)
    assert again.status_code == 200 and "replayed" not in again.json()


def test_copy_that_loses_to_a_committed_and_reviewed_twin_is_replayed(client_ctx, monkeypatch) -> None:
    c, tmp = client_ctx
    real, seen = app_main.rebuild_part, {}

    def slow_rebuild(*args: Any, **kwargs: Any):
        monkeypatch.setattr(app_main, "rebuild_part", real)
        rep = real(*args, **kwargs)
        seen["twin"] = _post(c, body)
        _status(c, "in_review")
        seen["db"] = _db(tmp)
        return rep

    body = _body(c, 14)
    monkeypatch.setattr(app_main, "rebuild_part", slow_rebuild)
    r = _post(c, body)
    assert seen["twin"].status_code == 200 and "replayed" not in seen["twin"].json()
    _replayed(r, seen["twin"].json())
    assert _db(tmp) == seen["db"]
