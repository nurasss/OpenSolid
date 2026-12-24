"""Unit tests for STEP round-trip (SLD-F07), DXF planar contours (SLD-F08), and sandbox (SEC-03)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from app.cad.exchange_io import (
    NonPlanarFaceError,
    export_face_dxf,
    export_step,
    export_stl,
    import_step_and_validate,
)
from app.cad.kernel import make_box_body, op_revolve
from app.cad.rebuild_engine import Feature, rebuild_part
from app.cad.sandbox_parser import run_sandboxed_parser


def test_sld_f07_step_roundtrip_under_001_pct(tmp_path: Path) -> None:
    box = make_box_body("b", "f0", 100.0, 50.0, 10.0)
    step_path = tmp_path / "box.step"
    export_step(box.shape, step_path)

    res = import_step_and_validate(step_path, expected_volume_mm3=50000.0, use_sandbox=True)
    assert res["ok"] is True
    assert res["passed"] is True
    assert res["units"].upper() == "MM"
    assert res["solidCount"] == 1
    assert res["isClosed"] is True
    assert res["volumeDeviationPct"] <= 0.01


def test_sld_f07_open_shell_is_flagged(tmp_path: Path) -> None:
    # Single flat face is an open shell (not closed solid!)
    pln = gp_Pln(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    open_face = BRepBuilderAPI_MakeFace(pln, 0.0, 20.0, 0.0, 20.0).Face()
    step_path = tmp_path / "open_shell.step"
    export_step(open_face, step_path)

    res = import_step_and_validate(step_path, use_sandbox=True)
    assert res["ok"] is True
    assert res["isClosed"] is False
    assert res["passed"] is False
    assert "OPEN_SHELL" in res["issues"]


def test_sld_f08_dxf_one_outer_two_inner_and_stl(tmp_path: Path) -> None:
    feats = [
        Feature(
            feature_id="f_base",
            kind="extrude",
            parameters={
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 100.0, "height": 50.0},
                "distance": 10.0,
            },
        ),
        Feature(
            feature_id="f_c1",
            kind="cut",
            parent_ids=["f_base"],
            parameters={
                "profile": {"kind": "rect", "x": 15.0, "y": 20.0, "width": 10.0, "height": 10.0},
                "throughAll": True,
            },
        ),
        Feature(
            feature_id="f_c2",
            kind="cut",
            parent_ids=["f_c1"],
            parameters={
                "profile": {"kind": "rect", "x": 75.0, "y": 20.0, "width": 10.0, "height": 10.0},
                "throughAll": True,
            },
        ),
    ]
    res = rebuild_part(feats)
    assert res.ok and res.body is not None
    top_face = next(f for f in res.body.face_summaries if f.is_planar and f.normal[2] > 0.99)

    dxf_path = tmp_path / "plate.dxf"
    meta = export_face_dxf(res.body, top_face.topo_ref, dxf_path)
    assert meta["verifiedOuterCount"] == 1
    assert meta["verifiedInnerCount"] == 2
    assert math.isclose(meta["thicknessMm"], 10.0, abs_tol=1e-3)

    dxf_check = run_sandboxed_parser("dxf_validate", dxf_path)
    assert dxf_check["ok"] is True
    assert dxf_check["outerLoopCount"] == 1
    assert dxf_check["innerLoopCount"] == 2
    assert dxf_check["insunits"] == 4

    stl_path = tmp_path / "plate.stl"
    export_stl(res.body.shape, stl_path)
    stl_check = run_sandboxed_parser("stl_validate", stl_path)
    assert stl_check["ok"] is True
    assert stl_check["triangleCount"] > 0


def test_sld_f08_non_planar_face_rejected(tmp_path: Path) -> None:
    rev = op_revolve(
        "b_cyl",
        "f_cyl",
        profile={"kind": "rect", "x": 10.0, "y": 0.0, "width": 5.0, "height": 20.0},
    )
    curved = next(f for f in rev.face_summaries if not f.is_planar)
    with pytest.raises(NonPlanarFaceError):
        export_face_dxf(rev, curved.topo_ref, tmp_path / "bad.dxf")
