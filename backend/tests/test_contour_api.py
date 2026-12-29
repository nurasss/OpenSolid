"""Requests that name a face of a part: contour, rebind and DXF (SLD-CONTOUR-API)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_confirmed_face import H, _rect
from test_exact_geometry import PART, _circle
from test_mate_refs import P1, P2, PLATE, TWO, Bench, _everything, _plate, _sql, bench

__all__ = ["bench"]


def _named(features: list[dict[str, Any]], **names: str) -> list[dict[str, Any]]:
    return json.loads(json.dumps([
        {**f, "featureId": names.get(f["featureId"], f["featureId"]), "parentIds": [names.get(p, p) for p in f["parentIds"]]}
        for f in features
    ]))


UNREADABLE = [
    {}, "", 0, False, [], [1], "base:face:top", {"featureId": "base"}, {"localKey": "top"}, {"featureId": 1, "localKey": "top"},
    {"featureId": "base", "localKey": None}, {"featureId": "", "localKey": "top"}, {"featureId": "base", "localKey": ["top"]},
    {"featureId": "base", "localKey": "top", "entityType": {}}, {"featureId": "base", "localKey": "top", "entityType": "solid"},
    {"featureId": "\ud800", "localKey": "top"}, {"featureId": "base", "localKey": "top", "canonical": "c1:face:top"},
]
NO_CONTOUR = [
    {"featureId": "base", "localKey": "nope"}, {"featureId": "base", "localKey": "e_0", "entityType": "edge"},
    {"featureId": "h", "localKey": "curved"}, {"featureId": "base", "localKey": "top"}, {"featureId": "x" * 3000, "localKey": "верх"},
]


@pytest.mark.parametrize(("ref", "code"), [
    *((ref, "INVALID_SCHEMA") for ref in (*UNREADABLE, {"featureId": "base", "localKey": "top", "evidence": {}})),
    ({"featureId": "x", "localKey": "\x00"}, "INVALID_SCHEMA"),
    *((ref, "NON_PLANAR_FACE") for ref in NO_CONTOUR),  # base:face:top is split by the slot
])
def test_an_unusable_face_ref_confirms_nothing(bench: Bench, ref: Any, code: str) -> None:
    bench.save_part(_plate(("h", _circle(20, 25, 5), None), ("s", _rect(40, -5, 10, 60), 4.0)))
    before = _everything()
    requests = [(f"/v1/parts/{PLATE}/confirm-contour", {"faceRef": ref})]
    if ref in UNREADABLE:
        requests += [(f"/v1/parts/{PLATE}/rebind", {"featureId": "s", "newFaceRef": ref})]
    for url, body in requests:
        r = bench.client.post(url, headers={**H, "Content-Type": "application/json"}, content=json.dumps(body))
        assert (r.status_code, r.json()["code"]) == (422, code), r.text
        assert r.headers["content-type"] == "application/problem+json"
    assert _everything() == before


def test_confirming_a_face_seen_before_somebody_edited_the_part(bench: Bench) -> None:
    rev = bench.save_part(TWO)
    seen = bench.refs(rev)[20, 25, 4]
    swapped = _plate(("c1", P2, 3.0), ("c2", P1, 6.0))
    bench.client.post(f"/v1/parts/{PLATE}/rebuild", headers=H, json={"features": swapped})
    r = bench.client.post(f"/v1/parts/{PLATE}/confirm-contour", headers=H, json={"faceRef": seen})
    assert (r.status_code, r.json()["code"]) == (409, "CONTOUR_UNCONFIRMED")
    now = bench.refs(rev)[20, 25, 4]
    r = bench.client.post(f"/v1/parts/{PLATE}/confirm-contour", headers=H, json={"faceRef": now})
    assert r.status_code == 200 and r.json()["loops"]["centroid"] == [20, 25, 4]


def test_a_dxf_says_which_face_it_shows(bench: Bench) -> None:
    """A DXF shows a face the client named or a person confirmed, never one the server picked (SLD-DXF-SELECTION)."""
    # Top z=10 is called z_base:face:top, the floor z=4 is called a_pocket:face:top
    part = _named(_plate(("c1", P1, 6.0)), base="z_base", c1="a_pocket")

    def dxf(**query: str) -> tuple[int, str | None, str | None]:
        r = bench.client.post(f"/v1/parts/{PLATE}/export/dxf", headers=H, params=query)
        return r.status_code, r.headers.get("x-face-ref"), r.headers.get("x-face-selection")

    bench.save_part(part)
    floor, top = "a_pocket:face:top", "z_base:face:top"
    refused = bench.client.post(f"/v1/parts/{PLATE}/export/dxf", headers=H)
    assert (refused.status_code, refused.json()["code"]) == (422, "FACE_NOT_SELECTED"), refused.text[:300]
    assert dxf(face_ref=floor) == (200, floor, "explicit")
    assert dxf(face_ref=top) == (200, top, "explicit")
    assert bench.client.post(f"/v1/parts/{PLATE}/confirm-contour", headers=H, json={"faceRef": {"featureId": "z_base", "localKey": "top"}}).status_code == 200
    assert dxf() == (200, top, "confirmed")
    part[1]["parameters"]["depth"] = 5.0
    bench.client.post(f"/v1/parts/{PLATE}/rebuild", headers=H, json={"features": part})
    assert bench.client.get(PART, headers=H).json()["isStale"]
    assert dxf()[0] == 422  # stale: the confirmation is gone and nothing is chosen for the user
    (meta,) = _sql("SELECT meta FROM audit_logs WHERE action = 'part.export.dxf' ORDER BY id DESC LIMIT 1")[0]
    assert json.loads(meta)["faceSelection"] == "confirmed"
