"""Sizes come from the exact body, never from what was displayed before (SLD-CAD-BOUNDS). Expected values are computed by hand."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_confirmed_face import H, _rebuild, _rect
from test_routes_x26_to_x34 import _envelope

from app import main as app_main
from app.cad.exchange_io import export_step, extract_face_loops, import_step_and_validate
from app.cad.kernel import compute_bbox, tessellate_body
from app.cad.rebuild_engine import PartRebuildCache

PART = "/v1/artifacts/part_plate_01"


def _circle(x: float, y: float, r: float) -> dict[str, Any]:
    return {"kind": "circle", "center": [x, y], "radius": r}


def _f(fid: str, parent: str | None, profile: dict[str, Any], kind: str = "cut", **params: Any) -> dict[str, Any]:
    return {"featureId": fid, "kind": kind, "parentIds": [parent] if parent else [], "sketchId": None, "unit": "mm", "state": "VALID",
            "parameters": {"profile": profile, **params}}


def _blind(depth: float) -> dict[str, Any]:
    return {"throughAll": False, "depth": depth}


DISC = [
    _f("base", None, _circle(0, 0, 40), "extrude", distance=12.0),
    _f("c1", "base", _rect(-10, -10, 20, 20), **_blind(5.0)),
    _f("c2", "c1", _rect(15, -5, 6, 10), **_blind(5.0)),
]
# An L-shaped plate with an arc on its boundary and a round pocket: no symmetry in x, y or z
ASYMMETRIC = [
    _f("base", None, {"kind": "polygon", "vertices": [[0, 0], [90, 0], [90, 30], [35, 30], [35, 70], [0, 70]]}, "extrude", distance=12.0),
    _f("c1", "base", _circle(90, 15, 8), throughAll=True),
    _f("c2", "c1", _circle(15, 50, 7), **_blind(3.0)),
    _f("c3", "c2", _rect(40, 5, 20, 12), **_blind(5.0)),
]
BOX = [
    _f("base", None, _rect(0, 0, 100, 50), "extrude", distance=10.0),
    _f("c1", "base", _rect(10, 10, 20, 30), **_blind(6.0)),
    _f("c2", "c1", _rect(60, 10, 30, 20), **_blind(3.0)),
]
CASES = {  # features, box, volume, heights of the horizontal faces that look up
    "disc": (DISC, (-40, -40, 0, 40, 40, 12), math.pi * 1600 * 12 - 2000 - 300, [7, 7, 12]),
    "asymmetric": (ASYMMETRIC, (0, 0, 0, 90, 70, 12), (4100 - math.pi * 32) * 12 - math.pi * 49 * 3 - 1200, [7, 9, 12]),
    "no_round_faces": (BOX, (0, 0, 0, 100, 50, 10), 50000 - 3600 - 1800, [4, 7, 10]),
}


def _heights(faces: list[dict[str, Any]]) -> list[float]:
    return sorted(f["centroid"][2] for f in faces if f["isPlanar"] and f["normal"][2] > 0.99)


@pytest.mark.parametrize("case", CASES)
def test_a_displayed_mesh_changes_no_size(case: str, tmp_path: Path) -> None:
    features, box, volume, heights = CASES[case]
    cold = _rebuild(features)
    cache = PartRebuildCache()
    for count in range(1, len(features) + 1):  # every step is displayed before the next one, coarsely and finely
        stepped = _rebuild(features[:count], cache)
        tessellate_body(stepped, linear_deflection=1.0 if count % 2 else 0.01)
    assert stepped.to_metrics_dict() == cold.to_metrics_dict()
    for body in (cold, stepped):
        found = compute_bbox(body.shape)
        assert (found.xmin, found.ymin, found.zmin, found.xmax, found.ymax, found.zmax) == pytest.approx(box, abs=1e-6)
        assert body.volume_mm3 == pytest.approx(volume, abs=1e-3)
        faces = body.to_metrics_dict()["faces"]
        assert _heights(faces) == pytest.approx(heights, abs=1e-4)
        top = max((f for f in body.face_summaries if f.is_planar), key=lambda f: (f.normal[2], f.centroid[2]))
        assert extract_face_loops(body, top.topo_ref)["thicknessMm"] == box[5]
        report = import_step_and_validate(export_step(body.shape, tmp_path / "part.step"), expected_volume_mm3=volume)
        assert report["passed"], report


@pytest.mark.parametrize("normal", [(0.6, 0.0, 0.8), (0.48, 0.6, 0.64), (0.0, -1.0, 0.0)])
def test_thickness_is_measured_along_the_face_normal(normal: tuple[float, float, float]) -> None:
    body = _rebuild([_f("base", None, _rect(0, 0, 60, 30), "extrude", distance=8.0, planeNormal=list(normal))])
    face = next(f for f in body.face_summaries if f.normal == pytest.approx(normal, abs=1e-9))
    assert extract_face_loops(body, face.topo_ref)["thicknessMm"] == 8.0


@pytest.mark.parametrize("case", CASES)
def test_x32_accepts_a_contour_right_after_it_is_confirmed(client_ctx: tuple[TestClient, Path], case: str) -> None:
    client, _ = client_ctx
    features, box, volume, heights = CASES[case]

    def part() -> dict[str, Any]:
        return client.get(PART, headers=H).json()

    def send(event: str) -> tuple[int, str | None, float]:
        loops = client.get("/v1/parts/part_plate_01/face-loops", headers=H).json()
        payload = {k: loops[k] for k in ("outerLoop", "innerLoops", "thicknessMm", "units", "isPlanar")}
        payload["contourHash"] = loops["geometryHash"]
        envelope = _envelope("OpenSolid", "OpenLaser", "FaceLoops", payload, "part_plate_01", part()["currentRev"], event_id=event)
        r = client.post("/v1/transfers", headers=H, json=envelope)
        return r.status_code, r.json().get("code"), loops["thicknessMm"]

    assert client.post(f"{PART}/revisions", headers=H, json={"snapshot": {"features": features[:1], "sketches": {}}}).status_code == 201
    part()  # the part is displayed
    for count in range(2, len(features) + 1):
        assert client.post("/v1/parts/part_plate_01/rebuild", headers=H, json={"features": features[:count]}).status_code == 200
        shown = part()
    assert _heights(shown["metrics"]["faces"]) == heights
    assert shown["metrics"]["volumeMm3"] == pytest.approx(volume, abs=1e-3)

    top = next(f["topoRef"] for f in shown["metrics"]["faces"] if f["normal"][2] > 0.99 and f["centroid"][2] == box[5])
    assert client.post("/v1/parts/part_plate_01/confirm-contour", headers=H, json={"faceRef": top}).status_code == 200
    assert send("ev-now") == (201, None, box[5])
    app_main._PART_CACHES.clear()  # what a restart does
    assert not part()["isStale"]
    assert send("ev-restarted") == (201, None, box[5])

    features = [*features[:-1], {**features[-1], "parameters": {**features[-1]["parameters"], "depth": 4.0}}]
    client.post("/v1/parts/part_plate_01/rebuild", headers=H, json={"features": features})
    assert part()["isStale"]
    assert send("ev-edited")[:2] == (409, "CONTOUR_UNCONFIRMED")
