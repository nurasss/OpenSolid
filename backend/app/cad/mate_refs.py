"""Which physical face an assembly mate was attached to (SLD-F04, SLD-MATES-GUARD).

A face name is only a label. It can be numbered anew after an edit, builds 1.2.0-rc gave names in another way, and a
feature id can be reused. The API therefore returns every face reference with `evidence`: the part, the revision and
history it was selected in, the feature that made the face, and its exact boundary. A mate is solved only on a face
that this evidence proves. Nothing is ever chosen by name, number, order, nearest point or equal area.

Evidence proves a face if
- the history of the part is the same, and exactly one face has the same plane and boundary; or
- the history has changed, the feature that made the face still has the same id, kind and profile, and among its faces
  with that direction exactly one shares area with the selected one, being the same, a trimmed or a grown face.
  Only a cap (the floor of a pocket, the top of a boss) may have moved, along the direction of the feature.
Everything else has to be selected again by the user.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GC import GC_MakeArcOfCircle
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Torus
from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pln, gp_Pnt
from OCP.TopAbs import TopAbs_REVERSED, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Face

from app.cad.kernel import (
    BodyResult,
    FaceSummary,
    compute_surface_area,
    name_new_faces,
)
from app.cad.rebuild_engine import Feature, PartRebuildCache, profile_to_mm, rebuild_part
from app.cad.topo_naming import TopoRef, TopoRegistry

# 2: complete references of the present API, and names proven against every earlier part revision.
# 1: written by 2df61e5, which could also stamp an unproven name while saving, and had some normals inverted.
EVIDENCE_VERSION = 2
KNOWN_VERSIONS = (1, 2)
POSITION_TOL_MM = 1e-4
DIRECTION_TOL = 1e-6
# Sizes along the direction of an extrusion or a cut. They move its caps and change nothing else.
_CAP_PARAMETERS = frozenset({"distance", "height", "depth", "throughAll"})

Vec = tuple[float, float, float]
_DIRECTIONS = {
    "top": [0.0, 0.0, 1.0], "bottom": [0.0, 0.0, -1.0], "right": [1.0, 0.0, 0.0],
    "left": [-1.0, 0.0, 0.0], "back": [0.0, 1.0, 0.0], "front": [0.0, -1.0, 0.0],
}


class MateRefError(ValueError):
    """The face of a mate is not certain. `reason` is a stable code, the text is meant for the user."""

    def __init__(self, reason: str, detail: str, candidates: list[FaceSummary] | None = None) -> None:
        super().__init__(detail)
        self.reason = reason
        self.candidates = candidates or []


# ---------------- Digests ----------------
def _plain(value: Any) -> Any:
    """The same value after any JSON round trip: 10 and 10.0 are equal, -0.0 is 0.0."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return repr(float(value) + 0.0)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    raise ValueError(f"Unexpected value {type(value).__name__}.")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(_plain(value), sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]


def history_digest(features: list[Feature]) -> str:
    """The whole recipe of a body. Two bodies with the same recipe are the same body."""
    return _digest([
        [f.feature_id, f.kind, f.parent_ids, f.parameters, f.unit, f.state == "SUPPRESSED"] for f in features
    ])


def _feature_digest(feature: Feature) -> str:
    """What makes a feature the same one after an edit. A moved or replaced profile is another feature."""
    params = dict(feature.parameters)
    if feature.kind in ("extrude", "cut"):
        params = {k: v for k, v in params.items() if k not in _CAP_PARAMETERS}
        if isinstance(params.get("profile"), dict):
            params["profile"] = profile_to_mm(params["profile"], feature.unit)
        params.setdefault("planeNormal", [0.0, 0.0, 1.0])
        return _digest([feature.feature_id, feature.kind, params])
    return _digest([feature.feature_id, feature.kind, params, feature.unit])


def _cap_axis(feature: Feature) -> Vec | None:
    if feature.kind not in ("extrude", "cut"):
        return None
    # A cut always works along z, whatever its parameters say
    x, y, z = feature.parameters.get("planeNormal", [0.0, 0.0, 1.0]) if feature.kind == "extrude" else (0.0, 0.0, 1.0)
    size = math.sqrt(x * x + y * y + z * z) or 1.0
    return (x / size, y / size, z / size)


def _origins(registry: TopoRegistry) -> dict[str, str]:
    """Split face -> the feature that made the face before the split. Empty text: two faces claim the same name."""
    parent: dict[str, str] = {}
    for rec in registry.all_records():
        if rec.ref.entity_type == "face" and rec.status == "SPLIT":
            for child in rec.candidates:
                parent[child.canonical] = "" if child.canonical in parent else rec.ref.canonical
    out: dict[str, str] = {}
    for ref in registry.active_refs("face"):
        name, seen = ref.canonical, set()
        while name in parent and name not in seen:
            seen.add(name)
            name = parent[name]
        out[ref.canonical] = name.split(":face:", 1)[0]
    return out


# ---------------- Geometry of one face ----------------
def _dot(a: Any, b: Any) -> float:
    return float(sum(x * y for x, y in zip(a, b, strict=True)))


def _xyz(p: Any) -> Vec:
    return (float(p.X()), float(p.Y()), float(p.Z()))


def _near(a: Any, b: Any, tol: float = POSITION_TOL_MM) -> bool:
    return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def _loops(face: TopoDS_Face, origin: Vec, x: Vec, y: Vec) -> list[list[Any]] | None:
    """Boundary in the plane: [cx, cy, r] for a circle, else vertices, with a middle point where an arc starts.

    None if some edge is neither a line nor an arc.
    """
    def flat(p: Any) -> list[float]:
        d = tuple(a - b for a, b in zip(_xyz(p), origin, strict=True))
        return [round(_dot(d, x), 7) + 0.0, round(_dot(d, y), 7) + 0.0]

    outer = BRepTools.OuterWire_s(face)
    wires, found = [outer], TopExp_Explorer(face, TopAbs_WIRE)
    while found.More():
        wire = TopoDS.Wire(found.Current())
        if not any(wire.IsSame(w) for w in wires):
            wires.append(wire)
        found.Next()
    out: list[list[Any]] = []
    for wire in wires:
        loop: list[Any] = []
        steps = BRepTools_WireExplorer(wire, face)
        count = 0
        while steps.More():
            edge = TopoDS.Edge(steps.Current())
            steps.Next()
            if BRep_Tool.Degenerated_s(edge):
                continue
            count += 1
            curve = BRepAdaptor_Curve(edge)
            u0, u1 = curve.FirstParameter(), curve.LastParameter()
            if edge.Orientation() == TopAbs_REVERSED:
                u0, u1 = u1, u0
            if curve.GetType() == GeomAbs_Line:
                loop.append(flat(curve.Value(u0)))
            elif curve.GetType() == GeomAbs_Circle:
                if abs(u1 - u0) > 2 * math.pi - 1e-9:
                    circle = curve.Circle()
                    loop.append([*flat(circle.Location()), round(float(circle.Radius()), 7)])
                else:
                    loop.append([*flat(curve.Value(u0)), *flat(curve.Value(0.5 * (u0 + u1)))])
            else:
                return None
        if count == 1 and len(loop[0]) != 3:
            return None
        out.append(loop[0] if count == 1 else loop)
    return out


def _axis_of(surface: BRepAdaptor_Surface) -> tuple[Vec, Vec, Vec] | None:
    """Point, direction and zero-angle direction of a surface of revolution."""
    kind = surface.GetType()
    if kind == GeomAbs_Cylinder:
        shape = surface.Cylinder()
    elif kind == GeomAbs_Cone:
        shape = surface.Cone()
    elif kind == GeomAbs_Torus:
        shape = surface.Torus()
    else:
        return None
    frame = shape.Position()
    return _xyz(frame.Location()), _xyz(frame.Direction()), _xyz(frame.XDirection())


def _geometry(face: TopoDS_Face, summary: FaceSummary) -> dict[str, Any]:
    out: dict[str, Any] = {
        "centroid": [round(v, 7) + 0.0 for v in summary.centroid],
        "areaMm2": round(summary.area_mm2, 6),
        "loopCount": summary.loop_count,
    }
    surface = BRepAdaptor_Surface(face, True)
    if summary.is_planar:
        frame = surface.Plane().Position()
        origin, x, y = _xyz(frame.Location()), _xyz(frame.XDirection()), _xyz(frame.YDirection())
        return {
            **out, "surface": "plane", "normal": list(summary.normal), "origin": list(origin), "x": list(x), "y": list(y),
            "loops": _loops(face, origin, x, y),
        }
    out["surface"] = f"curved_{int(surface.GetType())}"
    if axis := _axis_of(surface):
        out["axis"] = [list(v) for v in axis]
        out["range"] = [
            round(float(v), 9) for v in
            (surface.FirstUParameter(), surface.LastUParameter(), surface.FirstVParameter(), surface.LastVParameter())
        ]
        if surface.GetType() == GeomAbs_Cylinder:
            out["radius"] = float(surface.Cylinder().Radius())
    return out


def _planar_face(shape: dict[str, Any], shift: float) -> TopoDS_Face | None:
    """The stored boundary as a face, moved along its normal. None if the text does not describe one."""
    normal, origin, x, y = (tuple(map(float, shape[k])) for k in ("normal", "origin", "x", "y"))
    base = tuple(o + shift * n for o, n in zip(origin, normal, strict=True))

    def at(u: float, v: float) -> gp_Pnt:
        return gp_Pnt(*(b + u * a + v * c for b, a, c in zip(base, x, y, strict=True)))

    plane = gp_Pln(gp_Pnt(*base), gp_Dir(*normal))
    face: BRepBuilderAPI_MakeFace | None = None
    for loop in shape["loops"]:
        maker = BRepBuilderAPI_MakeWire()
        if not isinstance(loop[0], list):
            cx, cy, radius = loop
            maker.Add(BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(at(cx, cy), gp_Dir(*normal)), radius)).Edge())
        else:
            for here, after in zip(loop, loop[1:] + loop[:1], strict=True):
                start, end = at(*here[:2]), at(*after[:2])
                if len(here) == 4:
                    maker.Add(BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(start, at(*here[2:]), end).Value()).Edge())
                elif start.Distance(end) > 1e-7:
                    maker.Add(BRepBuilderAPI_MakeEdge(start, end).Edge())
        if not maker.IsDone():
            return None
        wire = maker.Wire()
        if face is None:
            face = BRepBuilderAPI_MakeFace(plane, wire, True)
            continue
        # A hole runs against the outer boundary
        area = compute_surface_area(BRepBuilderAPI_MakeFace(plane, wire, True).Face())
        before = compute_surface_area(face.Face())
        trial = BRepBuilderAPI_MakeFace(face.Face(), wire)
        if abs(compute_surface_area(trial.Face()) - (before - area)) > 1e-6 * (1.0 + before):
            trial = BRepBuilderAPI_MakeFace(face.Face(), TopoDS.Wire(wire.Reversed()))
        face = trial
    if face is None or not face.IsDone():
        return None
    made = face.Face()
    return made if abs(compute_surface_area(made) - float(shape["areaMm2"])) <= _area_tol(shape) else None


def _area_tol(shape: dict[str, Any]) -> float:
    """Rounding of the stored coordinates, not an allowance for differences."""
    return 1e-5 * (1.0 + math.sqrt(abs(float(shape["areaMm2"])))) * max(1, int(shape["loopCount"]))


def _shared_area(shape: dict[str, Any], shift: float, face: TopoDS_Face) -> float | None:
    stored = _planar_face(shape, shift)
    if stored is None:
        return None
    common = BRepAlgoAPI_Common(stored, face)
    return compute_surface_area(common.Shape()) if common.IsDone() else None


def _same_numbers(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["surface"] == b["surface"]
        and a["loopCount"] == b["loopCount"]
        and _near(a["centroid"], b["centroid"])
        and abs(a["areaMm2"] - b["areaMm2"]) <= _area_tol(a)
    )


def _same_face(a: dict[str, Any], b: dict[str, Any], face: TopoDS_Face) -> bool:
    """`a` is stored, `b` and `face` are the present face: the same surface with the same boundary."""
    if not _same_numbers(a, b):
        return False
    if a["surface"] != "plane":
        if ("axis" in a) != ("axis" in b):
            return False
        return "axis" not in a or (_same_axis(a, b) and _near(a["range"], b["range"], 1e-6))
    if not _near(a["normal"], b["normal"], DIRECTION_TOL) or abs(_offset(a, b)) > POSITION_TOL_MM:
        return False
    if a["loops"] is None or b["loops"] is None:
        return a["loops"] is b["loops"]
    shared = _shared_area(a, 0.0, face)
    return shared is not None and abs(shared - b["areaMm2"]) <= _area_tol(a)


def _offset(a: dict[str, Any], b: dict[str, Any]) -> float:
    return _dot([q - p for p, q in zip(a["origin"], b["origin"], strict=True)], a["normal"])


def _same_axis(a: dict[str, Any], b: dict[str, Any]) -> bool:
    (p, d, x), (q, e, z) = a["axis"], b["axis"]
    gap = [v - u for u, v in zip(p, q, strict=True)]
    along = _dot(gap, d)
    aside = math.sqrt(max(0.0, _dot(gap, gap) - along * along))
    return (
        _near(d, e, DIRECTION_TOL) and _near(x, z, DIRECTION_TOL) and aside <= POSITION_TOL_MM
        and abs(a.get("radius", 0.0) - b.get("radius", 0.0)) <= POSITION_TOL_MM
    )


# ---------------- Evidence ----------------
class PartFaces:
    """Faces of one part revision, with what is needed to prove or to find them."""

    def __init__(self, part_id: str, rev: int, features: list[Feature], body: BodyResult) -> None:
        self.part_id, self.rev, self.features, self.body = part_id, rev, features, body
        self.history = history_digest(features)
        self._by_id = {f.feature_id: f for f in features}
        self._origin = _origins(body.registry)
        self._shapes: dict[str, dict[str, Any]] = {}
        self._bodies: dict[str, BodyResult] | None = None

    def bodies(self) -> dict[str, BodyResult]:
        """The body after every feature, with its names."""
        if self._bodies is None:
            cache = PartRebuildCache()
            rebuild_part([Feature.from_dict(f.to_dict()) for f in self.features], cache=cache)
            self._bodies = {fid: body for fid, (_, body) in cache.entries.items()}
        return self._bodies

    def shape(self, face: FaceSummary) -> dict[str, Any]:
        name = face.topo_ref.canonical
        if name not in self._shapes:
            self._shapes[name] = _geometry(self.occt(face), face)
        return self._shapes[name]

    def _shape_as_in(self, version: int, face: FaceSummary) -> dict[str, Any]:
        """The present face in the terms of older evidence."""
        shape = self.shape(face)
        return {**shape, "normal": list(face.normal_before)} if version == 1 and face.normal_before else shape

    def occt(self, face: FaceSummary) -> TopoDS_Face:
        return TopoDS.Face(self.body.registry.get_shape(face.topo_ref))

    def named(self, canonical: str) -> FaceSummary | None:
        return next((f for f in self.body.face_summaries if f.topo_ref.canonical == canonical), None)

    def _twins(self, origin: str, shape: dict[str, Any]) -> list[FaceSummary]:
        """Faces of the same feature that a renumbering could confuse with this one."""
        out = []
        for face in self.body.face_summaries:
            if self._origin.get(face.topo_ref.canonical) != origin:
                continue
            other = self.shape(face)
            if other["surface"] != shape["surface"]:
                continue
            if shape["surface"] == "plane":
                if _near(shape["normal"], other["normal"], DIRECTION_TOL) and abs(_offset(shape, other)) <= POSITION_TOL_MM:
                    out.append(face)
            elif "axis" not in shape or "axis" not in other or _same_axis(shape, other):
                out.append(face)
        return out

    def evidence(self, face: FaceSummary) -> dict[str, Any]:
        shape = self.shape(face)
        origin = self._origin.get(face.topo_ref.canonical, "")
        feature = self._by_id.get(origin)
        out: dict[str, Any] = {
            "v": EVIDENCE_VERSION,
            "partId": self.part_id,
            "rev": self.rev,
            "history": self.history,
            "madeBy": origin,
            "feature": _feature_digest(feature) if feature else "",
            "twins": len(self._twins(origin, shape)) - 1,
            "face": shape,
        }
        out["check"] = _digest([face.topo_ref.canonical, out])
        return out

    def ref(self, face: FaceSummary) -> dict[str, Any]:
        """A complete reference for a new mate."""
        return {**face.topo_ref.to_dict(), "evidence": self.evidence(face)}

    # ---------------- Search ----------------
    def find(self, name: str, evidence: dict[str, Any]) -> FaceSummary:
        """The one face that `evidence` proves, whatever its name is now. Raises MateRefError."""
        check_evidence(name, evidence)
        if evidence["partId"] != self.part_id:
            raise MateRefError("OTHER_PART", f"The face was selected on part '{evidence['partId']}', not on '{self.part_id}'.")
        stored = evidence["face"]
        if evidence["history"] == self.history:
            version = evidence["v"]
            same = [f for f in self.body.face_summaries if _same_face(stored, self._shape_as_in(version, f), self.occt(f))]
            if len(same) == 1:
                return same[0]
            raise MateRefError("MISMATCH", f"Face '{name}' does not match the revision it was selected in.")
        return self._follow(name, evidence, stored)

    def _follow(self, name: str, evidence: dict[str, Any], stored: dict[str, Any]) -> FaceSummary:
        origin = evidence["madeBy"]
        feature = self._by_id.get(origin)
        if feature is None or feature.state == "SUPPRESSED":
            raise MateRefError("DELETED", f"The feature that made face '{name}' is not in this revision.")
        if _feature_digest(feature) != evidence["feature"]:
            raise MateRefError("CHANGED", f"The profile of feature '{origin}', which made face '{name}', was changed or replaced.")
        own = [f for f in self.body.face_summaries if self._origin.get(f.topo_ref.canonical) == origin]
        if stored["surface"] != "plane" or stored["loops"] is None:
            return self._follow_curved(name, evidence, stored, own)

        axis = _cap_axis(feature)
        is_cap = axis is not None and abs(abs(_dot(axis, stored["normal"])) - 1.0) <= DIRECTION_TOL
        touching: list[tuple[FaceSummary, float]] = []
        for face in own:
            now = self._shape_as_in(evidence["v"], face)
            if now["surface"] != "plane" or not _near(stored["normal"], now["normal"], DIRECTION_TOL):
                continue
            shift = _offset(stored, now)
            if not is_cap and abs(shift) > POSITION_TOL_MM:
                continue
            shared = _shared_area(stored, shift, self.occt(face))
            if shared is None:
                raise MateRefError("INVALID", f"The stored boundary of face '{name}' cannot be read.")
            if shared > _area_tol(stored):
                touching.append((face, shared))
        if not touching:
            raise MateRefError("DELETED", f"Face '{name}' is not in this revision.")
        if len(touching) > 1:
            raise MateRefError(
                "SPLIT", f"Face '{name}' is split into {len(touching)} faces in this revision.", [f for f, _ in touching]
            )
        face, shared = touching[0]
        trimmed = abs(shared - face.area_mm2) <= _area_tol(stored)
        grown = abs(shared - stored["areaMm2"]) <= _area_tol(stored)
        if trimmed or (grown and not evidence["twins"]):
            return face
        raise MateRefError("CHANGED", f"Face '{name}' has another boundary in this revision.", [face])

    def _follow_curved(
        self, name: str, evidence: dict[str, Any], stored: dict[str, Any], own: list[FaceSummary]
    ) -> FaceSummary:
        same = [f for f in own if _same_face(stored, self.shape(f), self.occt(f))]
        if len(same) == 1:
            return same[0]
        if "radius" in stored and not evidence["twins"]:
            alike = [f for f in own if "radius" in self.shape(f) and _same_axis(stored, self.shape(f))]
            if len(alike) == 1:
                u0, u1 = stored["range"][:2]
                v0, v1 = self.shape(alike[0])["range"][:2]
                # A whole round hole or shaft that only got longer or shorter
                if min(u1 - u0, v1 - v0) > 2 * math.pi - 1e-9:
                    return alike[0]
            if len(alike) > 1:
                raise MateRefError("SPLIT", f"Face '{name}' is split into {len(alike)} faces in this revision.", alike)
        raise MateRefError("CHANGED", f"Curved face '{name}' is not in this revision in the same form.")

    def frame(self, face: FaceSummary) -> tuple[Vec, Vec]:
        """Point and direction of a face for the solver."""
        shape = self.shape(face)
        if face.is_planar:
            return face.centroid, face.normal
        if "axis" in shape:
            origin, direction, _ = shape["axis"]
            # The centre of the face, moved onto its axis: a part of a cylinder has its centre aside
            along = _dot([c - o for c, o in zip(face.centroid, origin, strict=True)], direction)
            x, y, z = (o + along * d for o, d in zip(origin, direction, strict=True))
            return (x, y, z), tuple(direction)
        raise MateRefError("NO_DIRECTION", f"Face '{face.topo_ref.canonical}' has neither a plane nor an axis.")


def alike(faces: PartFaces, name: TopoRef, evidence: Any) -> list[FaceSummary]:
    """Faces to offer when nothing is proven: planar ones that look the same way. They prove nothing."""
    normal = evidence["face"].get("normal") if isinstance(evidence, dict) and isinstance(evidence.get("face"), dict) else None
    if not (isinstance(normal, list) and len(normal) == 3 and all(isinstance(v, (int, float)) for v in normal)):
        normal = _DIRECTIONS.get(name.local_key.split("_", 1)[0])
    planar = [f for f in faces.body.face_summaries if f.is_planar]
    if normal is None:
        return [f for f in faces.body.face_summaries if not f.is_planar] if name.local_key.startswith("curved") else planar
    return [f for f in planar if any(n and _dot(n, normal) > 0.99 for n in (f.normal, f.normal_before))]


def check_evidence(name: str, evidence: Any) -> None:
    """Refuse evidence that is damaged, partly edited or belongs to another name."""
    try:
        rest = {k: v for k, v in evidence.items() if k != "check"}
        sound = (
            evidence["v"] in KNOWN_VERSIONS and evidence["check"] == _digest([name, rest])
            and isinstance(evidence["face"], dict) and {"surface", "centroid", "areaMm2", "loopCount"} <= evidence["face"].keys()
            and {"partId", "rev", "history", "madeBy", "feature", "twins"} <= evidence.keys()
            and all(math.isfinite(float(v)) for v in (*evidence["face"]["centroid"], evidence["face"]["areaMm2"]))
        )
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        sound = False
    if not sound:
        raise MateRefError("INVALID", f"The evidence stored with face '{name}' is damaged or belongs to another face.")


def with_evidence(metrics: dict[str, Any], faces: PartFaces) -> dict[str, Any]:
    """Metrics for a response, each face with a complete reference. What is stored and hashed stays as it was."""
    known = {f.topo_ref.canonical: f for f in faces.body.face_summaries}
    return {
        **metrics,
        "faces": [{**f, "topoRef": faces.ref(known[f["topoRef"]["canonical"]])} for f in metrics.get("faces", [])],
    }


# ---------------- References without evidence ----------------
def possible_meanings(faces: PartFaces, ref: TopoRef, *, only_present_names: bool) -> list[FaceSummary] | None:
    """Every face of this revision that some release could have shown under this name. None: they cannot be listed.

    v1.0, v1.1 and the present release give the same names. Builds from 1.2.0-rc1 up to ccedacd skipped the names of
    some intermediate bodies, depending on the cache; the next named feature then also numbered faces of earlier
    ones. Their caches cannot be repeated, so this counts with any of them. What always holds:
    - the first feature named its own faces only;
    - a feature numbered at least its own faces; if it numbered any others, those of its parent were among them;
    - numbers of one direction follow the fixed order of name_new_faces.
    """
    present = [
        f for name in (ref, *faces.body.registry.once_shared.get(ref.canonical, [])) if (f := faces.named(name.canonical))
    ]
    by_id = {f.feature_id: f for f in faces.features}
    feature = by_id.get(ref.feature_id)
    if only_present_names or feature is None or not feature.parent_ids:
        return present
    if "_split_" in ref.local_key or _cuts_could_start_elsewhere(faces):
        return None
    here = faces.bodies().get(ref.feature_id)
    if here is None:
        return None
    direction, _, number = ref.local_key.partition("_")
    if number and not number.isdigit():
        return None
    index = int(number or 0)

    origin = _origins(here.registry)
    names = [r.canonical for r in here.registry.active_refs("face")]
    numbered = name_new_faces({i: TopoDS.Face(here.registry.get_shape(n)) for i, n in enumerate(names)}, ref.feature_id)
    order = [names[i] for i, r in numbered.items() if r.local_key.split("_", 1)[0] == direction]
    own = [n for n in order if origin[n] == ref.feature_id]
    needed = {n for n in order if origin[n] in (ref.feature_id, feature.parent_ids[-1])}
    possible = {own[index]} if index < len(own) else set()
    surely_before = 0
    for before, name in enumerate(order):
        if surely_before <= index <= before:
            possible.add(name)
        surely_before += name in needed
    return [f for f in map(faces.named, sorted(possible)) if f]


def _cuts_could_start_elsewhere(faces: PartFaces) -> bool:
    """rc builds measured a row of cuts from the body before the row: another depth if a cut has lowered the top."""
    bodies = faces.bodies()
    for f in faces.features:
        if f.kind == "cut" and f.parent_ids and f.feature_id in bodies and f.parent_ids[-1] in bodies:
            if abs(bodies[f.feature_id].bbox.zmax - bodies[f.parent_ids[-1]].bbox.zmax) > POSITION_TOL_MM:
                return True
    return False
