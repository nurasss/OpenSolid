"""Assembly constraint solver with MUS conflicting mate detection (SLD-F04)."""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

import numpy as np
from scipy.optimize import least_squares

from app.cad.kernel import BodyResult

MATE_TOL = 1e-4

MateKind = Literal[
    "coincident_plane",
    "offset_plane",
    "parallel_plane",
    "coaxial",
    "distance",
    "limit_translation",
]
MATE_KINDS: tuple[str, ...] = get_args(MateKind)
NAMED_AXES = ("axis_x", "axis_z")
_DIRECTED = ("coincident_plane", "offset_plane", "parallel_plane", "coaxial")
# Below this cosine the starting pose says nothing about which way round a part is meant to sit
_UNDECIDED = 0.1
_STEP = 1e-6
# Among all poses that satisfy the mates the one nearest to the start is taken: a very weak pull towards it, per mm of
# shift and per radian of turn. A radian costs as much as 10 000 mm, because a turn about the part origin moves a distant
# face more cheaply than a shift does. Without the pull the free directions drift by the noise of the derivatives.
_STAY_SHIFT, _STAY_TURN = 1e-6, 1e-2


@dataclass
class RigidTransform:
    tx: float = 0.0
    ty: float = 0.0
    tz: float = 0.0
    rx: float = 0.0  # radians (XYZ Euler)
    ry: float = 0.0
    rz: float = 0.0

    def to_matrix(self) -> np.ndarray:
        cx, sx = math.cos(self.rx), math.sin(self.rx)
        cy, sy = math.cos(self.ry), math.sin(self.ry)
        cz, sz = math.cos(self.rz), math.sin(self.rz)
        rx_m = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=float)
        ry_m = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=float)
        rz_m = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=float)
        rot = rz_m @ ry_m @ rx_m
        m = np.eye(4, dtype=float)
        m[:3, :3] = rot
        m[:3, 3] = [self.tx, self.ty, self.tz]
        return m

    def to_dict(self) -> dict[str, float]:
        return {
            "tx": round(self.tx, 6),
            "ty": round(self.ty, 6),
            "tz": round(self.tz, 6),
            "rx": round(self.rx, 6),
            "ry": round(self.ry, 6),
            "rz": round(self.rz, 6),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> RigidTransform:
        if not d:
            return cls()
        return cls(
            tx=float(d.get("tx", 0.0)),
            ty=float(d.get("ty", 0.0)),
            tz=float(d.get("tz", 0.0)),
            rx=float(d.get("rx", 0.0)),
            ry=float(d.get("ry", 0.0)),
            rz=float(d.get("rz", 0.0)),
        )


@dataclass
class Occurrence:
    occurrence_id: str
    part_id: str
    part_rev: int
    article: str
    material_code: str = "STEEL_S235"
    visible: bool = True
    grounded: bool = False
    transform: RigidTransform = field(default_factory=RigidTransform)
    name: str = ""
    pin_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "occurrenceId": self.occurrence_id,
            "partId": self.part_id,
            "partRev": self.part_rev,
            "article": self.article,
            "materialCode": self.material_code,
            "visible": self.visible,
            "grounded": self.grounded,
            "transform": self.transform.to_dict(),
            "name": self.name or self.occurrence_id,
            "pinReason": self.pin_reason,
        }


@dataclass
class Mate:
    mate_id: str
    kind: MateKind
    occ_a: str
    ref_a: dict[str, Any]  # {"axis":[0,0,1],"point":[0,0,0]} or a named axis; faces are proven before (mate_refs)
    occ_b: str
    ref_b: dict[str, Any]
    parameters: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mateId": self.mate_id,
            "kind": self.kind,
            "occA": self.occ_a,
            "refA": self.ref_a,
            "occB": self.occ_b,
            "refB": self.ref_b,
            "parameters": self.parameters,
        }


@dataclass
class AssemblySolveResult:
    status: Literal["SOLVED", "CONFLICT"]
    transforms: dict[str, RigidTransform]
    conflicting_mate_ids: list[str]
    max_residual: float
    dof_per_occurrence: dict[str, int]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "transforms": {k: v.to_dict() for k, v in self.transforms.items()},
            "conflictingMateIds": self.conflicting_mate_ids,
            "maxResidual": round(self.max_residual, 8),
            "dofPerOccurrence": self.dof_per_occurrence,
            "message": self.message,
        }


def _resolve_local_frame(
    ref: dict[str, Any], body: BodyResult | None
) -> tuple[np.ndarray, np.ndarray]:
    """Local (point, unit_dir) of an explicit datum or of a named axis of the part box.

    A face name is not accepted here: it has to be proven first and arrives as a datum (app.cad.mate_refs).
    """
    if "point" in ref and ("normal" in ref or "axis" in ref):
        pt = np.array(ref["point"], dtype=float)
        d = np.array(ref.get("normal") or ref.get("axis"), dtype=float)
        n = np.linalg.norm(d) or 1.0
        return pt, d / n

    if body is not None and ref.get("localKey") in NAMED_AXES:
        if ref.get("localKey") == "axis_z":
            c = body.bbox.centroid
            return np.array([c[0], c[1], body.bbox.zmin], dtype=float), np.array([0.0, 0.0, 1.0])
        if ref.get("localKey") == "axis_x":
            c = body.bbox.centroid
            return np.array([body.bbox.xmin, c[1], c[2]], dtype=float), np.array([1.0, 0.0, 0.0])

    raise ValueError(f"Unable to resolve mate reference: {ref}")


def _world_frame(
    tf: RigidTransform, local_pt: np.ndarray, local_dir: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    m = tf.to_matrix()
    rot = m[:3, :3]
    trans = m[:3, 3]
    return rot @ local_pt + trans, rot @ local_dir


def _mate_residuals(
    mate: Mate,
    tfs: dict[str, RigidTransform],
    bodies: dict[str, BodyResult],
    occ_map: dict[str, Occurrence],
    sides: dict[str, float],
) -> list[float]:
    pa, na, pb, nb = _frames(mate, tfs, bodies, occ_map)
    side = sides.get(mate.mate_id, 0.0)
    # 0 when the directions agree the way round the part started; 2 when it has been turned over
    along = float(np.dot(na, nb))
    align = 1.0 - (side * along if side else abs(along))
    # Planes: the difference of the directions grows with the angle itself, not with its square, so the tolerance
    # bounds the tilt (SLD-MATE-PRECISION). The side of a plane mate is always decided.
    off = [float(v) * 10.0 for v in na - (side or math.copysign(1.0, along)) * nb]

    if mate.kind == "coincident_plane":
        # Normals aligned the chosen way and coplanar
        dist = float(np.dot(pb - pa, na))
        return [dist, *off]

    if mate.kind == "offset_plane":
        offset = float(mate.parameters.get("offsetMm", 0.0))
        # Allow offset signed along na
        dist = float(np.dot(pb - pa, na)) - offset
        return [dist, *off]

    if mate.kind == "parallel_plane":
        return off

    if mate.kind == "coaxial":
        # Axes parallel (cross product == 0) and point pb lies on line (pa, na)
        cross_dir = np.cross(na, nb)
        perp_vec = np.cross(pb - pa, na)
        return [
            float(perp_vec[0]),
            float(perp_vec[1]),
            float(perp_vec[2]),
            float(cross_dir[0]) * 10.0,
            float(cross_dir[1]) * 10.0,
            float(cross_dir[2]) * 10.0,
            align * 10.0,
        ]

    if mate.kind == "distance":
        target = float(mate.parameters.get("distanceMm", 0.0))
        d = float(np.linalg.norm(pb - pa))
        return [d - target]

    if mate.kind == "limit_translation":
        axis_idx = int(mate.parameters.get("axisIndex", 0))  # 0=x,1=y,2=z along na
        _ = axis_idx
        min_v = float(mate.parameters.get("minMm", -1e9))
        max_v = float(mate.parameters.get("maxMm", 1e9))
        proj = float(np.dot(pb - pa, na))
        if proj < min_v:
            return [min_v - proj]
        if proj > max_v:
            return [proj - max_v]
        return [0.0]

    raise ValueError(f"Unsupported mate kind: {mate.kind}")


def _frames(
    mate: Mate, tfs: dict[str, RigidTransform], bodies: dict[str, BodyResult], occ_map: dict[str, Occurrence]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    la_pt, la_dir = _resolve_local_frame(mate.ref_a, bodies.get(occ_map[mate.occ_a].part_id))
    lb_pt, lb_dir = _resolve_local_frame(mate.ref_b, bodies.get(occ_map[mate.occ_b].part_id))
    pa, na = _world_frame(tfs[mate.occ_a], la_pt, la_dir)
    pb, nb = _world_frame(tfs[mate.occ_b], lb_pt, lb_dir)
    return pa, na, pb, nb


def _starting_sides(
    mates: list[Mate], tfs: dict[str, RigidTransform], bodies: dict[str, BodyResult], occ_map: dict[str, Occurrence]
) -> dict[str, float]:
    """Which way round each directed mate is now: 1 the directions agree, -1 they are opposed, 0 either.

    A mate alone cannot tell a flush pair of faces from a touching one, so the pose decides and the solver keeps it
    (SLD-MATE-ORIENTATION). A plane mate that starts square to its target takes the faces opposed, as solids touch.
    """
    out: dict[str, float] = {}
    for m in mates:
        if m.kind in _DIRECTED:
            _, na, _, nb = _frames(m, tfs, bodies, occ_map)
            along = float(np.dot(na, nb))
            if abs(along) > _UNDECIDED:
                out[m.mate_id] = math.copysign(1.0, along)
            elif m.kind != "coaxial":
                out[m.mate_id] = -1.0
    return out


def _independent_rows(mate: Mate, tfs: dict[str, RigidTransform], bodies: dict[str, BodyResult],
                      occ_map: dict[str, Occurrence]) -> np.ndarray | None:
    """Equalities of a mate with a gradient that does not vanish at the solution. None: not an equality."""
    pa, na, pb, nb = _frames(mate, tfs, bodies, occ_map)
    if mate.kind == "coincident_plane" or mate.kind == "offset_plane":
        return np.array([np.dot(pb - pa, na), *np.cross(na, nb)])
    if mate.kind == "parallel_plane":
        return np.cross(na, nb)
    if mate.kind == "coaxial":
        return np.array([*np.cross(pb - pa, na), *np.cross(na, nb)])
    if mate.kind == "distance":
        gap = pb - pa
        return gap if float(mate.parameters.get("distanceMm", 0.0)) == 0.0 else np.array([np.linalg.norm(gap)])
    return None


def _degrees_of_freedom(
    mates: list[Mate], occurrences: list[Occurrence], tfs: dict[str, RigidTransform],
    bodies: dict[str, BodyResult], occ_map: dict[str, Occurrence],
) -> dict[str, int]:
    """6 minus the rank of what holds the occurrence. Left out where that is not a fact about one occurrence:
    it is mated to another part that can move, or by a limit, which holds only at its ends.
    """
    grounded = {o.occurrence_id for o in occurrences if o.grounded}
    out: dict[str, int] = dict.fromkeys(grounded, 0)
    for o in occurrences:
        oid = o.occurrence_id
        own = [m for m in mates if oid in (m.occ_a, m.occ_b)]
        if oid in grounded or any(m.kind == "limit_translation" or not {m.occ_a, m.occ_b} - {oid} <= grounded for m in own):
            continue
        if not own:
            out[oid] = 6
            continue

        def rows(step: np.ndarray, oid: str = oid, own: list[Mate] = own) -> np.ndarray:
            # A small turn and shift from the solved pose: no singular angles, unlike the Euler ones
            base = tfs[oid].to_matrix()
            turn = np.array([[0, -step[5], step[4]], [step[5], 0, -step[3]], [-step[4], step[3], 0]])
            moved = base.copy()
            moved[:3, :3] = (np.eye(3) + turn) @ base[:3, :3]
            moved[:3, 3] = base[:3, 3] + step[:3]
            pose = {**tfs, oid: _Fixed(moved)}
            return np.concatenate([_independent_rows(m, pose, bodies, occ_map) for m in own])

        jacobian = np.column_stack([(rows(e) - rows(-e)) / (2 * _STEP) for e in np.eye(6) * _STEP])
        singular = np.linalg.svd(jacobian, compute_uv=False)
        out[oid] = 6 - int(np.sum(singular > 1e-6 * max(1.0, float(singular.max()))))
    return out


class _Fixed(RigidTransform):
    """A pose given by its matrix."""

    def __init__(self, matrix: np.ndarray) -> None:
        super().__init__()
        self._matrix = matrix

    def to_matrix(self) -> np.ndarray:
        return self._matrix


def _solve_mate_subset(
    mates: list[Mate],
    occ_map: dict[str, Occurrence],
    bodies: dict[str, BodyResult],
    free_ids: list[str],
    base_tfs: dict[str, RigidTransform],
    sides: dict[str, float],
) -> tuple[dict[str, RigidTransform], float]:
    if not free_ids or not mates:
        max_r = 0.0
        for m in mates:
            r = _mate_residuals(m, base_tfs, bodies, occ_map, sides)
            max_r = max(max_r, max(abs(v) for v in r))
        return copy.deepcopy(base_tfs), max_r

    x0_list: list[float] = []
    for oid in free_ids:
        t = base_tfs[oid]
        x0_list.extend([t.tx, t.ty, t.tz, t.rx, t.ry, t.rz])
    x0 = np.array(x0_list, dtype=float)

    def unpack(x: np.ndarray) -> dict[str, RigidTransform]:
        out = copy.deepcopy(base_tfs)
        for i, oid in enumerate(free_ids):
            seg = x[i * 6 : (i + 1) * 6]
            out[oid] = RigidTransform(
                tx=float(seg[0]),
                ty=float(seg[1]),
                tz=float(seg[2]),
                rx=float(seg[3]),
                ry=float(seg[4]),
                rz=float(seg[5]),
            )
        return out

    stay = np.tile([_STAY_SHIFT] * 3 + [_STAY_TURN] * 3, len(free_ids))

    def of_mates(x: np.ndarray) -> np.ndarray:
        tfs = unpack(x)
        res: list[float] = []
        for m in mates:
            res.extend(_mate_residuals(m, tfs, bodies, occ_map, sides))
        return np.array(res, dtype=float) if res else np.zeros(1)

    def fun(x: np.ndarray) -> np.ndarray:
        return np.concatenate([of_mates(x), stay * (x - x0)])

    scale = np.tile([1.0, 1.0, 1.0] + [1e-3] * 3, len(free_ids))
    sol = least_squares(fun, x0, method="trf", x_scale=scale, ftol=1e-12, xtol=1e-12, gtol=1e-12, max_nfev=600)
    max_r = float(np.max(np.abs(of_mates(sol.x))))
    return unpack(sol.x), max_r


def solve_assembly(
    occurrences: list[Occurrence],
    mates: list[Mate],
    bodies_by_part_id: dict[str, BodyResult],
) -> AssemblySolveResult:
    """Solve assembly rigid poses and identify minimal conflicting mate subsets."""
    occ_map = {o.occurrence_id: o for o in occurrences}
    base_tfs = {o.occurrence_id: copy.deepcopy(o.transform) for o in occurrences}
    free_ids = [o.occurrence_id for o in occurrences if not o.grounded]

    sides = _starting_sides(mates, base_tfs, bodies_by_part_id, occ_map)
    solved_tfs, max_r = _solve_mate_subset(mates, occ_map, bodies_by_part_id, free_ids, base_tfs, sides)
    if max_r > MATE_TOL:
        # Deletion-based MUS finder for mutually exclusive mates
        working = list(mates)
        i = 0
        while i < len(working):
            candidate = working[:i] + working[i + 1 :]
            if not candidate:
                i += 1
                continue
            _, cand_r = _solve_mate_subset(
                candidate, occ_map, bodies_by_part_id, free_ids, base_tfs, sides
            )
            if cand_r > MATE_TOL:
                working = candidate
            else:
                i += 1
        mus_ids = [m.mate_id for m in working]
        _, either_way = _solve_mate_subset(mates, occ_map, bodies_by_part_id, free_ids, base_tfs, {})
        turned = (
            " They can only be met by turning a part over: turn the occurrence yourself and solve again."
            if either_way <= MATE_TOL else ""
        )
        return AssemblySolveResult(
            status="CONFLICT",
            transforms=base_tfs,  # Preserve last valid poses
            conflicting_mate_ids=mus_ids,
            max_residual=max_r,
            dof_per_occurrence={o.occurrence_id: 0 for o in occurrences if o.grounded},
            message=(
                f"Mutually exclusive mates detected (minimal group: {', '.join(mus_ids)}). "
                f"Previous valid assembly poses preserved.{turned}"
            ),
        )

    return AssemblySolveResult(
        status="SOLVED",
        transforms=solved_tfs,
        conflicting_mate_ids=[],
        max_residual=max_r,
        dof_per_occurrence=_degrees_of_freedom(mates, occurrences, solved_tfs, bodies_by_part_id, occ_map),
        message="Assembly mates solved successfully.",
    )
