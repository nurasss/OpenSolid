"""A confirmed contour survives an upgrade, or asks to be confirmed again, but never moves to another face (SLD-DXF-V10)."""

from __future__ import annotations

import copy
import io
from pathlib import Path
from typing import Any

import ezdxf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_routes_x26_to_x34 import _envelope

from app import main as app_main
from app.cad.confirmed_face import ContourNotCurrentError, find_confirmed_face
from app.cad.exchange_io import extract_face_loops
from app.cad.kernel import KernelError
from app.cad.rebuild_engine import Feature, PartRebuildCache, rebuild_part
from app.cad.topo_naming import TopoRef
from app.db import session as db_sess
from app.db.models import Artifact, Revision

H = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}
PART = "/v1/artifacts/part_1"


def _rect(x: float, y: float, w: float, h: float) -> dict[str, Any]:
    return {"kind": "rect", "x": x, "y": y, "width": w, "height": h}


def _chain(*cuts: dict[str, Any]) -> list[dict[str, Any]]:
    base = {"featureId": "f_base", "kind": "extrude", "parentIds": [], "parameters": {"profile": _rect(0, 0, 100, 50), "distance": 10.0}}
    names = ["f_base", *(f"f_cut_{n}" for n in range(1, len(cuts) + 1))]
    return [{"unit": "mm", "state": "VALID", "sketchId": None, **f} for f in (
        base, *({"featureId": n, "kind": "cut", "parentIds": [p], "parameters": c} for p, n, c in zip(names, names[1:], cuts, strict=False))
    )]


HOLES = _chain({"profile": _rect(20, 20, 10, 10), "throughAll": True}, {"profile": _rect(70, 20, 10, 10), "throughAll": True})
POCKETS = _chain({"profile": _rect(10, 10, 20, 30), "throughAll": False, "depth": 6.0}, {"profile": _rect(60, 10, 30, 20), "throughAll": False, "depth": 3.0})
SPLIT = _chain({"profile": _rect(40, -5, 10, 60), "throughAll": False, "depth": 4.0}, {"profile": _rect(70, 20, 10, 10), "throughAll": True})
FIVE = _chain(*({"profile": _rect(8.0 * i, 20, 4, 4), "throughAll": True} for i in range(1, 6)))


def _rebuild(features: list[dict[str, Any]], cache: PartRebuildCache | None = None) -> Any:
    report = rebuild_part([Feature.from_dict(copy.deepcopy(f)) for f in features], cache=cache or PartRebuildCache())
    assert report.ok
    return report.body


def _up(body: Any) -> dict[str, tuple[float, float]]:
    return {f.topo_ref.canonical: (round(f.centroid[2], 2), round(f.area_mm2, 1)) for f in body.face_summaries if f.is_planar and f.normal[2] > 0.99}


# ---------------- Names ----------------
@pytest.mark.parametrize(("features", "expected"), [  # recorded from v1.0 (5bde5d3) and v1.1 (f85a9b9)
    (HOLES, {"f_base:face:top": (10.0, 4800.0)}),
    (POCKETS, {"f_base:face:top": (10.0, 3800.0), "f_cut_1:face:top": (4.0, 600.0), "f_cut_2:face:top": (7.0, 600.0)}),
    (SPLIT, {"f_cut_1:face:top": (6.0, 500.0), "f_cut_1:face:top_split_0": (10.0, 2000.0), "f_cut_1:face:top_split_1": (10.0, 2400.0)}),
    (FIVE, {"f_base:face:top": (10.0, 4920.0)}),
])
def test_names_are_those_of_v10_and_do_not_depend_on_the_cache(features: list[dict[str, Any]], expected: dict[str, Any]) -> None:
    cold = _rebuild(features)
    warm = PartRebuildCache()
    for count in range(1, len(features) + 1):
        grown = _rebuild(features[:count], warm)
    shortened = _rebuild(features[:-1], warm)  # an intermediate body becomes the final one
    assert _up(cold) == _up(grown) == expected
    assert cold.to_metrics_dict() == grown.to_metrics_dict()
    assert shortened.to_metrics_dict() == _rebuild(features[:-1]).to_metrics_dict()


def test_split_and_deleted_faces_are_remembered_through_later_features() -> None:
    body = _rebuild(SPLIT)
    found = body.registry.resolve(TopoRef("f_base", "top"))
    assert found.status == "SPLIT" and len(found.candidates) == 2
    gone = _rebuild(_chain({"profile": _rect(-5, -5, 110, 60), "throughAll": False, "depth": 2.0}, {"profile": _rect(20, 20, 10, 10), "throughAll": True}))
    assert gone.registry.resolve(TopoRef("f_base", "top")).status == "DELETED"
    for old in (body, gone):
        with pytest.raises(ContourNotCurrentError, match="re-confirmed"):
            find_confirmed_face(old, "f_base:face:top", None, old.to_metrics_dict())


@pytest.mark.parametrize("features", [HOLES, POCKETS, SPLIT, FIVE])
def test_loops_enclose_the_area_of_the_face(features: list[dict[str, Any]]) -> None:
    body = _rebuild(features)
    for face in body.face_summaries:
        loops = extract_face_loops(body, face.topo_ref)
        areas = [abs(sum(a["x"] * b["y"] - b["x"] * a["y"] for a, b in zip(p, p[1:] + p[:1], strict=True))) / 2 for p in (loops["outerLoop"], *loops["innerLoops"])]
        assert areas[0] - sum(areas[1:]) == pytest.approx(face.area_mm2, abs=0.01), face.topo_ref.canonical
        assert loops["loopCount"] == loops["rawWireCount"]


# ---------------- Identity of the confirmed face ----------------
def test_name_is_accepted_only_with_equal_measurements() -> None:
    body = _rebuild(POCKETS)
    metrics = body.to_metrics_dict()
    assert find_confirmed_face(body, "f_cut_2:face:top", None, metrics).canonical == "f_cut_2:face:top"
    swapped = copy.deepcopy(metrics)  # 1.2.0-rc gave this name to the floor of the other pocket, of the same area
    next(f for f in swapped["faces"] if f["topoRef"]["canonical"] == "f_cut_2:face:top")["centroid"][2] = 4.0
    for evidence in (swapped, {}, None, {"faces": []}):
        with pytest.raises(ContourNotCurrentError, match="cannot be proven"):
            find_confirmed_face(body, "f_cut_2:face:top", None, evidence)
    with pytest.raises(KernelError, match="featureId"):
        find_confirmed_face(body, "top", None, metrics)


def test_absent_name_is_replaced_only_by_the_identical_contour() -> None:
    body = _rebuild(POCKETS)
    loops = extract_face_loops(body, TopoRef("f_base", "top"))
    assert find_confirmed_face(body, "f_cut_2:face:top_2", loops, None).canonical == "f_base:face:top"
    turned = {**loops, "outerLoop": loops["outerLoop"][2:] + loops["outerLoop"][:2], "innerLoops": [p[::-1] for p in loops["innerLoops"][::-1]]}
    assert find_confirmed_face(body, "f_cut_2:face:top_2", turned, None).canonical == "f_base:face:top"
    moved = copy.deepcopy(loops)
    for point in moved["innerLoops"][0]:
        point["x"] += 0.5
    for other in (moved, {**loops, "innerLoops": loops["innerLoops"][:1]}, {**loops, "thicknessMm": 9.0}, {"outerLoop": loops["outerLoop"]}, None):
        with pytest.raises(ContourNotCurrentError, match="does not exist"):
            find_confirmed_face(body, "f_cut_2:face:top_2", other, body.to_metrics_dict())
    # The name exists, but the stored loops are those of another face: neither of the two is taken
    with pytest.raises(ContourNotCurrentError, match="cannot be proven"):
        find_confirmed_face(body, "f_cut_2:face:top", loops, body.to_metrics_dict())


# ---------------- Through the API ----------------
def _make(client: TestClient, features: list[dict[str, Any]], face: str) -> dict[str, Any]:
    r = client.post("/v1/projects/proj_opensolid_demo/artifacts", headers=H, json={"artifactId": "part_1", "kind": "part", "title": "P", "snapshot": {"features": features, "sketches": {}}})
    assert r.status_code == 201, r.text
    feature, _kind, key = face.split(":")
    r = client.post("/v1/parts/part_1/confirm-contour", headers=H, json={"faceRef": {"featureId": feature, "entityType": "face", "localKey": key}})
    assert r.status_code == 200, r.text
    return r.json()


def _store(**values: Any) -> None:
    with db_sess.SessionLocal() as db:
        db.query(Artifact).filter_by(artifact_id="part_1").update(values)
        db.commit()
    app_main._PART_CACHES.clear()  # as after a restart


def _all_rows() -> list[Any]:
    with db_sess.engine.connect() as conn:
        return [conn.execute(text(f"SELECT * FROM {t} ORDER BY 1")).all() for t in ("artifacts", "revisions", "audit_logs")]


def _areas(dxf: bytes) -> tuple[list[float], list[float]]:
    space = ezdxf.read(io.StringIO(dxf.decode().replace("\r\n", "\n"))).modelspace()
    result: dict[str, list[float]] = {"OUTER_CONTOUR": [], "INNER_CUTOUTS": []}
    for line in space.query("LWPOLYLINE"):
        assert line.closed
        p = [(x, y) for x, y, *_ in line.get_points()]
        result[line.dxf.layer].append(round(abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1], strict=True))) / 2, 2))
    return result["OUTER_CONTOUR"], sorted(result["INNER_CUTOUTS"])


@pytest.mark.parametrize(("features", "face", "areas"), [
    (HOLES, "f_base:face:top", ([5000.0], [100.0, 100.0])),
    (POCKETS, "f_cut_2:face:top", ([600.0], [])),
    (SPLIT, "f_cut_1:face:top_split_1", ([2500.0], [100.0])),  # edges of both directions in one loop
])
def test_v10_confirmation_is_exported_after_upgrade(client_ctx: tuple[TestClient, Path], features: list[dict[str, Any]], face: str, areas: Any) -> None:
    client, _tmp = client_ctx
    _make(client, features, face)
    # v1.0 stored no loops and a shorter hash, the same in both rows
    with db_sess.SessionLocal() as db:
        db.query(Revision).filter_by(artifact_id="part_1").update({"geometry_hash": "331794d30d7e45aaa20e468c"})
        db.commit()
    _store(confirmed_contour_data=None, confirmed_contour_hash="331794d30d7e45aaa20e468c")
    rows = _all_rows()
    assert client.get(PART, headers=H).json()["isStale"] is False
    loops = client.get("/v1/parts/part_1/face-loops", params={"face_ref": face}, headers=H).json()
    assert _all_rows() == rows
    for params in ({"face_ref": face}, {}):
        r = client.post("/v1/parts/part_1/export/dxf", params=params, headers=H)
        assert r.status_code == 200 and _areas(r.content) == areas, r.text[:300]
    after = _all_rows()
    assert after[:2] == rows[:2] and len(after[2]) == len(rows[2]) + 2  # only two audit records of the exports

    event = _envelope("OpenSolid", "OpenLaser", "FaceLoops", {
        **{k: loops[k] for k in ("outerLoop", "innerLoops", "thicknessMm", "units", "isPlanar")}, "contourHash": loops["geometryHash"],
    }, artifact_id="part_1")
    assert client.post("/v1/transfers", json=event, headers=H).status_code == 201


def test_rc_name_that_is_absent_now_keeps_the_same_contour(client_ctx: tuple[TestClient, Path]) -> None:
    client, _tmp = client_ctx
    _make(client, HOLES, "f_base:face:top")
    _store(confirmed_contour_face_ref="f_cut_2:face:top")
    assert client.get(PART, headers=H).json()["isStale"] is False
    r = client.post("/v1/parts/part_1/export/dxf", params={"face_ref": "f_cut_2:face:top"}, headers=H)
    assert r.status_code == 200 and _areas(r.content) == ([5000.0], [100.0, 100.0])


def test_rc_name_of_another_face_needs_a_new_confirmation(client_ctx: tuple[TestClient, Path]) -> None:
    client, _tmp = client_ctx
    _make(client, POCKETS, "f_cut_1:face:top")
    _store(confirmed_contour_face_ref="f_cut_2:face:top")  # what 1.2.0-rc called the floor of the first pocket
    rows = _all_rows()
    part = client.get(PART, headers=H).json()
    assert part["isStale"] is True and "re-confirmed" in part["staleReason"]
    for params in ({"face_ref": "f_cut_2:face:top"}, {}):
        r = client.post("/v1/parts/part_1/export/dxf", params=params, headers=H)
        assert r.status_code == 409 and r.json()["code"] == "CONTOUR_UNCONFIRMED", r.text
    assert client.get("/v1/parts/part_1/face-loops", params={"face_ref": "f_cut_2:face:top"}, headers=H).status_code == 409
    assert client.post("/v1/parts/part_1/export/step", headers=H).status_code == 200
    assert _all_rows()[:2] == rows[:2]
    r = client.post("/v1/parts/part_1/confirm-contour", headers=H, json={"faceRef": {"featureId": "f_cut_2", "entityType": "face", "localKey": "top"}})
    assert r.status_code == 200 and client.get(PART, headers=H).json()["isStale"] is False
    r = client.post("/v1/parts/part_1/export/dxf", headers=H)  # the confirmed one needs no face_ref
    assert r.status_code == 200 and _areas(r.content) == ([600.0], [])


def test_unusable_faces_are_refused_without_a_file(client_ctx: tuple[TestClient, Path]) -> None:
    client, tmp = client_ctx
    round_hole = _chain({"profile": {"kind": "circle", "center": [50.0, 25.0], "radius": 5.0}, "throughAll": True})
    _make(client, round_hole, "f_base:face:top")
    curved = next(f["topoRef"]["canonical"] for f in client.get(PART, headers=H).json()["metrics"]["faces"] if not f["isPlanar"])
    for face in (curved, "f_base:face:absent", "f_base:edge:e_0", "top"):
        for r in (client.post("/v1/parts/part_1/export/dxf", params={"face_ref": face}, headers=H),
                  client.get("/v1/parts/part_1/face-loops", params={"face_ref": face}, headers=H)):
            assert r.status_code == 422 and r.json()["code"] == "NON_PLANAR_FACE", (face, r.text)
    assert not [p for p in (tmp / "blobs").rglob("*") if p.is_file()]


def test_changed_geometry_drops_the_confirmation(client_ctx: tuple[TestClient, Path]) -> None:
    client, _tmp = client_ctx
    _make(client, HOLES, "f_base:face:top")
    changed = copy.deepcopy(HOLES)
    changed[2]["parameters"]["profile"]["x"] = 60.0
    r = client.post(f"{PART}/revisions", headers={**H, "If-Match": '"1"', "Idempotency-Key": "k"}, json={"snapshot": {"features": changed, "sketches": {}}})
    assert r.status_code == 201, r.text
    part = client.get(PART, headers=H).json()
    assert part["isStale"] is True and part["confirmedContourFaceRef"] is None
