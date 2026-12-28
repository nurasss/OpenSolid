"""Normals of planar faces point out of the body, also on revolves (SLD-NORMAL-1)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_IN
from test_confirmed_face import H, _rebuild, _rect
from test_exact_geometry import PART, _blind, _circle, _f
from test_mate_refs import KINDS, ZERO, Bench, _as_written_by_v11, _bare, _sql, _version_1, bench

from app import main as app_main
from app.cad.kernel import tessellate_body

__all__ = ["bench"]

RING = [_f("base", None, _rect(12, 0, 15, 18), "revolve")]
POCKET = _f("p", "base", _circle(19.5, 0, 3), **_blind(6.0))
BODIES = {
    "plate": [_f("base", None, _rect(0, 0, 60, 40), "extrude", distance=12.0)],
    "plate_down": [_f("base", None, _rect(0, 0, 60, 40), "extrude", distance=12.0, planeNormal=[0, 0, -1])],
    "plate_inclined": [_f("base", None, _rect(0, 0, 60, 40), "extrude", distance=12.0, planeNormal=[0.3, -0.5, 0.6])],
    "ring": RING,
    "ring_with_pocket": [*RING, POCKET],
    "half_ring": [_f("base", None, _rect(12, 0, 15, 18), "revolve", angleDeg=180.0)],
    "ring_moved": [_f("base", None, _rect(12, 7, 15, 18), "revolve", axisOrigin=[5, 0, 0])],
    "ring_around_x": [_f("base", None, _rect(3, 9, 20, 6), "revolve", axisDir=[1, 0, 0])],
    "ring_around_minus_z": [_f("base", None, _rect(12, 0, 15, 18), "revolve", axisDir=[0, 0, -1])],
    "ring_on_plate": [_f("base", None, _rect(-30, -30, 60, 60), "extrude", distance=5.0), _f("r", "base", _rect(5, 3, 10, 18), "revolve")],
}


@pytest.mark.parametrize("case", BODIES)
def test_a_step_along_the_normal_leaves_the_body(case: str) -> None:
    body = _rebuild(BODIES[case])
    mesh = tessellate_body(body)
    points = np.array(mesh["vertices"]).reshape(-1, 3)
    checked = 0
    for group in mesh["faceGroups"]:
        if not group["isPlanar"]:
            continue
        # The largest triangle gives a point inside the face and, by its winding, a second opinion on the side
        triangles = np.array(mesh["indices"][group["startIndex"]:group["startIndex"] + group["count"]]).reshape(-1, 3)
        corners = points[triangles]
        cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        largest = int(np.argmax(np.linalg.norm(cross, axis=1)))
        middle, normal = corners[largest].mean(axis=0), np.array(group["normal"])

        def inside(step: float, at: Any = middle, along: Any = normal) -> bool:
            return bool(BRepClass3d_SolidClassifier(body.shape, gp_Pnt(*(at + step * along)), 1e-7).State() == TopAbs_IN)

        assert inside(-0.02) and not inside(0.02), group["topoRef"]
        assert float(cross[largest] @ normal) > 0
        checked += 1
    assert checked >= 2


def test_names_of_a_revolve_do_not_move() -> None:
    """`top` has always been the lower face of a ring. A stored reference with it must keep its meaning."""
    faces = {f.topo_ref.canonical: (f.centroid[2], f.normal[2]) for f in _rebuild(RING).face_summaries if f.is_planar}
    assert faces == {"base:face:top": (pytest.approx(0), -1), "base:face:top_1": (pytest.approx(18), 1)}


def _offset(ref: dict[str, Any], rev: int, start: float) -> dict[str, Any]:
    snapshot = Bench.snapshot(ref, rev, ("offset_plane",))
    snapshot["mates"][0]["parameters"] = {"offsetMm": 5.0}
    snapshot["occurrences"][1]["transform"] = {**ZERO, "tz": start}
    return snapshot


def test_an_offset_is_measured_out_of_the_body(bench: Bench) -> None:
    rev = bench.save_part([*RING, POCKET])
    faces = {round(f["centroid"][2]): f for f in bench.client.get(PART, headers=H).json()["metrics"]["faces"] if f["isPlanar"]}
    for z, expected in ((0, -5), (18, 23), (12, 17)):
        assert bench.position(_offset(faces[z]["topoRef"], rev, 40.0))[2] == expected
    # The preview without a selection is the upper face now, not the lower one that claimed to look up
    r = bench.client.get("/v1/parts/part_plate_01/face-loops", headers=H)
    assert r.json()["faceRef"]["canonical"] == "base:face:top_1"


@pytest.mark.parametrize("bare", [True, False])
def test_an_old_offset_from_an_inverted_face_is_confirmed_again(bench: Bench, bare: bool) -> None:
    rev = bench.save_part(RING)
    refs = bench.refs(rev)
    lower, upper = (next(r for at, r in refs.items() if at[2] == z and r["localKey"].startswith("top")) for z in (0, 18))
    old = copy.deepcopy(lower)
    old["evidence"]["face"]["normal"] = [0.0, 0.0, 1.0]
    old = _bare(lower) if bare else _version_1(old)
    signed, plain = _offset(old, rev, 3.0), bench.snapshot(old, rev, KINDS)
    bench.save_assembly({**signed, "mates": signed["mates"] + plain["mates"]})
    if bare:
        _as_written_by_v11(bench)
    issue = bench.refused(signed, "NORMAL_CHANGED")
    assert [c["centroid"][2] for c in issue["candidates"]] == [0]
    assert bench.position(_offset(issue["candidates"][0]["topoRef"], rev, 3.0))[2] == -5
    assert bench.position(plain) == (0, 0, 0)  # without a signed distance the old reference is as good as before
    if not bare:
        assert bench.position(_offset(_version_1(upper), rev, 3.0))[2] == 23


def test_a_contour_of_an_inverted_face_is_confirmed_again(client_ctx: tuple[TestClient, Path]) -> None:
    client, _ = client_ctx
    bench = Bench(client)
    bench.save_part(RING)
    confirm = "/v1/parts/part_plate_01/confirm-contour"
    for name, stale in (("top_1", False), ("top", True)):
        assert client.post(confirm, headers=H, json={"faceRef": {"featureId": "base", "localKey": name}}).status_code == 200
        if stale:  # as 2df61e5 stored it
            _sql("UPDATE artifacts SET confirmed_contour_data = json_set(confirmed_contour_data, '$.normal', json('[0.0, 0.0, 1.0]')) WHERE artifact_id = 'part_plate_01'")
        app_main._PART_CACHES.clear()
        assert client.get(PART, headers=H).json()["isStale"] is stale
