"""OpenCASCADE (OCCT 8.0) B-Rep solid modeling kernel wrapper (SLD-F02, SLD-N01).

Operations:
- extrude (boss/pad on datum plane or planar face ref)
- cut (blind or through_all)
- revolve (closed 2D profile around an axis)
- fillet (edge ref list)
- chamfer (edge ref list)
- face_split (explicitly splits a referenced face into two via BRepAlgoAPI_Splitter)

All canonical internal linear units are millimeters (mm).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Splitter
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_Transform,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.collections import (
    IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeAncestorsMap,
)
from OCP.collections import (
    IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeIndexedMap,
)
from OCP.collections import List_TopoDS_Shape
from OCP.GC import GC_MakeCircle
from OCP.GeomAbs import GeomAbs_Plane
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Edge, TopoDS_Face, TopoDS_Shape, TopoDS_Wire

from app.cad.topo_naming import TopoRef, TopoRegistry

MODEL_LINEAR_TOL_MM = 0.01
MESH_LINEAR_DEFLECTION = 0.1
MESH_ANGULAR_DEFLECTION = 0.25


class KernelError(RuntimeError):
    """Raised when an OCCT solid operation fails or produces invalid geometry."""


@dataclass
class BBox:
    xmin: float
    ymin: float
    zmin: float
    xmax: float
    ymax: float
    zmax: float

    @property
    def size(self) -> tuple[float, float, float]:
        return (self.xmax - self.xmin, self.ymax - self.ymin, self.zmax - self.zmin)

    @property
    def centroid(self) -> tuple[float, float, float]:
        return (
            0.5 * (self.xmin + self.xmax),
            0.5 * (self.ymin + self.ymax),
            0.5 * (self.zmin + self.zmax),
        )

    def overlaps(self, other: BBox, tol: float = 0.0) -> bool:
        return not (
            self.xmax < other.xmin - tol
            or self.xmin > other.xmax + tol
            or self.ymax < other.ymin - tol
            or self.ymin > other.ymax + tol
            or self.zmax < other.zmin - tol
            or self.zmin > other.zmax + tol
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "xmin": round(self.xmin, 4),
            "ymin": round(self.ymin, 4),
            "zmin": round(self.zmin, 4),
            "xmax": round(self.xmax, 4),
            "ymax": round(self.ymax, 4),
            "zmax": round(self.zmax, 4),
        }


@dataclass
class FaceSummary:
    topo_ref: TopoRef
    is_planar: bool
    loop_count: int
    normal: tuple[float, float, float]
    centroid: tuple[float, float, float]
    area_mm2: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "topoRef": self.topo_ref.to_dict(),
            "isPlanar": self.is_planar,
            "loopCount": self.loop_count,
            "normal": [round(v, 5) for v in self.normal],
            "centroid": [round(v, 4) for v in self.centroid],
            "areaMm2": round(self.area_mm2, 3),
        }


@dataclass
class EdgeSummary:
    topo_ref: TopoRef
    length_mm: float
    midpoint: tuple[float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "topoRef": self.topo_ref.to_dict(),
            "lengthMm": round(self.length_mm, 4),
            "midpoint": [round(v, 4) for v in self.midpoint],
        }


@dataclass
class BodyResult:
    body_id: str
    shape: TopoDS_Shape
    registry: TopoRegistry
    volume_mm3: float
    surface_area_mm2: float
    bbox: BBox
    solid_count: int
    shell_count: int
    face_count: int
    edge_count: int
    is_closed: bool
    open_edge_count: int
    is_valid: bool
    face_summaries: list[FaceSummary] = field(default_factory=list)
    edge_summaries: list[EdgeSummary] = field(default_factory=list)
    metrics_computed: bool = True

    def to_metrics_dict(self) -> dict[str, Any]:
        return {
            "bodyId": self.body_id,
            "volumeMm3": round(self.volume_mm3, 4),
            "surfaceAreaMm2": round(self.surface_area_mm2, 4),
            "bbox": self.bbox.to_dict(),
            "solidCount": self.solid_count,
            "shellCount": self.shell_count,
            "faceCount": self.face_count,
            "edgeCount": self.edge_count,
            "isClosed": self.is_closed,
            "openEdgeCount": self.open_edge_count,
            "isValid": self.is_valid,
            "faces": [f.to_dict() for f in self.face_summaries],
            "edges": [e.to_dict() for e in self.edge_summaries],
        }


def compute_bbox(shape: TopoDS_Shape) -> BBox:
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box)
    if box.IsVoid():
        return BBox(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    pmin = box.CornerMin()
    pmax = box.CornerMax()
    return BBox(
        float(pmin.X()), float(pmin.Y()), float(pmin.Z()),
        float(pmax.X()), float(pmax.Y()), float(pmax.Z()),
    )


def compute_volume(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(abs(props.Mass()))


def compute_surface_area(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(abs(props.Mass()))


def _count_entities(shape: TopoDS_Shape, kind: Any) -> int:
    smap = ShapeIndexedMap()
    TopExp.MapShapes_s(shape, kind, smap)
    return int(smap.Extent())


def _iter_unique_faces(shape: TopoDS_Shape) -> list[TopoDS_Face]:
    smap = ShapeIndexedMap()
    TopExp.MapShapes_s(shape, TopAbs_FACE, smap)
    return [TopoDS.Face(smap.FindKey(i)) for i in range(1, smap.Extent() + 1)]


def _iter_unique_edges(shape: TopoDS_Shape) -> list[TopoDS_Edge]:
    smap = ShapeIndexedMap()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, smap)
    return [TopoDS.Edge(smap.FindKey(i)) for i in range(1, smap.Extent() + 1)]


def check_closed_manifold(shape: TopoDS_Shape) -> tuple[bool, int]:
    """Return (is_closed, open_edge_count) using edge-to-face adjacency."""
    ef_map = ShapeAncestorsMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, ef_map)
    open_edges = 0
    for i in range(1, ef_map.Extent() + 1):
        edge = TopoDS.Edge(ef_map.FindKey(i))
        if BRep_Tool.Degenerated_s(edge):
            continue
        faces_list = ef_map.FindFromIndex(i)
        if faces_list.Extent() < 2:
            open_edges += 1
    solid_count = _count_entities(shape, TopAbs_SOLID)
    is_closed = solid_count >= 1 and open_edges == 0
    return is_closed, open_edges


def face_properties(face: TopoDS_Face) -> tuple[bool, int, tuple[float, float, float], tuple[float, float, float], float]:
    """Return (is_planar, loop_count, normal, centroid, area_mm2)."""
    surf = BRepAdaptor_Surface(face, True)
    is_planar = surf.GetType() == GeomAbs_Plane
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    area = float(abs(props.Mass()))
    cm = props.CentreOfMass()
    centroid = (float(cm.X()), float(cm.Y()), float(cm.Z()))

    if is_planar:
        pln = surf.Plane()
        d = pln.Axis().Direction()
        nx, ny, nz = float(d.X()), float(d.Y()), float(d.Z())
        # Respect face orientation
        from OCP.TopAbs import TopAbs_REVERSED

        if face.Orientation() == TopAbs_REVERSED:
            nx, ny, nz = -nx, -ny, -nz
        normal = (nx, ny, nz)
    else:
        normal = (0.0, 0.0, 1.0)

    # Count distinct wires (loops) on the face
    from OCP.TopAbs import TopAbs_WIRE

    w_exp = TopExp_Explorer(face, TopAbs_WIRE)
    wires: list[Any] = []
    while w_exp.More():
        w = w_exp.Current()
        if not any(w.IsSame(prev) for prev in wires):
            wires.append(w)
        w_exp.Next()
    loop_count = len(wires)
    return is_planar, loop_count, normal, centroid, area


def _edge_properties(edge: TopoDS_Edge) -> tuple[float, tuple[float, float, float]]:
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    length = float(abs(props.Mass()))
    if BRep_Tool.Degenerated_s(edge):
        return 0.0, (0.0, 0.0, 0.0)
    curve = BRepAdaptor_Curve(edge)
    mid_u = 0.5 * (curve.FirstParameter() + curve.LastParameter())
    p = curve.Value(mid_u)
    return length, (float(p.X()), float(p.Y()), float(p.Z()))


def _plane_frame(
    origin: tuple[float, float, float],
    normal: tuple[float, float, float],
    x_dir: tuple[float, float, float] | None = None,
) -> gp_Ax2:
    orig_pt = gp_Pnt(origin[0], origin[1], origin[2])
    n_vec = gp_Dir(normal[0], normal[1], normal[2])
    if x_dir is not None:
        return gp_Ax2(orig_pt, n_vec, gp_Dir(x_dir[0], x_dir[1], x_dir[2]))
    return gp_Ax2(orig_pt, n_vec)


def _to_world(ax: gp_Ax2, u: float, v: float) -> gp_Pnt:
    o = ax.Location()
    xd = ax.XDirection()
    yd = ax.YDirection()
    return gp_Pnt(
        o.X() + u * xd.X() + v * yd.X(),
        o.Y() + u * xd.Y() + v * yd.Y(),
        o.Z() + u * xd.Z() + v * yd.Z(),
    )


def build_wire_from_profile(profile: dict[str, Any], plane_ax: gp_Ax2) -> TopoDS_Wire:
    """Create an OCCT TopoDS_Wire from a 2D profile dict (rect, polygon, or circle)."""
    kind = profile.get("kind", "rect")
    if kind == "circle":
        cx, cy = profile.get("center", [0.0, 0.0])
        r = float(profile["radius"])
        if r <= 0:
            raise KernelError("Circle radius must be > 0.")
        c_origin = _to_world(plane_ax, float(cx), float(cy))
        c_ax = gp_Ax2(c_origin, plane_ax.Direction(), plane_ax.XDirection())
        circle = GC_MakeCircle(c_ax, r).Value()
        edge = BRepBuilderAPI_MakeEdge(circle).Edge()
        return BRepBuilderAPI_MakeWire(edge).Wire()

    if kind == "rect":
        w = float(profile["width"])
        h = float(profile["height"])
        ox = float(profile.get("x", 0.0))
        oy = float(profile.get("y", 0.0))
        if w <= 0 or h <= 0:
            raise KernelError("Rectangle width and height must be > 0.")
        verts = [(ox, oy), (ox + w, oy), (ox + w, oy + h), (ox, oy + h)]
    elif kind == "polygon":
        raw_verts = profile["vertices"]
        if len(raw_verts) < 3:
            raise KernelError("Polygon profile requires at least 3 vertices.")
        verts = [(float(p[0]), float(p[1])) for p in raw_verts]
    else:
        raise KernelError(f"Unsupported profile kind: {kind}")

    wb = BRepBuilderAPI_MakeWire()
    n = len(verts)
    for i in range(n):
        p1 = _to_world(plane_ax, verts[i][0], verts[i][1])
        p2 = _to_world(plane_ax, verts[(i + 1) % n][0], verts[(i + 1) % n][1])
        if p1.Distance(p2) < 1e-7:
            continue
        wb.Add(BRepBuilderAPI_MakeEdge(p1, p2).Edge())
    if not wb.IsDone():
        raise KernelError("Failed to construct closed wire from profile.")
    return wb.Wire()


def build_face_from_profile(profile: dict[str, Any], plane_ax: gp_Ax2) -> TopoDS_Face:
    wire = build_wire_from_profile(profile, plane_ax)
    mf = BRepBuilderAPI_MakeFace(wire, True)
    if not mf.IsDone():
        raise KernelError("Failed to construct planar face from profile wire.")
    return mf.Face()


def _semantic_face_key_for_box_normal(
    normal: tuple[float, float, float], prefix: str = ""
) -> str:
    nx, ny, nz = normal
    p = f"{prefix}" if prefix else ""
    if nz > 0.99:
        return f"{p}top"
    if nz < -0.99:
        return f"{p}bottom"
    if nx > 0.99:
        return f"{p}right"
    if nx < -0.99:
        return f"{p}left"
    if ny > 0.99:
        return f"{p}back"
    if ny < -0.99:
        return f"{p}front"
    return f"{p}face"


def _rebuild_summaries_and_registry(
    shape: TopoDS_Shape,
    feature_id: str,
    prev_registry: TopoRegistry | None,
    op: Any | None = None,
    preserve_exact_keys: bool = True,
) -> tuple[TopoRegistry, list[FaceSummary], list[EdgeSummary]]:
    """Build updated TopoRegistry and face/edge summaries using OCCT op history.

    If `op` splits any previously registered face into > 1 modified faces, marks the old
    TopoRef as SPLIT with explicit candidate refs (NEVER selecting by centroid proximity).
    """
    new_reg = TopoRegistry()
    faces = _iter_unique_faces(shape)
    edges = _iter_unique_edges(shape)

    assigned_face_keys: dict[int, TopoRef] = {}
    used_canonicals: set[str] = set()

    # Step 1: Carry forward existing face keys via OCCT history (IsDeleted / Modified)
    if prev_registry is not None and op is not None:
        for rec in prev_registry.all_records():
            if rec.ref.entity_type != "face":
                continue
            if rec.status in ("SPLIT", "DELETED"):
                # Carry forward unresolved tombstone state until explicitly rebound/cleared
                if rec.status == "SPLIT":
                    new_reg.mark_split(rec.ref, rec.candidates, rec.reason)
                else:
                    new_reg.mark_deleted(rec.ref, rec.reason)
                continue
            old_shape = prev_registry.get_shape(rec.ref)
            if old_shape is None:
                continue
            if op.IsDeleted(old_shape):
                new_reg.mark_deleted(rec.ref)
                continue
            mod_list = op.Modified(old_shape)
            matched_indices: list[int] = []
            if mod_list.Extent() > 0:
                for ms in mod_list:
                    for idx, f in enumerate(faces):
                        if f.IsSame(ms) and idx not in matched_indices:
                            matched_indices.append(idx)
            else:
                # Unmodified face may survive directly with IsSame
                for idx, f in enumerate(faces):
                    if f.IsSame(old_shape):
                        matched_indices.append(idx)
                        break

            if len(matched_indices) == 0:
                new_reg.mark_deleted(rec.ref)
            elif len(matched_indices) == 1:
                idx = matched_indices[0]
                if preserve_exact_keys and idx not in assigned_face_keys:
                    assigned_face_keys[idx] = rec.ref
                    used_canonicals.add(rec.ref.canonical)
            else:
                # SPLIT FACE (SLD-N01): Assign deterministic child refs and mark old ref SPLIT
                # Sort deterministically by (centroid.x, centroid.y, centroid.z) purely for stable
                # naming — NEVER pick one as the winner!
                sorted_idxs = sorted(
                    matched_indices,
                    key=lambda i: tuple(round(v, 3) for v in face_properties(faces[i])[3]),
                )
                cand_refs: list[TopoRef] = []
                for part_no, idx in enumerate(sorted_idxs):
                    child_ref = TopoRef(
                        feature_id=feature_id,
                        local_key=f"{rec.ref.local_key}_split_{part_no}",
                        entity_type="face",
                    )
                    assigned_face_keys[idx] = child_ref
                    used_canonicals.add(child_ref.canonical)
                    cand_refs.append(child_ref)
                new_reg.mark_split(
                    rec.ref,
                    cand_refs,
                    (
                        f"Support face '{rec.ref.canonical}' was split into "
                        f"{len(cand_refs)} faces by feature '{feature_id}'. "
                        "Select the target face explicitly to rebind."
                    ),
                )

    # Step 2: Assign semantic keys to newly generated faces
    face_summaries: list[FaceSummary] = []
    # Sort unassigned faces deterministically for repeatable local keys
    unassigned_idxs = [i for i in range(len(faces)) if i not in assigned_face_keys]
    unassigned_props = {i: face_properties(faces[i]) for i in unassigned_idxs}
    unassigned_idxs.sort(
        key=lambda i: (
            round(unassigned_props[i][2][2], 2),
            round(unassigned_props[i][3][2], 2),
            round(unassigned_props[i][3][0], 2),
            round(unassigned_props[i][3][1], 2),
        )
    )
    key_counter: dict[str, int] = {}
    for idx in unassigned_idxs:
        is_planar, _, normal, _, _ = unassigned_props[idx]
        if is_planar:
            base = _semantic_face_key_for_box_normal(normal)
        else:
            base = "curved"
        seq = key_counter.get(base, 0)
        key_counter[base] = seq + 1
        candidate_key = base if seq == 0 else f"{base}_{seq}"
        tref = TopoRef(feature_id=feature_id, local_key=candidate_key, entity_type="face")
        while tref.canonical in used_canonicals:
            seq = key_counter[base]
            key_counter[base] = seq + 1
            tref = TopoRef(
                feature_id=feature_id, local_key=f"{base}_{seq}", entity_type="face"
            )
        assigned_face_keys[idx] = tref
        used_canonicals.add(tref.canonical)

    for idx, f in enumerate(faces):
        tref = assigned_face_keys[idx]
        is_planar, loop_count, normal, centroid, area = face_properties(f)
        new_reg.register(tref, f, shape_index=idx)
        face_summaries.append(
            FaceSummary(
                topo_ref=tref,
                is_planar=is_planar,
                loop_count=loop_count,
                normal=normal,
                centroid=centroid,
                area_mm2=area,
            )
        )

    # Sort face summaries deterministically by canonical key
    face_summaries.sort(key=lambda fs: fs.topo_ref.canonical)

    # Step 3: Register edges deterministically (preserve old edges if same shape, else assign)
    edge_summaries: list[EdgeSummary] = []
    old_edges_by_shape: list[tuple[Any, TopoRef]] = []
    if prev_registry is not None:
        for rec in prev_registry.all_records():
            if rec.ref.entity_type == "edge" and rec.status == "ACTIVE":
                s = prev_registry.get_shape(rec.ref)
                if s is not None:
                    old_edges_by_shape.append((s, rec.ref))

    edge_used: set[str] = set()
    edge_items: list[tuple[TopoDS_Edge, float, tuple[float, float, float]]] = [
        (e, *_edge_properties(e)) for e in edges
    ]
    edge_items.sort(key=lambda item: (round(item[2][2], 3), round(item[2][0], 3), round(item[2][1], 3)))
    new_edge_seq = 0
    for idx, (e, length, mid) in enumerate(edge_items):
        matched_ref: TopoRef | None = None
        for old_s, oref in old_edges_by_shape:
            if e.IsSame(old_s) and oref.canonical not in edge_used:
                matched_ref = oref
                break
        if matched_ref is None:
            matched_ref = TopoRef(
                feature_id=feature_id, local_key=f"e_{new_edge_seq}", entity_type="edge"
            )
            new_edge_seq += 1
        edge_used.add(matched_ref.canonical)
        new_reg.register(matched_ref, e, shape_index=idx)
        edge_summaries.append(
            EdgeSummary(topo_ref=matched_ref, length_mm=length, midpoint=mid)
        )

    return new_reg, face_summaries, edge_summaries


def wrap_body_result(
    body_id: str,
    shape: TopoDS_Shape,
    feature_id: str,
    prev_registry: TopoRegistry | None = None,
    op: Any | None = None,
    compute_metrics: bool = True,
) -> BodyResult:
    bbox = compute_bbox(shape)
    if not compute_metrics:
        return BodyResult(
            body_id=body_id,
            shape=shape,
            registry=prev_registry if prev_registry is not None else TopoRegistry(),
            volume_mm3=0.0,
            surface_area_mm2=0.0,
            bbox=bbox,
            solid_count=1,
            shell_count=1,
            face_count=0,
            edge_count=0,
            is_closed=True,
            open_edge_count=0,
            is_valid=True,
            face_summaries=[],
            edge_summaries=[],
            metrics_computed=False,
        )
    new_reg, face_sums, edge_sums = _rebuild_summaries_and_registry(
        shape, feature_id, prev_registry, op=op
    )
    is_closed, open_edges = check_closed_manifold(shape)
    analyzer = BRepCheck_Analyzer(shape, True)
    return BodyResult(
        body_id=body_id,
        shape=shape,
        registry=new_reg,
        volume_mm3=compute_volume(shape),
        surface_area_mm2=compute_surface_area(shape),
        bbox=bbox,
        solid_count=_count_entities(shape, TopAbs_SOLID),
        shell_count=_count_entities(shape, TopAbs_SHELL),
        face_count=len(face_sums),
        edge_count=len(edge_sums),
        is_closed=is_closed,
        open_edge_count=open_edges,
        is_valid=bool(analyzer.IsValid()),
        face_summaries=face_sums,
        edge_summaries=edge_sums,
    )


def make_box_body(
    body_id: str,
    feature_id: str,
    width: float,
    depth: float,
    height: float,
    origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> BodyResult:
    """Create a box solid (used for fixtures, tests, and fast benchmarks)."""
    box = BRepPrimAPI_MakeBox(
        gp_Pnt(origin[0], origin[1], origin[2]),
        width,
        depth,
        height,
    )
    box.Build()
    if not box.IsDone():
        raise KernelError("Box creation failed.")
    return wrap_body_result(body_id, box.Shape(), feature_id)


def op_extrude(
    body_id: str,
    feature_id: str,
    profile: dict[str, Any],
    distance_mm: float,
    plane_origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
    plane_normal: tuple[float, float, float] = (0.0, 0.0, 1.0),
    base_body: BodyResult | None = None,
    operation: str = "add",
    compute_metrics: bool = True,
) -> BodyResult:
    if distance_mm <= 0:
        raise KernelError("Extrusion distance must be > 0 mm.")
    ax = _plane_frame(plane_origin, plane_normal)
    face = build_face_from_profile(profile, ax)
    vec = gp_Vec(
        plane_normal[0] * distance_mm,
        plane_normal[1] * distance_mm,
        plane_normal[2] * distance_mm,
    )
    prism = BRepPrimAPI_MakePrism(face, vec)
    prism.Build()
    if not prism.IsDone():
        raise KernelError(f"Extrude failed for feature '{feature_id}'.")
    tool = prism.Shape()
    if base_body is None:
        return wrap_body_result(body_id, tool, feature_id, compute_metrics=compute_metrics)
    if operation == "cut":
        op = BRepAlgoAPI_Cut(base_body.shape, tool)
    else:
        op = BRepAlgoAPI_Fuse(base_body.shape, tool)
    op.Build()
    if not op.IsDone():
        raise KernelError(f"Boolean {operation} failed in extrude '{feature_id}'.")
    return wrap_body_result(
        body_id,
        op.Shape(),
        feature_id,
        prev_registry=base_body.registry,
        op=op,
        compute_metrics=compute_metrics,
    )


def op_cut(
    body_id: str,
    feature_id: str,
    base_body: BodyResult,
    profile: dict[str, Any],
    depth_mm: float | None = None,
    through_all: bool = True,
    plane_origin: tuple[float, float, float] | None = None,
    plane_normal: tuple[float, float, float] = (0.0, 0.0, 1.0),
    compute_metrics: bool = True,
) -> BodyResult:
    """Cut a profile through or into base_body."""
    bb = base_body.bbox
    sx, sy, sz = bb.size
    diag = math.sqrt(sx * sx + sy * sy + sz * sz) + 10.0
    if plane_origin is None:
        # Start slightly below zmin for reliable through_all boolean cut
        if through_all:
            plane_origin = (0.0, 0.0, bb.zmin - 1.0)
            cut_dist = sz + 2.0
        else:
            plane_origin = (0.0, 0.0, bb.zmax)
            cut_dist = -(float(depth_mm or 1.0))
    else:
        cut_dist = diag if through_all else float(depth_mm or 1.0)

    ax = _plane_frame(plane_origin, plane_normal)
    face = build_face_from_profile(profile, ax)
    vec = gp_Vec(
        plane_normal[0] * cut_dist,
        plane_normal[1] * cut_dist,
        plane_normal[2] * cut_dist,
    )
    prism = BRepPrimAPI_MakePrism(face, vec)
    prism.Build()
    if not prism.IsDone():
        raise KernelError(f"Cut tool prism failed for '{feature_id}'.")
    cut_op = BRepAlgoAPI_Cut(base_body.shape, prism.Shape())
    cut_op.Build()
    if not cut_op.IsDone():
        raise KernelError(f"Boolean cut failed for '{feature_id}'.")
    return wrap_body_result(
        body_id,
        cut_op.Shape(),
        feature_id,
        prev_registry=base_body.registry,
        op=cut_op,
        compute_metrics=compute_metrics,
    )


def build_cut_tool_shape(
    base_bbox: BBox,
    profile: dict[str, Any],
    depth_mm: float | None = None,
    through_all: bool = True,
    plane_origin: tuple[float, float, float] | None = None,
    plane_normal: tuple[float, float, float] = (0.0, 0.0, 1.0),
) -> TopoDS_Shape:
    """Build the prism tool solid for a boolean cut against base_bbox."""
    sx, sy, sz = base_bbox.size
    diag = math.sqrt(sx * sx + sy * sy + sz * sz) + 10.0
    if plane_origin is None:
        if through_all:
            plane_origin = (0.0, 0.0, base_bbox.zmin - 1.0)
            cut_dist = sz + 2.0
        else:
            plane_origin = (0.0, 0.0, base_bbox.zmax)
            cut_dist = -(float(depth_mm or 1.0))
    else:
        cut_dist = diag if through_all else float(depth_mm or 1.0)

    ax = _plane_frame(plane_origin, plane_normal)
    face = build_face_from_profile(profile, ax)
    vec = gp_Vec(
        plane_normal[0] * cut_dist,
        plane_normal[1] * cut_dist,
        plane_normal[2] * cut_dist,
    )
    prism = BRepPrimAPI_MakePrism(face, vec)
    prism.Build()
    if not prism.IsDone():
        raise KernelError("Cut tool prism failed.")
    return prism.Shape()


def op_cut_batch(
    body_id: str,
    feature_id: str,
    base_body: BodyResult,
    tool_shapes: list[TopoDS_Shape],
    compute_metrics: bool = True,
) -> BodyResult:
    """Exact multi-tool OCCT boolean cut (O(N) instead of O(N^2) sequential cuts)."""
    if not tool_shapes:
        return base_body
    args = List_TopoDS_Shape()
    args.Append(base_body.shape)
    tools = List_TopoDS_Shape()
    for t in tool_shapes:
        tools.Append(t)
    cut_op = BRepAlgoAPI_Cut()
    cut_op.SetArguments(args)
    cut_op.SetTools(tools)
    cut_op.Build()
    if not cut_op.IsDone():
        raise KernelError(f"Batched boolean cut failed for '{feature_id}'.")
    return wrap_body_result(
        body_id,
        cut_op.Shape(),
        feature_id,
        prev_registry=base_body.registry,
        op=cut_op,
        compute_metrics=compute_metrics,
    )


def op_revolve(
    body_id: str,
    feature_id: str,
    profile: dict[str, Any],
    axis_origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
    axis_dir: tuple[float, float, float] = (0.0, 0.0, 1.0),
    angle_deg: float = 360.0,
    plane_origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
    plane_normal: tuple[float, float, float] = (0.0, -1.0, 0.0),
    base_body: BodyResult | None = None,
) -> BodyResult:
    if angle_deg <= 0 or angle_deg > 360.0:
        raise KernelError("Revolve angle must be in (0, 360] degrees.")
    ax = _plane_frame(plane_origin, plane_normal, x_dir=(1.0, 0.0, 0.0))
    face = build_face_from_profile(profile, ax)
    rev_ax = gp_Ax1(
        gp_Pnt(axis_origin[0], axis_origin[1], axis_origin[2]),
        gp_Dir(axis_dir[0], axis_dir[1], axis_dir[2]),
    )
    rev = BRepPrimAPI_MakeRevol(face, rev_ax, math.radians(angle_deg))
    rev.Build()
    if not rev.IsDone():
        raise KernelError(f"Revolve failed for '{feature_id}'.")
    shape = rev.Shape()
    if base_body is None:
        return wrap_body_result(body_id, shape, feature_id)
    fuse = BRepAlgoAPI_Fuse(base_body.shape, shape)
    fuse.Build()
    if not fuse.IsDone():
        raise KernelError(f"Fuse after revolve failed for '{feature_id}'.")
    return wrap_body_result(
        body_id, fuse.Shape(), feature_id, prev_registry=base_body.registry, op=fuse
    )


def op_fillet(
    body_id: str,
    feature_id: str,
    base_body: BodyResult,
    radius_mm: float,
    edge_refs: list[TopoRef] | None = None,
) -> BodyResult:
    if radius_mm <= 0:
        raise KernelError("Fillet radius must be > 0 mm.")
    mk = BRepFilletAPI_MakeFillet(base_body.shape)
    if edge_refs:
        for eref in edge_refs:
            resolved = base_body.registry.resolve(eref)
            if not resolved.ok or resolved.shape is None:
                raise KernelError(f"Fillet edge ref broken: {resolved.reason}")
            mk.Add(radius_mm, TopoDS.Edge(resolved.shape))
    else:
        # Default: apply to top vertical corner edges or all edges safely if none given
        for e in _iter_unique_edges(base_body.shape):
            mk.Add(radius_mm, e)
    mk.Build()
    if not mk.IsDone():
        raise KernelError(f"Fillet failed for '{feature_id}' (radius={radius_mm} mm).")
    return wrap_body_result(
        body_id, mk.Shape(), feature_id, prev_registry=base_body.registry, op=mk
    )


def op_chamfer(
    body_id: str,
    feature_id: str,
    base_body: BodyResult,
    distance_mm: float,
    face_ref: TopoRef | None = None,
    edge_refs: list[TopoRef] | None = None,
) -> BodyResult:
    if distance_mm <= 0:
        raise KernelError("Chamfer distance must be > 0 mm.")
    mk = BRepFilletAPI_MakeChamfer(base_body.shape)
    if face_ref is not None:
        res_f = base_body.registry.resolve(face_ref)
        if not res_f.ok or res_f.shape is None:
            raise KernelError(f"Chamfer support face invalid ({res_f.status}): {res_f.reason}")
        target_face = TopoDS.Face(res_f.shape)
        ef_map = ShapeAncestorsMap()
        TopExp.MapShapesAndAncestors_s(base_body.shape, TopAbs_EDGE, TopAbs_FACE, ef_map)
        _, _, target_n, _, _ = face_properties(target_face)
        e_exp = TopExp_Explorer(target_face, TopAbs_EDGE)
        added = 0
        seen: list[Any] = []
        while e_exp.More():
            e = TopoDS.Edge(e_exp.Current())
            if not any(e.IsSame(prev) for prev in seen) and not BRep_Tool.Degenerated_s(e):
                seen.append(e)
                if ef_map.Contains(e):
                    adj = ef_map.FindFromKey(e)
                    if adj.Extent() != 2:
                        e_exp.Next()
                        continue
                    # Skip coplanar split seam edges (two faces on same plane cannot be chamfered)
                    other_face = None
                    for af in adj:
                        if not af.IsSame(target_face):
                            other_face = TopoDS.Face(af)
                            break
                    if other_face is not None:
                        _, _, other_n, _, _ = face_properties(other_face)
                        dot = abs(
                            target_n[0] * other_n[0]
                            + target_n[1] * other_n[1]
                            + target_n[2] * other_n[2]
                        )
                        if dot > 0.999:
                            e_exp.Next()
                            continue
                mk.Add(distance_mm, distance_mm, e, target_face)
                added += 1
            e_exp.Next()
        if added == 0:
            raise KernelError("Chamfer support face has no valid chamferable edges.")
    elif edge_refs:
        for eref in edge_refs:
            res_e = base_body.registry.resolve(eref)
            if not res_e.ok or res_e.shape is None:
                raise KernelError(f"Chamfer edge ref invalid ({res_e.status}): {res_e.reason}")
            edge_shape = TopoDS.Edge(res_e.shape)
            # Find adjacent face
            ef_map = ShapeAncestorsMap()
            TopExp.MapShapesAndAncestors_s(base_body.shape, TopAbs_EDGE, TopAbs_FACE, ef_map)
            if ef_map.Contains(edge_shape):
                adj = ef_map.FindFromKey(edge_shape)
                if adj.Extent() >= 1:
                    mk.Add(distance_mm, distance_mm, edge_shape, TopoDS.Face(adj.First()))
    else:
        raise KernelError("Chamfer requires face_ref or edge_refs.")

    mk.Build()
    if not mk.IsDone():
        raise KernelError(f"Chamfer failed for '{feature_id}'.")
    return wrap_body_result(
        body_id, mk.Shape(), feature_id, prev_registry=base_body.registry, op=mk
    )


def op_face_split(
    body_id: str,
    feature_id: str,
    base_body: BodyResult,
    target_face_ref: TopoRef,
    split_origin: tuple[float, float, float] | None = None,
    split_normal: tuple[float, float, float] = (1.0, 0.0, 0.0),
) -> BodyResult:
    """Explicitly split a topological face into two faces using BRepAlgoAPI_Splitter (SLD-N01).

    The old face TopoRef is marked SPLIT in the returned registry with both child refs
    listed as candidates. NO centroid-proximity winner is ever selected.
    """
    res = base_body.registry.resolve(target_face_ref)
    if not res.ok or res.shape is None:
        raise KernelError(f"Cannot split missing/unresolved face '{target_face_ref.canonical}'.")
    target_face = TopoDS.Face(res.shape)
    _, _, normal, centroid, _ = face_properties(target_face)
    if split_origin is None:
        split_origin = centroid

    # Build a line edge lying ON the target face perpendicular to split_normal & face normal
    # so BRepAlgoAPI_Splitter splits ONLY that face into 2 coplanar faces on a SINGLE solid!
    import numpy as np

    fn = np.array(normal, dtype=float)
    fn /= np.linalg.norm(fn) or 1.0
    sn = np.array(split_normal, dtype=float)
    sn /= np.linalg.norm(sn) or 1.0
    line_dir = np.cross(fn, sn)
    if np.linalg.norm(line_dir) < 1e-6:
        fallback = np.array([0.0, 1.0, 0.0]) if abs(fn[1]) < 0.9 else np.array([1.0, 0.0, 0.0])
        line_dir = np.cross(fn, fallback)
    line_dir /= np.linalg.norm(line_dir) or 1.0

    bb = base_body.bbox
    span = max(*bb.size, 100.0) * 1.5
    o = np.array(split_origin, dtype=float)
    # Project split_origin onto target_face plane via centroid offset along fn
    fc = np.array(centroid, dtype=float)
    o_on_plane = o - np.dot(o - fc, fn) * fn
    p1 = o_on_plane - line_dir * span
    p2 = o_on_plane + line_dir * span
    split_edge = BRepBuilderAPI_MakeEdge(
        gp_Pnt(float(p1[0]), float(p1[1]), float(p1[2])),
        gp_Pnt(float(p2[0]), float(p2[1]), float(p2[2])),
    ).Edge()

    splitter = BRepAlgoAPI_Splitter()
    args = List_TopoDS_Shape()
    args.Append(base_body.shape)
    tools = List_TopoDS_Shape()
    tools.Append(split_edge)
    splitter.SetArguments(args)
    splitter.SetTools(tools)
    splitter.Build()
    if not splitter.IsDone():
        raise KernelError(f"Face split failed for '{feature_id}'.")

    return wrap_body_result(
        body_id,
        splitter.Shape(),
        feature_id,
        prev_registry=base_body.registry,
        op=splitter,
    )


def transform_shape(shape: TopoDS_Shape, matrix_4x4: Any) -> TopoDS_Shape:
    """Apply a 4x4 numpy rigid transform matrix to a TopoDS_Shape."""
    trsf = gp_Trsf()
    trsf.SetValues(
        float(matrix_4x4[0, 0]), float(matrix_4x4[0, 1]), float(matrix_4x4[0, 2]), float(matrix_4x4[0, 3]),
        float(matrix_4x4[1, 0]), float(matrix_4x4[1, 1]), float(matrix_4x4[1, 2]), float(matrix_4x4[1, 3]),
        float(matrix_4x4[2, 0]), float(matrix_4x4[2, 1]), float(matrix_4x4[2, 2]), float(matrix_4x4[2, 3]),
    )
    return BRepBuilderAPI_Transform(shape, trsf, True).Shape()


def boolean_common_volume(shape_a: TopoDS_Shape, shape_b: TopoDS_Shape) -> tuple[float, BBox]:
    """Return (intersection_volume_mm3, intersection_bbox) for two solid shapes."""
    op = BRepAlgoAPI_Common(shape_a, shape_b)
    op.Build()
    if not op.IsDone():
        return 0.0, BBox(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    inter = op.Shape()
    vol = compute_volume(inter)
    bbox = compute_bbox(inter)
    return vol, bbox


def tessellate_body(
    body: BodyResult,
    linear_deflection: float = MESH_LINEAR_DEFLECTION,
    angular_deflection: float = MESH_ANGULAR_DEFLECTION,
) -> dict[str, Any]:
    """Export Three.js-ready indexed mesh with faceGroups mapped to TopoRef canonical keys."""
    BRepMesh_IncrementalMesh(body.shape, linear_deflection, False, angular_deflection, True)

    vertices: list[float] = []
    normals: list[float] = []
    indices: list[int] = []
    face_groups: list[dict[str, Any]] = []

    for fs in body.face_summaries:
        face_shape = body.registry.get_shape(fs.topo_ref)
        if face_shape is None:
            continue
        face = TopoDS.Face(face_shape)
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        base_idx = len(vertices) // 3
        start_index = len(indices)

        # Nodes are 1-indexed in OCCT
        n_nodes = tri.NbNodes()
        nx, ny, nz = fs.normal
        for i in range(1, n_nodes + 1):
            pt = tri.Node(i).Transformed(trsf)
            vertices.extend([round(float(pt.X()), 4), round(float(pt.Y()), 4), round(float(pt.Z()), 4)])
            normals.extend([round(nx, 4), round(ny, 4), round(nz, 4)])

        from OCP.TopAbs import TopAbs_REVERSED

        reversed_face = face.Orientation() == TopAbs_REVERSED
        n_tris = tri.NbTriangles()
        for t in range(1, n_tris + 1):
            tri_elem = tri.Triangle(t)
            i1, i2, i3 = tri_elem.Get()
            a, b, c = base_idx + i1 - 1, base_idx + i2 - 1, base_idx + i3 - 1
            if reversed_face:
                indices.extend([a, c, b])
            else:
                indices.extend([a, b, c])

        face_groups.append(
            {
                "topoRef": fs.topo_ref.canonical,
                "localKey": fs.topo_ref.local_key,
                "isPlanar": fs.is_planar,
                "loopCount": fs.loop_count,
                "areaMm2": round(fs.area_mm2, 3),
                "normal": [round(v, 4) for v in fs.normal],
                "centroid": [round(v, 3) for v in fs.centroid],
                "startIndex": start_index,
                "count": len(indices) - start_index,
            }
        )

    # Extract crisp B-Rep edge polylines for CAD wireframe rendering
    edge_lines: list[float] = []
    for es in body.edge_summaries:
        eshape = body.registry.get_shape(es.topo_ref)
        if eshape is None:
            continue
        edge = TopoDS.Edge(eshape)
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        steps = 2 if curve.GetType() == 0 else 16  # GeomAbs_Line == 0
        for s in range(steps - 1):
            ua = u0 + (u1 - u0) * (s / (steps - 1))
            ub = u0 + (u1 - u0) * ((s + 1) / (steps - 1))
            pa = curve.Value(ua)
            pb = curve.Value(ub)
            edge_lines.extend(
                [
                    round(float(pa.X()), 4), round(float(pa.Y()), 4), round(float(pa.Z()), 4),
                    round(float(pb.X()), 4), round(float(pb.Y()), 4), round(float(pb.Z()), 4),
                ]
            )

    return {
        "vertices": vertices,
        "normals": normals,
        "indices": indices,
        "faceGroups": face_groups,
        "edgeLines": edge_lines,
        "bbox": body.bbox.to_dict(),
    }
