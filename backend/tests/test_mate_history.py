"""A bare face name is not a proof once a part revision it may come from was edited in place (SLD-MATES-3).

The edit may precede the first save of the reference: the name was picked before it and the save happened after it.
"""

from __future__ import annotations

import copy

import pytest
from test_confirmed_face import H
from test_mate_refs import (
    ASM,
    PLATE,
    SHALLOWER,
    SWAPPED,
    TWO,
    Bench,
    _as_written_by_v11,
    _bare,
    _everything,
    _sql,
    bench,  # noqa: F401
)

from app import main as app_main

# Where the floor of the picked pocket is after each edit
EDITS = {"swap": (SWAPPED, (20, 25, 4)), "depths": (SHALLOWER, (20, 25, 7))}


def _edit(bench: Bench, features: object) -> None:
    r = bench.client.post(f"/v1/parts/{PLATE}/rebuild", headers=H, json={"features": features})
    assert r.status_code == 200 and r.json()["rebuild"]["ok"], r.text[:300]


def _renamed(snapshot: dict) -> dict:
    return {**snapshot, "mates": [{**m, "mateId": m["mateId"] + "-b"} for m in snapshot["mates"]]}


@pytest.mark.parametrize("before_12", [True, False])
@pytest.mark.parametrize("flow", ["save_after_edit", "resolved_before_save", "new_mate_ids"])
@pytest.mark.parametrize("variant", EDITS)
def test_a_name_picked_before_an_edit_in_place_is_never_trusted(
    bench: Bench, variant: str, flow: str, before_12: bool
) -> None:
    edited, picked_now = EDITS[variant]
    rev = bench.save_part(TWO)
    snapshot = bench.snapshot(_bare(bench.refs(rev)[20, 25, 4]), rev)  # picked, not saved yet
    if flow == "new_mate_ids":
        bench.save_assembly(snapshot)
    _edit(bench, edited)
    if flow == "new_mate_ids":
        snapshot = _renamed(snapshot)
    if flow == "resolved_before_save":
        snapshot["occurrences"][1]["transform"].update(tx=75, ty=20, tz=picked_now[2])
    bench.save_assembly(snapshot)
    if before_12:
        _as_written_by_v11(bench)
    app_main._PART_CACHES.clear()
    before = _everything()
    r = bench.solve(snapshot)
    assert (r.status_code, r.json().get("code")) == (409, "MATE_REF_UNCONFIRMED"), r.text[:300]
    issues = r.json()["diagnostics"]["issues"]
    assert all(i["detail"] and i["candidates"] for i in issues)
    assert list(picked_now) in [c["centroid"] for c in issues[0]["candidates"]]
    assert bench.assembly()["mateIssues"]
    assert _everything() == before  # the refusal wrote nothing

    # Choosing again works
    chosen = next(c for c in issues[0]["candidates"] if c["centroid"] == list(picked_now))["topoRef"]
    assert bench.position(bench.snapshot(chosen, rev)) == picked_now


def test_a_patch_that_keeps_the_part_revision_writes_no_evidence(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    bench.save_assembly(bench.snapshot(_bare(bench.refs(rev)[20, 25, 4]), rev))
    stored = _sql("SELECT snapshot FROM revisions WHERE artifact_id = 'asm_plates_01' ORDER BY rev")
    for occ in ("A", "B"):
        r = bench.client.patch(f"/v1/assemblies/asm_plates_01/occurrences/{occ}", headers=H, json={"partRev": rev})
        assert r.status_code == 200, r.text
    assert _sql("SELECT snapshot FROM revisions WHERE artifact_id = 'asm_plates_01' ORDER BY rev") == stored


def test_a_conflict_copy_does_not_launder_a_name(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    snapshot = bench.snapshot(_bare(bench.refs(rev)[20, 25, 4]), rev)
    _edit(bench, SWAPPED)
    seen = bench.assembly()["currentRev"]
    bench.save_assembly({**snapshot, "mates": []})
    stale = bench.client.post(f"{ASM}/revisions", headers={**H, "If-Match": f'"{seen}"'}, json={"snapshot": snapshot})
    assert stale.status_code == 412, stale.text
    copied = bench.client.post(
        f"/v1/conflicts/{stale.json()['diagnostics']['conflictId']}/resolve", headers=H, json={"action": "save_copy"}
    )
    assert copied.status_code == 200, copied.text
    art = bench.client.get(f"/v1/artifacts/{copied.json()['newArtifactId']}", headers=H).json()
    assert art["mateIssues"], art["snapshot"]["mates"]
    assert all("evidence" not in m["refA"] for m in art["snapshot"]["mates"])


@pytest.mark.parametrize("lost", ["part.rebuild", "artifact.revision.created"])
def test_a_gap_in_the_action_journal_refuses_a_bare_name(bench: Bench, lost: str) -> None:
    rev = bench.save_part(TWO)
    snapshot = bench.snapshot(_bare(bench.refs(rev)[20, 25, 4]), rev)
    _edit(bench, SWAPPED)
    bench.save_assembly(snapshot)
    if lost != "part.rebuild":
        _sql("DELETE FROM audit_logs WHERE target_id = :p AND action = 'part.rebuild'", p=PLATE)
        bench.save_part(SWAPPED)
        for occ in snapshot["occurrences"]:
            occ["partRev"] = rev
    _sql("DELETE FROM audit_logs WHERE target_id = :p AND action = :a", p=PLATE, a=lost)
    app_main._PART_CACHES.clear()
    r = bench.solve(copy.deepcopy(snapshot))
    assert (r.status_code, r.json().get("code")) == (409, "MATE_REF_UNCONFIRMED"), r.text[:300]
