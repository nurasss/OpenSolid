"""Without the right to read drafts only published revisions are visible, whatever the address (AUTH-02, D6);
a broken part leaves no file (D12) and a rebind needs a face that exists."""

from __future__ import annotations

import copy

import pytest

ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin", "X-Can-Export": "true"}
PART, ASM, PROJECT = "part_plate_01", "asm_plates_01", "proj_opensolid_demo"


def _as(role: str) -> dict[str, str]:
    return {**ADMIN, "X-User-Id": f"usr_{role}", "X-User-Role": role}


def _publish(client, artifact: str) -> None:
    for status in ("in_review", "approved", "published"):
        r = client.post(f"/v1/artifacts/{artifact}/status", headers=ADMIN, json={"targetStatus": status, "reason": "ok"})
        assert r.status_code == 200, r.text


def _requests(client, headers, rev=None):
    q = f"?rev={rev}" if rev else ""
    asm = client.get(f"/v1/artifacts/{ASM}", headers=ADMIN).json()["snapshot"]
    get, post = (lambda u: client.get(u, headers=headers)), (lambda u, b=None: client.post(u, headers=headers, json=b))
    return {
        "artifact": get(f"/v1/artifacts/{PART}{q}"),
        "revisions": get(f"/v1/artifacts/{PART}/revisions"),
        "loops": get(f"/v1/parts/{PART}/face-loops{q}"),
        "step": post(f"/v1/parts/{PART}/export/step{q}"),
        "bom": get(f"/v1/assemblies/{ASM}/bom"),
        "solve": post(f"/v1/assemblies/{ASM}/solve", asm),
        "section": post(f"/v1/assemblies/{ASM}/section", {}),
        "impact": get(f"/v1/artifacts/{PART}/impact?base_rev=1&new_rev=1"),
        "package": post(f"/v1/projects/{PROJECT}/export-package"),
    }


@pytest.mark.parametrize("role", ["reader", "auditor"])
def test_drafts_are_closed_on_every_address(client_ctx, role: str) -> None:
    client, _ = client_ctx
    for name, r in _requests(client, _as(role)).items():
        assert r.status_code == 403, (name, r.status_code, r.text[:200])
    assert client.get(f"/v1/projects/{PROJECT}/artifacts", headers=_as(role)).json() == []
    assert client.get("/v1/transfers", headers=_as(role)).json() == []


@pytest.mark.parametrize("role", ["reader", "auditor"])
def test_the_published_revision_stays_readable_under_a_newer_draft(client_ctx, role: str) -> None:
    client, _ = client_ctx
    _publish(client, PART)
    shown = client.get(f"/v1/artifacts/{PART}", headers=ADMIN).json()
    draft = copy.deepcopy(shown["snapshot"])
    draft["features"][0]["parameters"]["height"] = 25
    r = client.post(f"/v1/artifacts/{PART}/revisions", headers={**ADMIN, "If-Match": '"1"'}, json={"snapshot": draft})
    assert r.status_code == 201, r.text

    got = _requests(client, _as(role))
    for name in ("artifact", "revisions", "loops", "step"):
        assert got[name].status_code == 200, (name, got[name].text[:200])
    data = got["artifact"].json()
    assert (data["rev"], data["currentRev"], data["status"]) == (1, 1, "published")
    assert data["snapshot"] == shown["snapshot"]
    assert [x["rev"] for x in got["revisions"].json()] == [1]
    assert got["loops"].json()["rev"] == 1
    assert "_r1.step" in got["step"].headers["content-disposition"]
    listed = client.get(f"/v1/projects/{PROJECT}/artifacts", headers=_as(role)).json()
    assert [(a["artifactId"], a["rev"], a["currentRev"]) for a in listed] == [(PART, 1, 1)]
    for name, r in _requests(client, _as(role), rev=2).items():
        if name in ("artifact", "loops", "step"):
            assert r.status_code == 403, name
    # The assembly itself was never published, and its links do not open it
    assert got["bom"].status_code == got["solve"].status_code == got["section"].status_code == 403


def _broken(client) -> list[dict]:
    feats = client.get(f"/v1/artifacts/{PART}", headers=ADMIN).json()["snapshot"]["features"]
    top = {"featureId": feats[0]["featureId"], "localKey": "top", "entityType": "face"}
    feats = [
        *feats,
        {"featureId": "f_split", "kind": "face_split", "parentIds": [feats[-1]["featureId"]], "sketchId": None, "unit": "mm",
         "parameters": {"targetFaceRef": top, "splitOrigin": [50, 25, 5], "splitNormal": [1, 0, 0]}},
        {"featureId": "f_chamfer", "kind": "chamfer", "parentIds": ["f_split"], "sketchId": None, "unit": "mm",
         "parameters": {"distance": 1.0, "targetFaceRef": top}},
    ]
    r = client.post(f"/v1/parts/{PART}/rebuild", headers=ADMIN, json={"features": feats})
    assert r.status_code == 200 and r.json()["rebuild"]["releaseBlocked"] is True, r.text[:300]
    return feats


def test_a_broken_part_leaves_no_file(client_ctx) -> None:
    client, _ = client_ctx
    _broken(client)
    for fmt in ("step", "stl", "dxf"):
        r = client.post(f"/v1/parts/{PART}/export/{fmt}", headers=ADMIN)
        assert (r.status_code, r.json()["code"]) == (409, "RELEASE_BLOCKED"), fmt


def test_rebind_undo_and_redo_and_a_face_that_does_not_exist(client_ctx) -> None:
    client, _ = client_ctx
    _broken(client)
    read = lambda: client.get(f"/v1/artifacts/{PART}", headers=ADMIN).json()  # noqa: E731
    before = read()
    diagnostic = before["rebuild"]["diagnostics"][0]
    nowhere = {"featureId": "f_none", "localKey": "top", "entityType": "face", "canonical": "f_none:face:top"}
    r = client.post(f"/v1/parts/{PART}/rebind", headers=ADMIN, json={"featureId": "f_chamfer", "newFaceRef": nowhere})
    assert (r.status_code, r.json()["code"]) == (422, "FACE_NOT_FOUND"), r.text[:300]
    assert read()["rebuild"]["diagnostics"][0]["candidateRefs"] == diagnostic["candidateRefs"]

    body = {"featureId": "f_chamfer", "newFaceRef": diagnostic["candidateRefs"][0]}
    assert client.post(f"/v1/parts/{PART}/rebind", headers=ADMIN, json=body).status_code == 200
    after = read()
    assert after["releaseBlocked"] is False
    for state, blocked in ((before, True), (after, False)):
        r = client.post(f"/v1/parts/{PART}/rebuild", headers=ADMIN, json={"features": state["snapshot"]["features"]})
        assert r.status_code == 200
        assert read()["releaseBlocked"] is blocked
    assert read()["metrics"]["volumeMm3"] == after["metrics"]["volumeMm3"]
