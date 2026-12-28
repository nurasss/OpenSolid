"""SLD-MATES-UI browser test: ASM-01 and the repair of an unconfirmed face, through the screen only.

Same stand as test_conflict_recovery.py. The parts are prepared through the API; everything about the assembly is
done with the controls of the screen.
"""

from __future__ import annotations

import re
from typing import Any

from playwright.sync_api import Page, expect
from test_conflict_recovery import PART, Stand, stand

__all__ = ["stand"]
expect.set_options(timeout=60000)

PROJECT = "proj_opensolid_demo"


def _feature(fid: str, kind: str, parent: str | None, profile: dict[str, Any], **params: Any) -> dict[str, Any]:
    return {"featureId": fid, "kind": kind, "parentIds": [parent] if parent else [], "sketchId": None,
            "parameters": {"profile": profile, **params}, "unit": "mm", "resultBodyId": None, "state": "VALID"}


def _part(s: Stand, artifact_id: str, features: list[dict[str, Any]]) -> None:
    s.api(f"/v1/projects/{PROJECT}/artifacts", {"kind": "part", "artifactId": artifact_id, "title": artifact_id,
                                                "snapshot": {"features": features, "sketches": {}}})


def _side(page: Page, side: str, occurrence: int, label: str | re.Pattern[str]) -> None:
    ids = page.get_by_test_id("asm-occurrence").evaluate_all("rows => rows.map(r => r.dataset.occurrence)")
    page.get_by_test_id(f"side-{side}-occurrence").select_option(ids[occurrence])
    faces = page.get_by_test_id(f"side-{side}-face")
    faces.locator("option", has_text=label).first.wait_for(state="attached")
    faces.select_option(faces.locator("option", has_text=label).first.get_attribute("value"))


def _mate(page: Page, kind: str, face_a: str | re.Pattern[str], face_b: str | re.Pattern[str], offset: str | None = None) -> None:
    page.get_by_test_id("mate-new").click()
    page.get_by_test_id("mate-kind").select_option(kind)
    _side(page, "A", 0, face_a)
    _side(page, "B", 1, face_b)
    if offset is not None:
        page.get_by_test_id("param-offsetMm").fill(offset)
    page.get_by_test_id("mate-apply").click()


def _solve(page: Page, status: str) -> None:
    page.get_by_test_id("asm-solve").click()
    expect(page.get_by_test_id("solve-result")).to_have_attribute("data-status", status)


def _save(page: Page) -> None:
    page.get_by_test_id("asm-save").click()
    expect(page.get_by_test_id("asm-unsaved")).to_have_count(0)


def test_asm_01(stand: Stand) -> None:
    circle = {"kind": "circle", "center": [20, 20], "radius": 4}
    _part(stand, "part_base", [
        _feature("b", "extrude", None, {"kind": "rect", "x": 0, "y": 0, "width": 40, "height": 40}, distance=5),
        _feature("hole", "cut", "b", circle, throughAll=True)])
    _part(stand, "part_shaft", [_feature("pin", "extrude", None, {**circle, "center": [0, 0]}, distance=20)])
    page = stand.open()
    page.get_by_test_id("mode-assembly").click()
    page.get_by_test_id("asm-new").click()
    expect(page.get_by_test_id("asm-occurrence")).to_have_count(0)  # the empty new one, not the seeded
    for part in ("part_base", "part_shaft"):
        page.get_by_test_id("asm-add-part").select_option(part)
        page.get_by_test_id("asm-add").click()
    page.get_by_test_id("occ-grounded").first.check()

    # A curved face is listed by the coordinates of its centre, a flat one by its side
    _mate(page, "coaxial", re.compile(r"hole · .*\("), re.compile(r"pin · .*\("))
    _solve(page, "SOLVED")
    page.get_by_test_id("apply-positions").click()
    _save(page)

    _mate(page, "coincident_plane", "b · top", "pin · bottom")
    _mate(page, "offset_plane", "b · top", "pin · bottom", "10")
    _solve(page, "CONFLICT")
    expect(page.get_by_test_id("conflict-ids")).to_have_text("mate_2, mate_3")
    expect(page.get_by_test_id("apply-positions")).to_have_count(0)
    page.locator('[data-mate="mate_3"]').get_by_test_id("mate-delete").click()
    _solve(page, "SOLVED")
    page.get_by_test_id("apply-positions").click()
    _save(page)
    assert not stand.page_errors and not stand.server_errors


def test_an_unconfirmed_face_is_repaired(stand: Stand) -> None:
    asm = stand.api("/v1/artifacts/asm_plates_01")
    faces = stand.api(f"/v1/artifacts/{PART}")["metrics"]["faces"]
    name = lambda up: next({k: v for k, v in f["topoRef"].items() if k != "evidence"} for f in faces if f["normal"][2] * up > 0.99)
    asm["snapshot"]["mates"] = [{"mateId": "old", "kind": "coincident_plane", "occA": "occ_1", "refA": name(1),
                                 "occB": "occ_2", "refB": name(-1)}]
    stand.api("/v1/artifacts/asm_plates_01/revisions", {"snapshot": asm["snapshot"]},
              **{"If-Match": f'"{asm["currentRev"]}"'})
    features = stand.api(f"/v1/artifacts/{PART}")["snapshot"]["features"]
    features[0]["parameters"]["distance"] = 12
    stand.api(f"/v1/parts/{PART}/rebuild", {"features": features})  # edited in place after the mate was saved

    page = stand.open()
    page.get_by_test_id("mode-assembly").click()
    expect(page.get_by_test_id("mate-issue")).to_have_count(2)
    page.get_by_test_id("issue-candidate").first.click()
    expect(page.get_by_test_id("mate-issue")).to_have_count(1)
    page.get_by_test_id("issue-candidate").first.click()
    _solve(page, "SOLVED")
    _save(page)
    page.reload()
    page.get_by_test_id("mode-assembly").click()
    expect(page.get_by_test_id("mate-row")).to_have_count(1)
    expect(page.get_by_test_id("mate-issue")).to_have_count(0)
