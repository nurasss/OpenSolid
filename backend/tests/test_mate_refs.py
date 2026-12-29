"""A mate stays on its physical face or is refused; it never moves to another one (SLD-MATES-GUARD).

Positions are computed by hand: occurrence B is mated by its own origin, so its position is the centre of the face.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_confirmed_face import H, _rect
from test_exact_geometry import PART, _blind, _circle, _f

from app import main as app_main
from app.cad.assembly_solver import RigidTransform
from app.cad.mate_refs import _digest
from app.db import session as db_sess

PLATE = "part_plate_01"
ASM = "/v1/artifacts/asm_plates_01"
ZERO = {"tx": 0, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0}
ORIGIN = {"point": [0, 0, 0], "axis": [0, 0, 1]}
KINDS = ("coincident_plane", "coaxial")


def _plate(*cuts: tuple[str, dict[str, Any], float | None]) -> list[dict[str, Any]]:
    out = [_f("base", None, _rect(0, 0, 100, 50), "extrude", distance=10.0)]
    for name, profile, depth in cuts:
        out.append(_f(name, out[-1]["featureId"], profile, **(_blind(depth) if depth else {"throughAll": True})))
    return out


P1, P2 = _rect(10, 10, 20, 30), _rect(60, 10, 30, 20)
TWO = _plate(("c1", P1, 6.0), ("c2", P2, 3.0))
SLOT, CROSS = _rect(-5, 20, 110, 10), _rect(30, 5, 20, 40)
FLOORS = _plate(("c1", SLOT, 8.0), ("c2", CROSS, 3.0))  # c2 leaves two floors: y 5..20 and y 30..45


class Bench:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def save_part(self, features: list[dict[str, Any]]) -> int:
        r = self.client.post(f"{PART}/revisions", headers=H, json={"snapshot": {"features": features, "sketches": {}}})
        assert r.status_code == 201, r.text
        return int(r.json()["rev"])

    def refs(self, rev: int) -> dict[tuple[float, ...], dict[str, Any]]:
        faces = self.client.get(PART, headers=H, params={"rev": rev}).json()["metrics"]["faces"]
        return {tuple(round(c, 2) for c in f["centroid"]): f["topoRef"] for f in faces}

    @staticmethod
    def snapshot(ref: dict[str, Any], rev: int, kinds: tuple[str, ...] = KINDS, part: str = PLATE) -> dict[str, Any]:
        occ = {"partId": part, "partRev": rev, "article": "A", "materialCode": "STEEL_S235", "visible": True}
        return {
            "occurrences": [
                {**occ, "occurrenceId": "A", "grounded": True, "transform": ZERO},
                {**occ, "occurrenceId": "B", "grounded": False, "transform": {**ZERO, "tx": 130, "tz": 30}},
            ],
            "mates": [{"mateId": k, "kind": k, "occA": "A", "refA": ref, "occB": "B", "refB": ORIGIN, "parameters": {}} for k in kinds],
        }

    def solve(self, snapshot: dict[str, Any]) -> Any:
        return self.client.post("/v1/assemblies/asm_plates_01/solve", headers=H, json=snapshot)

    def position(self, snapshot: dict[str, Any]) -> tuple[float, ...]:
        r = self.solve(snapshot)
        assert r.status_code == 200, r.text
        assert r.json()["solve"]["status"] == "SOLVED"
        pose = r.json()["solve"]["transforms"]["B"]
        return tuple(round(pose[k], 2) for k in ("tx", "ty", "tz"))

    def refused(self, snapshot: dict[str, Any], reason: str) -> dict[str, Any]:
        r = self.solve(snapshot)
        assert (r.status_code, r.json()["code"]) == (409, "MATE_REF_UNCONFIRMED"), r.text
        issues = r.json()["diagnostics"]["issues"]
        assert {i["reason"] for i in issues} == {reason}
        assert r.headers["content-type"] == "application/problem+json"
        return issues[0]

    def save_assembly(self, snapshot: dict[str, Any]) -> None:
        assert self.client.post(f"{ASM}/revisions", headers=H, json={"snapshot": snapshot}).status_code == 201

    def assembly(self) -> dict[str, Any]:
        return self.client.get(ASM, headers=H).json()


@pytest.fixture()
def bench(client_ctx: tuple[TestClient, Path]) -> Bench:
    return Bench(client_ctx[0])


def _sql(statement: str, **values: Any) -> list[Any]:
    with db_sess.SessionLocal() as db:
        result = db.execute(text(statement), values)
        rows = list(result) if result.returns_rows else []
        db.commit()
    return rows


def _everything() -> list[Any]:
    return [_sql(f"SELECT * FROM {t} ORDER BY 1") for t in ("artifacts", "revisions", "audit_logs", "transfers", "outbox_events")]


def _bare(ref: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ref.items() if k != "evidence"}


# ---------------- A part gets a new revision ----------------
def _named(features: list[dict[str, Any]], **names: str) -> list[dict[str, Any]]:
    return json.loads(json.dumps([{**f, "featureId": names.get(f["featureId"], f["featureId"]),
                                   "parentIds": [names.get(p, p) for p in f["parentIds"]]} for f in features]))


@pytest.mark.parametrize(("before", "at", "after", "expected"), [
    # the same face, found again
    (TWO, (75, 20, 7), _plate(("c1", P1, 2.0), ("c2", P2, 3.0)), (75, 20, 7)),
    (TWO, (75, 20, 7), _plate(("c1", P1, 6.0), ("c2", P2, 5.0)), (75, 20, 5)),
    (TWO, (75, 20, 7), _plate(("new", _rect(40, 35, 8, 8), 2.0), ("c1", P1, 6.0), ("c2", P2, 3.0)), (75, 20, 7)),
    (TWO, (20, 25, 4), [{**TWO[0], "parameters": {**TWO[0]["parameters"], "distance": 12.0}}, *TWO[1:]], (20, 25, 6)),
    (TWO, (50.79, 25.79, 10), _plate(("c1", P1, 6.0)), (54.09, 25, 10)),  # the top grows where a pocket is filled
    (FLOORS, (40, 12.5, 7), _plate(("new", _rect(30, 5, 6, 10), 5.0), ("c1", SLOT, 8.0), ("c2", CROSS, 3.0)), (41.75, 13.12, 7)),
    (FLOORS, (40, 37.5, 7), _plate(("c1", _rect(-5, -5, 110, 35), 8.0), ("c2", CROSS, 3.0)), (40, 37.5, 7)),
    # no longer certain
    (TWO, (75, 20, 7), _plate(("c1", P1, 6.0)), "DELETED"),
    (_plate(("c1", P2, 3.0)), (46.59, 25.68, 10), _plate(("c1", P2, 3.0), ("c2", _rect(40, -5, 10, 60), 4.0)), "SPLIT"),
    (FLOORS, (40, 12.5, 7), _plate(("c1", _rect(-5, -5, 110, 35), 8.0), ("c2", CROSS, 3.0)), "DELETED"),
    (_plate(("c2", CROSS, 3.0)), (40, 25, 7), FLOORS, "SPLIT"),
    (FLOORS, (40, 12.5, 7), _plate(("c1", _rect(70, 20, 10, 10), 8.0), ("c2", CROSS, 3.0)), "CHANGED"),  # two floors became one
    # one floor before, one floor after, but at the other end of the same cut
    (_plate(("c1", _rect(-5, -5, 110, 35), 8.0), ("c2", CROSS, 3.0)), (40, 37.5, 7), _plate(("c1", _rect(-5, 20, 110, 35), 8.0), ("c2", CROSS, 3.0)), "DELETED"),
    # the id of a deleted pocket is given to its neighbour
    (TWO, (20, 25, 4), _plate(("c1", P2, 3.0)), "CHANGED"),
    (TWO, (20, 25, 4), _plate(("c1", P2, 3.0), ("c2", P1, 6.0)), "CHANGED"),
])
def test_a_new_part_revision(bench: Bench, before: Any, at: Any, after: Any, expected: Any) -> None:
    rev1 = bench.save_part(before)
    ref = bench.refs(rev1)[at]
    rev2 = bench.save_part(after)
    assert bench.position(bench.snapshot(ref, rev1)) == at  # the pinned revision is not affected
    if isinstance(expected, str):
        issue = bench.refused(bench.snapshot(ref, rev2), expected)
        assert all(c["topoRef"]["evidence"]["rev"] == rev2 for c in issue["candidates"])
        assert len(issue["candidates"]) >= (2 if expected == "SPLIT" else 0)
    else:
        assert bench.position(bench.snapshot(ref, rev2)) == expected


def test_a_draft_edited_in_place(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    ref = bench.refs(rev)[75, 20, 7]
    deeper = _plate(("c1", P1, 6.0), ("c2", P2, 5.0))
    shown = bench.client.post(f"/v1/parts/{PLATE}/rebuild", headers=H, json={"features": deeper}).json()["metrics"]["faces"]
    assert bench.position(bench.snapshot(ref, rev)) == (75, 20, 5)
    assert all("evidence" in f["topoRef"] for f in shown)
    assert "evidence" not in json.dumps(_sql("SELECT snapshot, metrics FROM revisions WHERE artifact_id = :a", a=PLATE)[-1][1])
    bench.client.post(f"/v1/parts/{PLATE}/rebuild", headers=H, json={"features": _plate(("c1", P1, 6.0))})
    bench.refused(bench.snapshot(ref, rev), "DELETED")


def test_both_sides_are_proven_and_holes_use_their_real_axis(bench: Bench) -> None:
    rev = bench.save_part([
        _f("base", None, _rect(0, 0, 100, 50), "extrude", distance=10.0),
        _f("h", "base", _circle(0, 0, 3), "extrude", distance=50.0, planeOrigin=[20, 0, 5], planeNormal=[0, 1, 0], operation="cut"),
    ])
    faces = bench.client.get(PART, headers=H, params={"rev": rev}).json()["metrics"]["faces"]
    hole = next(f for f in faces if not f["isPlanar"])
    # The hole runs along y. Its placeholder normal in the metrics is z, which used to reach the solver
    snapshot = bench.snapshot(hole["topoRef"], rev, ("coaxial",))
    snapshot["mates"][0]["refB"] = hole["topoRef"]
    pose = RigidTransform.from_dict(bench.solve(snapshot).json()["solve"]["transforms"]["B"]).to_matrix()
    for y in (0.0, 50.0):  # B is free to slide and turn, but its hole stays on the axis x=20, z=5
        assert (pose @ [20.0, y, 5.0, 1.0])[[0, 2]] == pytest.approx([20, 5], abs=1e-3)
    snapshot["mates"][0]["refB"] = _bare(hole["topoRef"])
    assert bench.refused(snapshot, "NO_EVIDENCE")["side"] == "B"


# ---------------- Nothing that a client claims is taken for granted ----------------
def test_edited_evidence_is_refused(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    refs = bench.refs(rev)
    mine, other = refs[75, 20, 7], refs[20, 25, 4]
    assert bench.position(bench.snapshot(json.loads(json.dumps(mine).replace(".0,", ",").replace(".0]", "]")), rev)) == (75, 20, 7)
    broken: list[Any] = [None, {}, [], "x", 7, {**mine["evidence"], "face": None}, other["evidence"]]
    broken += [{**mine["evidence"], k: v} for k, v in (("rev", 999), ("partId", "x"), ("twins", 1), ("face", other["evidence"]["face"]), ("check", ""))]
    broken += [{k: v for k, v in mine["evidence"].items() if k != gone} for gone in mine["evidence"]]
    for evidence in broken:
        bench.refused(bench.snapshot({**mine, "evidence": evidence}, rev), "INVALID")
    bench.refused(bench.snapshot(mine, 2, part="part_plate_02"), "OTHER_PART")


@pytest.mark.parametrize("change", [
    {"refA": None}, {"refA": "base:face:top"}, {"refA": {}}, {"refA": {"featureId": "base"}}, {"refA": {"featureId": 1, "localKey": "top"}},
    {"refA": {"featureId": "base", "localKey": "e_0", "entityType": "edge"}},
    {"refA": {"featureId": "base", "localKey": "top", "canonical": "base:face:bottom"}},
    {"refB": {"point": [0, 0], "axis": [0, 0, 1]}}, {"refB": {"point": [0, 0, 0], "axis": [0, 0, 0]}}, {"refB": {"point": [0, 0, "x"], "axis": [0, 0, 1]}},
    {"occA": "nobody"}, {"occB": None}, {"kind": "glued"}, {"kind": None}, {"mateId": None}, {"parameters": {"offsetMm": "x"}}, {"parameters": [1]},
])
def test_unusable_mates_are_a_client_error(bench: Bench, change: dict[str, Any]) -> None:
    snapshot = bench.snapshot({"point": [0, 0, 0], "axis": [0, 0, 1]}, 1)
    snapshot["mates"][0] |= change
    r = bench.client.post("/v1/assemblies/asm_plates_01/solve", headers={**H, "Content-Type": "application/json"}, content=json.dumps(snapshot))
    assert (r.status_code, r.json()["code"]) == (422, "INVALID_MATE"), r.text


def test_a_text_that_cannot_be_stored_is_refused(bench: Bench) -> None:
    snapshot = bench.snapshot({"featureId": "\ud800", "localKey": "top"}, 1)
    r = bench.client.post("/v1/assemblies/asm_plates_01/solve", headers={**H, "Content-Type": "application/json"}, content=json.dumps(snapshot))
    assert (r.status_code, r.json()["code"]) == (422, "INVALID_SCHEMA"), r.text


def test_a_missing_part_is_still_reported_as_missing(bench: Bench) -> None:
    ref = bench.refs(1)[next(iter(bench.refs(1)))]
    r = bench.solve(bench.snapshot(ref, 77))
    assert (r.status_code, r.json()["code"]) == (404, "PART_REVISION_NOT_FOUND")
    bench.save_assembly(bench.snapshot(ref, 77))
    assert {i["reason"] for i in bench.assembly()["mateIssues"]} == {"PART_MISSING"}


# ---------------- Names saved by earlier releases ----------------
def _as_written_by_v11(bench: Bench) -> None:
    _sql("UPDATE audit_logs SET action = 'artifact.revision.create' WHERE target_id = 'asm_plates_01' AND action = 'artifact.revision.created'")
    app_main._PART_CACHES.clear()


@pytest.mark.parametrize("at", [(50.79, 25.79, 10), (20, 25, 4), (75, 20, 7)])
def test_bare_names_of_v11(bench: Bench, at: Any) -> None:
    rev = bench.save_part(TWO)
    snapshot = bench.snapshot(_bare(bench.refs(rev)[at]), rev)
    bench.refused(snapshot, "NO_EVIDENCE")  # never saved: nobody knows when it was selected
    bench.save_assembly(snapshot)
    _as_written_by_v11(bench)
    assert bench.position(snapshot) == at
    assert bench.assembly()["mateIssues"] == []

    # The next revision keeps the proof, although it is written by this release
    bench.save_assembly({**snapshot, "note": "moved a view"})
    stored = bench.assembly()["snapshot"]
    assert all("evidence" in m["refA"] for m in stored["mates"])
    assert bench.position(stored) == at


def test_a_name_that_had_two_meanings_in_rc_builds(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    refs = bench.refs(rev)
    for at, expected in (((50.79, 25.79, 10), None), ((20, 25, 4), None), ((75, 20, 7), "AMBIGUOUS")):
        snapshot = bench.snapshot(_bare(refs[at]), rev)
        bench.save_assembly(snapshot)  # the record does not tell rc builds from this one
        if expected:
            issue = bench.refused(snapshot, expected)
            assert sorted(c["centroid"] for c in issue["candidates"]) == [[20, 25, 4], [75, 20, 7]]
            assert bench.position(bench.snapshot(issue["candidates"][0]["topoRef"], rev)) in ((20, 25, 4), (75, 20, 7))
        else:
            assert bench.position(snapshot) == at


def test_a_name_that_only_rc_builds_gave(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    name = {"featureId": "c2", "localKey": "top_1", "entityType": "face", "canonical": "c2:face:top_1"}
    snapshot = bench.snapshot(name, rev)
    bench.save_assembly(snapshot)
    bench.refused(snapshot, "AMBIGUOUS")  # no stored measurement confirms it
    (stored,) = _sql("SELECT metrics FROM revisions WHERE artifact_id = :a AND rev = :r", a=PLATE, r=rev)[0]
    metrics = json.loads(stored)
    face = next(f for f in metrics["faces"] if f["centroid"] == [75, 20, 7])
    face["topoRef"] = name  # what rc3 wrote for this part
    _sql("UPDATE revisions SET metrics = :m WHERE artifact_id = :a AND rev = :r", m=json.dumps(metrics), a=PLATE, r=rev)
    assert bench.position(snapshot) == (75, 20, 7)


def test_a_bare_name_is_not_trusted_after_the_part_was_edited(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    snapshot = bench.snapshot(_bare(bench.refs(rev)[20, 25, 4]), rev)
    bench.save_assembly(snapshot)
    _as_written_by_v11(bench)
    # A later revision alone changes nothing for the pinned one, and is reached through the pinned one
    rev2 = bench.save_part(_plate(("c1", P1, 5.0), ("c2", P2, 3.0)))
    assert bench.position(snapshot) == (20, 25, 4)
    moved = copy.deepcopy(snapshot)
    for occ in moved["occurrences"]:
        occ["partRev"] = rev2
    assert bench.position(moved) == (20, 25, 5)
    bench.client.post(f"/v1/parts/{PLATE}/rebuild", headers=H, json={"features": _plate(("c1", P2, 3.0), ("c2", P1, 6.0))})
    assert bench.position(snapshot) == (20, 25, 4)
    bench.refused(moved, "CHANGED")


def test_a_name_picked_on_the_latest_revision_but_pinned_to_an_older_one(bench: Bench) -> None:
    """v1.0 showed and solved the latest revision whatever the occurrence said."""
    old = bench.save_part(TWO)
    bench.save_part(_plate(("c1", P2, 3.0), ("c2", P1, 6.0)))
    snapshot = bench.snapshot(_bare(bench.refs(old)[20, 25, 4]), old)
    bench.save_assembly(snapshot)
    _as_written_by_v11(bench)
    bench.refused(snapshot, "CHANGED")


def test_parts_of_two_divided_faces_have_their_own_names(bench: Bench) -> None:
    """One slot divides the top and the floor of a pocket. Both pairs of parts used to be called top_split_0 and _1."""
    rev = bench.save_part(_plate(("c1", _rect(20, 10, 60, 30), 3.0), ("c2", _rect(45, -5, 10, 60), 5.0)))
    metrics = bench.client.get(PART, headers=H, params={"rev": rev}).json()
    up = {f["topoRef"]["canonical"]: tuple(f["centroid"]) for f in metrics["metrics"]["faces"] if f["normal"][2] > 0.99}
    assert metrics["metrics"]["faceCount"] == 18 == len(metrics["mesh"]["faceGroups"])
    assert sorted(c[2] for c in up.values()) == [5, 7, 7, 10, 10]
    assert (up["c2:face:top_split_0"], up["c2:face:top_split_1"]) == ((32.5, 25, 7), (67.5, 25, 7))  # as they were found before
    for ref in bench.refs(rev).values():
        if ref["canonical"] in up:
            assert bench.position(bench.snapshot(ref, rev)) == tuple(round(c, 2) for c in up[ref["canonical"]])
    old = bench.snapshot(_bare(bench.refs(rev)[32.5, 25, 7]), rev)
    bench.save_assembly(old)
    _as_written_by_v11(bench)
    assert len(bench.refused(old, "AMBIGUOUS")["candidates"]) == 2


# ---------------- An occurrence moved to another part revision without a trace (MATES-3) ----------------
SWAPPED = _plate(("c1", P2, 3.0), ("c2", P1, 6.0))
SHALLOWER = _plate(("c1", P1, 3.0), ("c2", P2, 6.0))


def _moved_without_trace(bench: Bench, first: Any, second: Any, at: Any, *, before_12: bool) -> tuple[dict[str, Any], int, int]:
    """Both part revisions exist, a face of the first one is attached, then PATCH of an older release moves both occurrences."""
    old, new = bench.save_part(first), bench.save_part(second)
    snapshot = bench.snapshot(_bare(bench.refs(old)[at]), old)
    bench.save_assembly(snapshot)
    # The save proves nothing here, so the names stay bare; older releases never did more than that
    assert all("evidence" not in m["refA"] for m in bench.assembly()["snapshot"]["mates"])
    for occ in snapshot["occurrences"]:
        occ["partRev"] = new
    _sql("UPDATE revisions SET snapshot = :s WHERE artifact_id = 'asm_plates_01' AND rev = (SELECT current_rev FROM artifacts WHERE artifact_id = 'asm_plates_01')", s=json.dumps(snapshot))
    if before_12:
        _as_written_by_v11(bench)
    app_main._PART_CACHES.clear()
    return snapshot, old, new


@pytest.mark.parametrize("before_12", [True, False])
def test_a_moved_occurrence_never_gets_the_neighbouring_pocket(bench: Bench, before_12: bool) -> None:
    snapshot, old, new = _moved_without_trace(bench, TWO, SWAPPED, (20, 25, 4), before_12=before_12)
    before = _everything()
    issue = bench.refused(snapshot, "CHANGED")
    assert [20, 25, 4] in [c["centroid"] for c in issue["candidates"]]  # there is always something to choose from
    assert {i["reason"] for i in bench.assembly()["mateIssues"]} == {issue["reason"]}
    assert _everything() == before

    # Saving it unchanged, or changing something else, does not turn the name into a proof
    bench.save_assembly({**snapshot, "note": "x"})
    assert bench.client.patch("/v1/assemblies/asm_plates_01/occurrences/B", headers=H, json={"name": "pin"}).status_code == 200
    app_main._PART_CACHES.clear()
    stored = bench.assembly()["snapshot"]
    assert all("evidence" not in m["refA"] for m in stored["mates"])
    bench.refused(stored, issue["reason"])
    r = bench.client.patch("/v1/assemblies/asm_plates_01/occurrences/B", headers=H, json={"partRev": old})
    assert r.status_code == 200  # side B is an explicit point
    r = bench.client.patch("/v1/assemblies/asm_plates_01/occurrences/A", headers=H, json={"partRev": old})
    assert (r.status_code, r.json()["code"]) == (409, "MATE_REF_UNCONFIRMED")

    # The person selects the pocket again
    for mate in stored["mates"]:
        mate["refA"] = next(c["topoRef"] for c in issue["candidates"] if c["centroid"] == [20, 25, 4])
    for occ in stored["occurrences"]:
        occ["partRev"] = new
    bench.save_assembly(stored)
    app_main._PART_CACHES.clear()
    assert bench.assembly()["mateIssues"] == []
    assert bench.position(bench.assembly()["snapshot"]) == (20, 25, 4)


def test_a_change_of_depths_only(bench: Bench) -> None:
    """c1 keeps its place for v1.1; for a name that rc builds could give to another pocket it is refused."""
    snapshot, _, _ = _moved_without_trace(bench, TWO, SHALLOWER, (20, 25, 4), before_12=True)
    assert bench.position(snapshot) == (20, 25, 7)
    bench.save_assembly(snapshot)
    assert all("evidence" in m["refA"] for m in bench.assembly()["snapshot"]["mates"])
    snapshot, _, _ = _moved_without_trace(bench, TWO, SHALLOWER, (75, 20, 7), before_12=False)
    bench.refused(snapshot, "AMBIGUOUS")


def test_a_face_that_is_the_same_in_every_revision_needs_no_new_choice(bench: Bench) -> None:
    for features in (TWO, _plate(("c1", P1, 5.0), ("c2", P2, 3.0)), _plate(("c1", P1, 4.0), ("c2", P2, 2.0))):
        last = bench.save_part(features)
    snapshot = bench.snapshot(_bare(bench.refs(last)[20, 25, 6]), last)
    bench.save_assembly(snapshot)
    _as_written_by_v11(bench)
    assert bench.position(snapshot) == (20, 25, 6)


def _version_1(ref: dict[str, Any]) -> dict[str, Any]:
    """The same reference as 2df61e5 wrote it."""
    evidence = {k: v for k, v in ref["evidence"].items() if k != "check"} | {"v": 1}
    return {**ref, "evidence": {**evidence, "check": _digest([ref["canonical"], evidence])}}


def test_evidence_that_2df61e5_stamped_on_the_wrong_face_is_found(bench: Bench) -> None:
    snapshot, _, new = _moved_without_trace(bench, TWO, SWAPPED, (20, 25, 4), before_12=True)
    wrong = _version_1(bench.refs(new)[75, 20, 7])  # it has the same name
    stamped = copy.deepcopy(snapshot)
    for mate in stamped["mates"]:
        mate["refA"] = wrong
    bench.save_assembly(stamped)  # a new revision, the bare one stays in the history
    bench.refused(stamped, "UNPROVEN_SAVE")
    # PATCH stamped the old revision itself
    _sql("DELETE FROM revisions WHERE artifact_id = 'asm_plates_01' AND rev = (SELECT MAX(rev) FROM revisions WHERE artifact_id = 'asm_plates_01')")
    _sql("UPDATE artifacts SET current_rev = current_rev - 1 WHERE artifact_id = 'asm_plates_01'")
    _sql("UPDATE revisions SET snapshot = :s WHERE artifact_id = 'asm_plates_01' AND rev = (SELECT current_rev FROM artifacts WHERE artifact_id = 'asm_plates_01')", s=json.dumps(stamped))
    bench.refused(stamped, "UNPROVEN_SAVE")
    # A choice made now is trusted
    for mate in stamped["mates"]:
        mate["refA"] = bench.refs(new)[20, 25, 4]
    assert bench.position(stamped) == (20, 25, 4)


def test_correct_evidence_of_2df61e5_still_works(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    snapshot = bench.snapshot(_version_1(bench.refs(rev)[75, 20, 7]), rev)
    bench.save_assembly(snapshot)
    assert bench.position(snapshot) == (75, 20, 7)


def test_names_of_a_part_that_an_rc_build_saved_in_one_piece(bench: Bench) -> None:
    """The stored names are what every rc build showed, so only a clash with a present name is ambiguous."""
    rev = bench.save_part(TWO)
    names = {(20, 25, 4): "c2:face:top", (75, 20, 7): "c2:face:top_1", (50.79, 25.79, 10): "c2:face:top_2"}
    (stored,) = _sql("SELECT metrics FROM revisions WHERE artifact_id = :a AND rev = :r", a=PLATE, r=rev)[0]
    metrics = json.loads(stored)
    refs = {}
    for face in metrics["faces"]:
        at = tuple(round(c, 2) for c in face["centroid"])
        if at in names:
            feature, _, key = names[at].split(":")
            face["topoRef"] = refs[at] = {"featureId": feature, "localKey": key, "entityType": "face", "canonical": names[at]}
    _sql("UPDATE revisions SET metrics = :m WHERE artifact_id = :a AND rev = :r", m=json.dumps(metrics), a=PLATE, r=rev)
    for at, ref in refs.items():
        snapshot = bench.snapshot(ref, rev)
        bench.save_assembly(snapshot)
        if at == (20, 25, 4):
            bench.refused(snapshot, "AMBIGUOUS")
        else:
            assert bench.position(snapshot) == at


# ---------------- Selecting again ----------------
def test_selecting_again_repairs_the_assembly_without_touching_history(bench: Bench) -> None:
    rev1 = bench.save_part(_plate(("c1", P2, 3.0)))
    bench.save_assembly(bench.snapshot(bench.refs(rev1)[46.59, 25.68, 10], rev1))
    rev2 = bench.save_part(_plate(("c1", P2, 3.0), ("c2", _rect(40, -5, 10, 60), 4.0)))  # splits the top

    before = _everything()
    r = bench.client.patch("/v1/assemblies/asm_plates_01/occurrences/A", headers=H, json={"partRev": rev2, "transform": {**ZERO, "tx": 5}})
    assert (r.status_code, r.json()["code"]) == (409, "MATE_REF_UNCONFIRMED")
    stored = bench.assembly()
    assert stored["mateIssues"] == []
    moved = copy.deepcopy(stored["snapshot"])
    for occ in moved["occurrences"]:
        occ["partRev"] = rev2
    issue = bench.refused(moved, "SPLIT")
    assert _everything() == before  # neither the refusals nor the reading wrote anything

    chosen = next(c for c in issue["candidates"] if c["centroid"][0] == 20)
    for mate in moved["mates"]:
        mate["refA"] = chosen["topoRef"]
    assert bench.position(moved) == (20, 25, 10)
    history = _sql("SELECT rev, snapshot FROM revisions WHERE artifact_id = 'asm_plates_01' ORDER BY rev")
    bench.save_assembly(moved)
    app_main._PART_CACHES.clear()  # what a restart does
    stored = bench.assembly()
    assert stored["mateIssues"] == []
    assert bench.position(stored["snapshot"]) == (20, 25, 10)
    assert _sql("SELECT rev, snapshot FROM revisions WHERE artifact_id = 'asm_plates_01' ORDER BY rev")[:-1] == history


def test_moving_an_occurrence_to_a_revision_with_the_same_face(bench: Bench) -> None:
    rev1 = bench.save_part(TWO)
    bench.save_assembly(bench.snapshot(_bare(bench.refs(rev1)[20, 25, 4]), rev1))
    _as_written_by_v11(bench)
    rev2 = bench.save_part(_plate(("c1", P1, 5.0), ("c2", P2, 3.0)))
    for occ in ("A", "B"):
        assert bench.client.patch(f"/v1/assemblies/asm_plates_01/occurrences/{occ}", headers=H, json={"partRev": rev2}).status_code == 200
    assert bench.position(bench.assembly()["snapshot"]) == (20, 25, 5)
