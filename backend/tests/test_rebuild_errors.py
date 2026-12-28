"""A feature the kernel cannot build or read is a client error with a reason, and nothing is written (SLD-REBUILD-ERRORS)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_confirmed_face import H, _rect
from test_exact_geometry import PART, _f
from test_mate_refs import PLATE, _everything

BASE = _f("base", None, _rect(0, 0, 100, 50), "extrude", distance=12.0)
TOP = {"featureId": "base", "localKey": "top", "entityType": "face"}
SAMPLE = json.loads((Path(__file__).parent / "data_chamfer_tangent_cut.json").read_text(encoding="utf-8"))["features"]


def _tangent_cut() -> list[dict[str, Any]]:
    return [
        {"featureId": i, "kind": k, "parentIds": [SAMPLE[n - 1][0]] if n else [], "sketchId": None,
         "parameters": p, "unit": "mm", "state": "VALID"}
        for n, (i, k, p) in enumerate(SAMPLE)
    ]


def _z(kind: str, **parameters: Any) -> list[dict[str, Any]]:
    return [BASE, {"featureId": "z", "kind": kind, "parentIds": ["base"], "sketchId": None, "parameters": parameters, "unit": "mm", "state": "VALID"}]


CASES = {
    "chamfer_tangent_cut": _tangent_cut(),
    "target_without_local_key": _z("chamfer", distance=0.5, targetFaceRef={"featureId": "base"}),
    "target_is_text": _z("chamfer", distance=0.5, targetFaceRef="top"),
    "incomplete_edge_chamfer": _z("chamfer", distance=0.5, edgeRefs=[{"featureId": "base"}]),
    "incomplete_edge_fillet": _z("fillet", radius=0.5, edgeRefs=[{"featureId": "base"}]),
    "chamfer_distance_is_text": _z("chamfer", distance="abc", targetFaceRef=TOP),
    "extrude_distance_is_text": [{**BASE, "parameters": {**BASE["parameters"], "distance": "abc"}}],
    "radius_is_text": _z("fillet", radius="abc"),
    "feature_without_id": [{"kind": "extrude", "parameters": {}}],
}


@pytest.mark.parametrize("name", CASES)
def test_an_unbuildable_feature_is_refused_without_a_write(client_ctx: tuple[TestClient, Path], name: str) -> None:
    client = TestClient(client_ctx[0].app, raise_server_exceptions=False)
    features = CASES[name]
    before = _everything()
    for url, body in (
        (f"/v1/parts/{PLATE}/rebuild", {"features": features, "preview": True}),
        (f"/v1/parts/{PLATE}/rebuild", {"features": features}),
        (f"{PART}/revisions", {"snapshot": {"features": features, "sketches": {}}}),
    ):
        r = client.post(url, json=body, headers=H)
        assert r.status_code == 422 and r.headers["content-type"] == "application/problem+json", (url, r.status_code, r.text[:300])
        assert r.json()["code"] in ("INVALID_FEATURE", "GEOMETRY_FAILED", "INVALID_SCHEMA") and r.json()["detail"]
    assert _everything() == before
