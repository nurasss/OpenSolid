"""STEP, STL, and planar FaceLoop DXF exchange module (SLD-F07, SLD-F08, X32)."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

import ezdxf
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GeomAbs import GeomAbs_Circle
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import (
    STEPControl_AsIs,
    STEPControl_Reader,
    STEPControl_Writer,
)
from OCP.StlAPI import StlAPI_Writer
from OCP.TopAbs import TopAbs_REVERSED, TopAbs_SOLID, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Face, TopoDS_Shape

from app.cad.kernel import (
    BodyResult,
    KernelError,
    check_closed_manifold,
    compute_volume,
    face_properties,
)
from app.cad.sandbox_parser import run_sandboxed_parser
from app.cad.topo_naming import TopoRef


class NonPlanarFaceError(KernelError):
    """Raised when attempting to extract flat contour / DXF from a non-planar face (SLD-F08)."""


def export_step(shape: TopoDS_Shape, out_path: Path) -> Path:
    """Export an OCCT shape to STEP AP214IS in millimeters."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Interface_Static.SetCVal_s("write.step.schema", "AP214IS")
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    Interface_Static.SetIVal_s("write.step.assembly", 2)
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    status = writer.Write(str(out_path))
    if status != IFSelect_RetDone:
        raise KernelError(f"STEP export failed with status {status}.")
    return out_path


def export_step_bytes(shape: TopoDS_Shape) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        p = export_step(shape, Path(tmp) / "part.step")
        return p.read_bytes()


def import_step_and_validate(
    step_path: Path,
    expected_volume_mm3: float | None = None,
    max_deviation_pct: float = 0.01,
    use_sandbox: bool = True,
) -> dict[str, Any]:
    """Import STEP file and validate units, solid count, closedness, and volume."""
    if use_sandbox:
        report = run_sandboxed_parser("step_validate", step_path)
    else:
        Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
        reader = STEPControl_Reader()
        status = reader.ReadFile(str(step_path))
        if status != IFSelect_RetDone:
            return {"ok": False, "error": "STEP_READ_FAILED"}
        reader.TransferRoots()
        shape = reader.OneShape()
        is_closed, open_edges = check_closed_manifold(shape)
        exp = TopExp_Explorer(shape, TopAbs_SOLID)
        solids = 0
        while exp.More():
            solids += 1
            exp.Next()
        vol = compute_volume(shape) if is_closed else 0.0
        report = {
            "ok": True,
            "units": "MM",
            "solidCount": solids,
            "shellCount": 1,
            "openEdgeCount": open_edges,
            "isClosed": is_closed,
            "isValid": bool(BRepCheck_Analyzer(shape, True).IsValid()),
            "volumeMm3": round(vol, 4),
        }

    if not report.get("ok"):
        return report

    issues: list[str] = []
    if report.get("units", "").upper() != "MM":
        issues.append(f"UNIT_MISMATCH:{report.get('units')}")
    if not report.get("isClosed", False):
        issues.append("OPEN_SHELL")
    if report.get("solidCount", 0) < 1:
        issues.append("NO_SOLID")

    deviation_pct: float | None = None
    if expected_volume_mm3 is not None and expected_volume_mm3 > 0:
        actual_vol = float(report.get("volumeMm3", 0.0))
        deviation_pct = abs(actual_vol - expected_volume_mm3) / expected_volume_mm3 * 100.0
        report["expectedVolumeMm3"] = round(expected_volume_mm3, 4)
        report["volumeDeviationPct"] = round(deviation_pct, 6)
        if deviation_pct > max_deviation_pct:
            issues.append(f"VOLUME_DEVIATION_EXCEEDED:{deviation_pct:.5f}%")

    report["issues"] = issues
    report["passed"] = len(issues) == 0
    return report


def export_stl(shape: TopoDS_Shape, out_path: Path, deflection: float = 0.1) -> Path:
    """Export binary STL for visual prototyping."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    BRepMesh_IncrementalMesh(shape, deflection, False, 0.25, True)
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    ok = writer.Write(shape, str(out_path))
    if not ok:
        raise KernelError("STL export failed.")
    return out_path


def export_stl_bytes(shape: TopoDS_Shape, deflection: float = 0.1) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        p = export_stl(shape, Path(tmp) / "part.stl", deflection=deflection)
        return p.read_bytes()


def _wire_to_2d_loop(
    wire: Any,
    face: TopoDS_Face,
    origin: tuple[float, float, float],
    x_dir: tuple[float, float, float],
    y_dir: tuple[float, float, float],
) -> list[dict[str, float]]:
    """Project an OCCT wire into ordered 2D polyline points in the planar face basis."""
    points: list[dict[str, float]] = []
    ox, oy, oz = origin
    ux, uy, uz = x_dir
    vx, vy, vz = y_dir

    def project(px: float, py: float, pz: float) -> dict[str, float]:
        dx, dy, dz = px - ox, py - oy, pz - oz
        return {
            "x": round(dx * ux + dy * uy + dz * uz, 4),
            "y": round(dx * vx + dy * vy + dz * vz, 4),
        }

    exp = BRepTools_WireExplorer(wire, face)
    while exp.More():
        edge = TopoDS.Edge(exp.Current())
        if not BRep_Tool.Degenerated_s(edge):
            curve = BRepAdaptor_Curve(edge)
            u0, u1 = curve.FirstParameter(), curve.LastParameter()
            if edge.Orientation() == TopAbs_REVERSED:  # the wire passes this edge from its end
                u0, u1 = u1, u0
            steps = 24 if curve.GetType() == GeomAbs_Circle else (1 if curve.GetType() == 0 else 16)
            for s in range(steps):
                u = u0 + (u1 - u0) * (s / steps)
                p = curve.Value(u)
                pt2 = project(float(p.X()), float(p.Y()), float(p.Z()))
                if not points or math.hypot(pt2["x"] - points[-1]["x"], pt2["y"] - points[-1]["y"]) > 1e-4:
                    points.append(pt2)
        exp.Next()

    if len(points) >= 2:
        if math.hypot(points[0]["x"] - points[-1]["x"], points[0]["y"] - points[-1]["y"]) < 1e-4:
            points.pop()
    return points


def _loop_abs_area(pts: list[dict[str, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    s = sum(
        pts[i]["x"] * pts[(i + 1) % n]["y"] - pts[(i + 1) % n]["x"] * pts[i]["y"]
        for i in range(n)
    )
    return abs(s) * 0.5


def extract_face_loops(body: BodyResult, face_ref: TopoRef) -> dict[str, Any]:
    """Extract outer contour + inner loops + material thickness for a planar face (SLD-F08).

    Raises NonPlanarFaceError if the selected face is curved / non-planar.
    """
    if face_ref.entity_type != "face":
        raise KernelError(f"'{face_ref.canonical}' is not a face.")
    res = body.registry.resolve(face_ref)
    if not res.ok or res.shape is None:
        raise KernelError(f"Face ref '{face_ref.canonical}' cannot be resolved ({res.status}).")
    face = TopoDS.Face(res.shape)
    is_planar, loop_count, normal, centroid, area = face_properties(face)
    if not is_planar:
        raise NonPlanarFaceError(
            f"Face '{face_ref.canonical}' is non-planar and cannot be exported as a flat DXF contour."
        )

    surf = BRepAdaptor_Surface(face, True)
    pln = surf.Plane()
    loc = pln.Location()
    xd = pln.XAxis().Direction()
    yd = pln.YAxis().Direction()
    origin = (float(loc.X()), float(loc.Y()), float(loc.Z()))
    x_dir = (float(xd.X()), float(xd.Y()), float(xd.Z()))
    y_dir = (float(yd.X()), float(yd.Y()), float(yd.Z()))

    outer_wire = BRepTools.OuterWire_s(face)
    outer_pts = _wire_to_2d_loop(outer_wire, face, origin, x_dir, y_dir)

    inner_loops: list[list[dict[str, float]]] = []
    w_exp = TopExp_Explorer(face, TopAbs_WIRE)
    seen_wires: list[Any] = []
    while w_exp.More():
        w = TopoDS.Wire(w_exp.Current())
        if not any(w.IsSame(prev) for prev in seen_wires):
            seen_wires.append(w)
            if not w.IsSame(outer_wire):
                pts = _wire_to_2d_loop(w, face, origin, x_dir, y_dir)
                if len(pts) >= 3:
                    inner_loops.append(pts)
        w_exp.Next()

    # Estimate sheet thickness along face normal from body bbox projection
    nx, ny, nz = normal
    bb = body.bbox
    sx, sy, sz = bb.size
    thickness = abs(nx) * sx + abs(ny) * sy + abs(nz) * sz

    # Sort inner loops deterministically by centroid
    inner_loops.sort(
        key=lambda lp: (
            round(sum(p["x"] for p in lp) / len(lp), 2),
            round(sum(p["y"] for p in lp) / len(lp), 2),
        )
    )

    return {
        "faceRef": face_ref.to_dict(),
        "isPlanar": True,
        "loopCount": 1 + len(inner_loops),
        "rawWireCount": loop_count,
        "outerLoop": outer_pts,
        "innerLoops": inner_loops,
        "outerAreaMm2": round(_loop_abs_area(outer_pts), 3),
        "faceAreaMm2": round(area, 3),
        "thicknessMm": round(thickness, 4),
        "normal": [round(v, 5) for v in normal],
        "centroid": [round(v, 4) for v in centroid],
        "units": "mm",
    }


def export_face_dxf(body: BodyResult, face_ref: TopoRef, out_path: Path) -> dict[str, Any]:
    """Export planar face loops to R2010 DXF in mm with OUTER_CONTOUR & INNER_CUTOUTS layers."""
    loops = extract_face_loops(body, face_ref)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # millimeters
    doc.layers.add("OUTER_CONTOUR", color=1)  # Red / standard laser cut outer
    doc.layers.add("INNER_CUTOUTS", color=5)  # Blue / inner holes
    doc.layers.add("METADATA", color=8)

    msp = doc.modelspace()
    outer_xy = [(p["x"], p["y"]) for p in loops["outerLoop"]]
    msp.add_lwpolyline(outer_xy, close=True, dxfattribs={"layer": "OUTER_CONTOUR"})
    for inner in loops["innerLoops"]:
        inner_xy = [(p["x"], p["y"]) for p in inner]
        msp.add_lwpolyline(inner_xy, close=True, dxfattribs={"layer": "INNER_CUTOUTS"})

    # Store thickness & face ref in DXF custom header properties (valid R2010 metadata)
    doc.header.custom_vars.append("OPENSOLID_FACE", face_ref.canonical)
    doc.header.custom_vars.append("OPENSOLID_THICKNESS_MM", str(loops["thicknessMm"]))
    doc.header.custom_vars.append("OPENSOLID_LOOP_COUNT", str(loops["loopCount"]))
    doc.saveas(str(out_path))

    # Verify re-read via ezdxf
    check_doc = ezdxf.readfile(str(out_path))
    cmsp = check_doc.modelspace()
    outer_read = sum(1 for e in cmsp if e.dxf.layer == "OUTER_CONTOUR")
    inner_read = sum(1 for e in cmsp if e.dxf.layer == "INNER_CUTOUTS")
    return {
        **loops,
        "dxfPath": str(out_path),
        "dxfVersion": check_doc.dxfversion,
        "verifiedOuterCount": outer_read,
        "verifiedInnerCount": inner_read,
    }


def export_face_dxf_bytes(body: BodyResult, face_ref: TopoRef) -> tuple[bytes, dict[str, Any]]:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "contour.dxf"
        meta = export_face_dxf(body, face_ref, p)
        meta.pop("dxfPath", None)
        return p.read_bytes(), meta
