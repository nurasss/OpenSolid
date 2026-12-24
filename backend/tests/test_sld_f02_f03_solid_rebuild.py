"""Unit tests for solid modeling (SLD-F02), incremental rebuild (SLD-F03), and SLD-S01/S03/N01."""

from __future__ import annotations

import math

from app.cad.exchange_io import extract_face_loops
from app.cad.kernel import op_revolve, tessellate_body
from app.cad.rebuild_engine import (
    Feature,
    PartRebuildCache,
    rebind_feature_reference,
    rebuild_part,
)
from app.cad.topo_naming import TopoRef


def _make_s01_features(height: float = 10.0) -> list[Feature]:
    return [
        Feature(
            feature_id="f_base",
            kind="extrude",
            parent_ids=[],
            parameters={
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 100.0, "height": 50.0},
                "distance": height,
            },
            unit="mm",
        ),
        Feature(
            feature_id="f_cut_1",
            kind="cut",
            parent_ids=["f_base"],
            parameters={
                "profile": {"kind": "rect", "x": 20.0, "y": 20.0, "width": 10.0, "height": 10.0},
                "throughAll": True,
            },
            unit="mm",
        ),
        Feature(
            feature_id="f_cut_2",
            kind="cut",
            parent_ids=["f_cut_1"],
            parameters={
                "profile": {"kind": "rect", "x": 70.0, "y": 20.0, "width": 10.0, "height": 10.0},
                "throughAll": True,
            },
            unit="mm",
        ),
    ]


def test_sld_f02_bar_and_single_cut_exact_volumes() -> None:
    feats = _make_s01_features(height=10.0)[:2]
    # First build base only -> 100x50x10 = 50,000 mm^3
    r_base = rebuild_part(feats[:1])
    assert r_base.ok and r_base.body is not None
    assert math.isclose(r_base.body.volume_mm3, 50000.0, rel_tol=1e-5)

    # Single 10x10 through-cut -> 49,000 mm^3
    r_cut = rebuild_part(feats)
    assert r_cut.ok and r_cut.body is not None
    assert math.isclose(r_cut.body.volume_mm3, 49000.0, rel_tol=1e-5)
    assert r_cut.body.is_closed is True


def test_sld_s01_and_s03_volumes_and_three_loops() -> None:
    cache = PartRebuildCache()
    feats = _make_s01_features(height=10.0)
    r1 = rebuild_part(feats, cache=cache)
    assert r1.ok and r1.body is not None
    assert math.isclose(r1.body.volume_mm3, 48000.0, rel_tol=1e-5)

    top_faces = [f for f in r1.body.face_summaries if f.is_planar and f.normal[2] > 0.99]
    assert len(top_faces) == 1
    assert top_faces[0].loop_count == 3

    loops = extract_face_loops(r1.body, top_faces[0].topo_ref)
    assert loops["loopCount"] == 3
    assert len(loops["innerLoops"]) == 2
    assert math.isclose(loops["thicknessMm"], 10.0, abs_tol=1e-3)

    # SLD-S03: change height to 12 mm -> 57,600 mm^3
    feats[0].parameters["distance"] = 12.0
    r2 = rebuild_part(feats, cache=cache)
    assert r2.ok and r2.body is not None
    assert math.isclose(r2.body.volume_mm3, 57600.0, rel_tol=1e-5)

    # Tessellation contains valid vertices/indices/faceGroups
    mesh = tessellate_body(r2.body)
    assert len(mesh["vertices"]) > 0
    assert len(mesh["indices"]) > 0
    assert len(mesh["faceGroups"]) >= 10


def test_sld_f02_revolve_and_fillet() -> None:
    # Revolve a 10x20 rectangle offset from Z axis (r=10..20, z=0..20)
    # Volume = pi * (20^2 - 10^2) * 20 = 6000 * pi ~= 18849.56 mm^3
    rev_body = op_revolve(
        "b_rev",
        "f_rev",
        profile={"kind": "rect", "x": 10.0, "y": 0.0, "width": 10.0, "height": 20.0},
        axis_origin=(0.0, 0.0, 0.0),
        axis_dir=(0.0, 0.0, 1.0),
        angle_deg=360.0,
    )
    expected = math.pi * (20.0**2 - 10.0**2) * 20.0
    assert math.isclose(rev_body.volume_mm3, expected, rel_tol=1e-3)

    # Fillet on a box reduces volume cleanly
    feats = [
        Feature(
            feature_id="f_box",
            kind="extrude",
            parameters={
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 20.0, "height": 20.0},
                "distance": 10.0,
            },
        ),
        Feature(
            feature_id="f_fillet",
            kind="fillet",
            parent_ids=["f_box"],
            parameters={"radius": 1.0},
        ),
    ]
    res = rebuild_part(feats)
    assert res.ok and res.body is not None
    assert res.body.volume_mm3 < 4000.0
    assert res.body.is_closed is True


def test_sld_f03_incremental_cache_recomputes_only_dependents() -> None:
    cache = PartRebuildCache()
    feats = _make_s01_features(height=10.0)
    r1 = rebuild_part(feats, cache=cache)
    assert r1.recomputed_feature_ids == ["f_base", "f_cut_1", "f_cut_2"]
    assert r1.cached_feature_ids == []

    # Modify only last feature f_cut_2 -> f_base and f_cut_1 stay cached!
    feats[2].parameters["profile"]["x"] = 65.0
    r2 = rebuild_part(feats, cache=cache)
    assert r2.ok
    assert r2.cached_feature_ids == ["f_base", "f_cut_1"]
    assert r2.recomputed_feature_ids == ["f_cut_2"]


def test_sld_n01_face_split_no_centroid_fallback_and_rebind() -> None:
    cache = PartRebuildCache()
    feats = [
        Feature(
            feature_id="f_base",
            kind="extrude",
            parameters={
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 100.0, "height": 50.0},
                "distance": 10.0,
            },
        ),
    ]
    r0 = rebuild_part(feats, cache=cache)
    assert r0.ok and r0.body is not None
    top_ref = next(
        f.topo_ref for f in r0.body.face_summaries if f.is_planar and f.normal[2] > 0.99
    )

    # Add chamfer referencing the original top face
    feats.append(
        Feature(
            feature_id="f_chamfer",
            kind="chamfer",
            parent_ids=["f_base"],
            parameters={"distance": 1.0, "targetFaceRef": top_ref.to_dict()},
        )
    )
    r1 = rebuild_part(feats, cache=cache)
    assert r1.ok and not r1.release_blocked
    valid_vol = r1.body.volume_mm3  # type: ignore[union-attr]

    # Insert face split BEFORE chamfer -> splits top face into 2!
    split_feat = Feature(
        feature_id="f_split",
        kind="face_split",
        parent_ids=["f_base"],
        parameters={
            "targetFaceRef": top_ref.to_dict(),
            "splitOrigin": [50.0, 25.0, 5.0],
            "splitNormal": [1.0, 0.0, 0.0],
        },
    )
    feats[1].parent_ids = ["f_split"]
    feats.insert(1, split_feat)

    r_fail = rebuild_part(feats, cache=cache)
    assert r_fail.ok is False
    assert r_fail.release_blocked is True
    assert "f_chamfer" in r_fail.broken_feature_ids
    assert r_fail.used_last_valid_body is True
    assert r_fail.body is not None
    assert math.isclose(r_fail.body.volume_mm3, valid_vol, rel_tol=1e-4)

    diag = r_fail.diagnostics[0]
    assert diag["code"] == "AMBIGUOUS_REF"
    assert diag["status"] == "SPLIT"
    assert len(diag["candidateRefs"]) == 2

    # Explicit user rebind to candidate 0 unblocks release and recalculates
    chosen_ref = diag["candidateRefs"][0]
    assert isinstance(TopoRef.from_dict(chosen_ref), TopoRef)
    r_fixed = rebind_feature_reference(feats, "f_chamfer", chosen_ref, cache=cache)
    assert r_fixed.ok is True
    assert r_fixed.release_blocked is False
    assert r_fixed.body is not None
    assert r_fixed.body.is_closed is True


def test_sld_f03_deleted_support_blocks_release() -> None:
    cache = PartRebuildCache()
    feats = [
        Feature(
            feature_id="f_base",
            kind="extrude",
            parameters={
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 50.0, "height": 50.0},
                "distance": 10.0,
            },
        ),
        Feature(
            feature_id="f_chamfer",
            kind="chamfer",
            parent_ids=["f_base"],
            parameters={
                "distance": 1.0,
                "targetFaceRef": {"featureId": "f_base", "localKey": "nonexistent_face", "entityType": "face"},
            },
        ),
    ]
    res = rebuild_part(feats, cache=cache)
    assert res.ok is False
    assert res.release_blocked is True
    assert res.diagnostics[0]["code"] == "BROKEN_REF"
