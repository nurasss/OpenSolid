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
# shift and per radian of real turn; a radian costs as much as 10 000 mm. The pull only chooses among the poses: a last
# step without it closes the mates, and the tolerance is judged on that.
_STAY_SHIFT, _STAY_TURN = 1e-6, 1e-2
_POLISH_STEPS = 40
# A search that ends farther than this is not near a solution: the pull alone never leaves such a residual
_NEAR = 0.5
# Other turns to start from when the nearest search ends away from a solution (SLD-MATE-LARGE). Fixed, not random:
# the same assembly always gets the same answer.
_QUARTER = math.pi / 2
_RESTART_TURNS: tuple[tuple[float, float, float], ...] = (
    (_QUARTER, 0, 0), (-_QUARTER, 0, 0), (0, _QUARTER, 0), (0, -_QUARTER, 0), (0, 0, _QUARTER), (0, 0, -_QUARTER),
    (math.pi, 0, 0), (0, math.pi, 0), (0, 0, math.pi),
    (1.2, 1.2, 1.2), (-1.2, 1.2, -1.2), (1.2, -1.2, -1.2), (-1.2, -1.2, 1.2),
)
_ENOUGH_SOLUTIONS = 3
# Turns alone do not get out of every dead end of one-sided limits and distances: then the parts are moved as well
_MOVED_RESTARTS = 24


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

    @classmethod
    def from_matrix(cls, rotation: np.ndarray, shift: np.ndarray) -> RigidTransform:
        """Angles of a rotation matrix, also at ry = +-90 degrees, where rx and rz are one and the same turn."""
        m = rotation
        cos_y = math.hypot(float(m[0, 0]), float(m[1, 0]))
        rz = math.atan2(float(m[1, 0]), float(m[0, 0])) if cos_y > 1e-9 else 0.0
        ry = math.atan2(-float(m[2, 0]), cos_y)
        cz, sz = math.cos(rz), math.sin(rz)
        rx = math.atan2(sz * float(m[0, 2]) - cz * float(m[1, 2]), cz * float(m[1, 1]) - sz * float(m[0, 1]))
        return cls(float(shift[0]), float(shift[1]), float(shift[2]), rx, ry, rz)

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
    frames = _frames(mate, tfs, bodies, occ_map)
    return [float(v) for v in _residual_terms(mate, *frames, sides.get(mate.mate_id, 0.0))[0]]


def _skew(v: np.ndarray) -> np.ndarray:
    """Matrix of the cross product: _skew(v) @ u == v x u."""
    return np.array([[0.0, -v[2], v[1]], [v[2], 0.0, -v[0]], [-v[1], v[0], 0.0]])


def _residual_terms(
    mate: Mate, pa: np.ndarray, na: np.ndarray, pb: np.ndarray, nb: np.ndarray, side: float
) -> tuple[np.ndarray, np.ndarray]:
    """Residuals of a mate and their derivatives by (pa, na, pb, nb), one row of 12 per residual."""
    gap = pb - pa
    # The difference of the directions grows with the angle itself, not with its square, so the tolerance bounds the
    # tilt (SLD-MATE-PRECISION). The side of a plane mate is always decided, of a coaxial one almost always.
    way = side or math.copysign(1.0, float(np.dot(na, nb)))
    off = (na - way * nb) * 10.0
    d_off = np.zeros((3, 12))
    d_off[:, 3:6] = np.eye(3) * 10.0
    d_off[:, 9:12] = np.eye(3) * (-10.0 * way)

    def along(sign: float) -> np.ndarray:
        """Derivative of sign * dot(gap, na)."""
        return sign * np.concatenate([-na, gap, na, np.zeros(3)])

    if mate.kind in ("coincident_plane", "offset_plane"):
        # Normals aligned the chosen way and coplanar, or offset along na
        offset = float(mate.parameters.get("offsetMm", 0.0)) if mate.kind == "offset_plane" else 0.0
        return np.concatenate([[float(np.dot(gap, na)) - offset], off]), np.vstack([along(1.0), d_off])

    if mate.kind == "parallel_plane":
        return off, d_off

    if mate.kind == "coaxial":
        # Axes parallel, the chosen way round, and point pb on the line (pa, na)
        d_line = np.zeros((3, 12))
        d_line[:, 0:3], d_line[:, 3:6], d_line[:, 6:9] = _skew(na), _skew(gap), -_skew(na)
        return np.concatenate([_skew(gap) @ na, off]), np.vstack([d_line, d_off])

    if mate.kind == "distance":
        target = float(mate.parameters.get("distanceMm", 0.0))
        if target == 0.0:  # three equations: the length alone has no direction where the points meet
            d_gap = np.zeros((3, 12))
            d_gap[:, 0:3], d_gap[:, 6:9] = -np.eye(3), np.eye(3)
            return gap.copy(), d_gap
        length = float(np.linalg.norm(gap))
        unit = gap / length if length > 0 else np.array([1.0, 0.0, 0.0])  # any way apart from meeting points
        return np.array([length - target]), np.concatenate([-unit, np.zeros(3), unit, np.zeros(3)])[None, :]

    if mate.kind == "limit_translation":
        min_v = float(mate.parameters.get("minMm", -1e9))
        max_v = float(mate.parameters.get("maxMm", 1e9))
        proj = float(np.dot(gap, na))
        if proj < min_v:
            return np.array([min_v - proj]), along(-1.0)[None, :]
        if proj > max_v:
            return np.array([proj - max_v]), along(1.0)[None, :]
        return np.zeros(1), np.zeros((1, 12))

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


def _length_rows(mate: Mate) -> np.ndarray:
    """Which rows of `_independent_rows` are millimetres; the others compare directions."""
    if mate.kind in ("coincident_plane", "offset_plane"):
        return np.array([True, False, False, False])
    if mate.kind == "coaxial":
        return np.array([True] * 3 + [False] * 3)
    if mate.kind == "distance":
        return np.array([True] * (3 if float(mate.parameters.get("distanceMm", 0.0)) == 0.0 else 1))
    return np.array([False] * 3)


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

        # Without units, so that the rank does not depend on the size of the part (SLD-DOF-LARGE): a turn is taken
        # about the middle of the mated points, shifts and distances are measured in the lever they make with it
        frames = [_frames(m, tfs, bodies, occ_map) for m in own]
        points = [f[0 if m.occ_a == oid else 2] for m, f in zip(own, frames, strict=True)]
        centre = np.mean(points, axis=0)
        lever = max(10.0, *(float(np.linalg.norm(p - centre)) for p in points),
                    *(float(np.linalg.norm(pb - pa)) for pa, _, pb, _ in frames))
        in_mm = np.concatenate([_length_rows(m) for m in own])

        def rows(step: np.ndarray, oid: str = oid, own: list[Mate] = own, centre: np.ndarray = centre,
                 lever: float = lever, in_mm: np.ndarray = in_mm) -> np.ndarray:
            # A small turn and shift from the solved pose: no singular angles, unlike the Euler ones
            base = tfs[oid].to_matrix()
            turn = np.eye(3) + np.array([[0, -step[5], step[4]], [step[5], 0, -step[3]], [-step[4], step[3], 0]])
            moved = base.copy()
            moved[:3, :3] = turn @ base[:3, :3]
            moved[:3, 3] = centre + turn @ (base[:3, 3] - centre) + step[:3] * lever
            pose = {**tfs, oid: _Fixed(moved)}
            values = np.concatenate([_independent_rows(m, pose, bodies, occ_map) for m in own])
            return np.where(in_mm, values / lever, values)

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


def _turn(vector: np.ndarray) -> np.ndarray:
    """Rotation matrix of a rotation vector: the axis times the angle."""
    angle = float(np.linalg.norm(vector))
    if angle == 0.0:
        return np.eye(3)
    x, y, z = vector / angle
    k = np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]])
    return np.eye(3) + math.sin(angle) * k + (1.0 - math.cos(angle)) * (k @ k)


def _turn_vector(rotation: np.ndarray) -> np.ndarray:
    """Rotation vector of a matrix, its length the real angle of the turn (0..pi)."""
    skew = np.array([rotation[2, 1] - rotation[1, 2], rotation[0, 2] - rotation[2, 0], rotation[1, 0] - rotation[0, 1]])
    sine, cosine = float(np.linalg.norm(skew)) / 2.0, (float(np.trace(rotation)) - 1.0) / 2.0
    angle = math.atan2(sine, cosine)
    if sine > 1e-6:
        return skew * (angle / (2.0 * sine))
    if cosine > 0:
        return skew / 2.0
    # Half a turn: the axis is in the symmetric part
    outer = (rotation + np.eye(3)) / 2.0
    axis = outer[:, int(np.argmax(np.diag(outer)))]
    return axis / (np.linalg.norm(axis) or 1.0) * angle


class _Search:
    """Poses of the moving occurrences as a shift and a turn from the start, each about the middle of its mate points.

    A turn about that point moves no mated point away, so turning and shifting do not compete on a large part, and no
    angle is singular as the Euler ones are (SLD-MATE-GIMBAL).
    """

    def __init__(self, mates: list[Mate], occ_map: dict[str, Occurrence], bodies: dict[str, BodyResult],
                 moving: list[str], base_tfs: dict[str, RigidTransform], sides: dict[str, float]) -> None:
        self.mates, self.occ_map, self.bodies, self.moving = mates, occ_map, bodies, moving
        self.base_tfs, self.sides = base_tfs, sides
        self.pivot: dict[str, np.ndarray] = {}
        self.rotation: dict[str, np.ndarray] = {}
        self.place: dict[str, np.ndarray] = {}
        scale: list[float] = []
        for oid in moving:
            points = [
                _resolve_local_frame(ref, bodies.get(occ_map[oid].part_id))[0]
                for m in mates for occ, ref in ((m.occ_a, m.ref_a), (m.occ_b, m.ref_b)) if occ == oid
            ]
            self.pivot[oid] = np.mean(points, axis=0)
            matrix = base_tfs[oid].to_matrix()
            self.rotation[oid] = matrix[:3, :3]
            self.place[oid] = matrix[:3, :3] @ self.pivot[oid] + matrix[:3, 3]
            lever = max(10.0, max(float(np.linalg.norm(p - self.pivot[oid])) for p in points))
            scale.extend([1.0] * 3 + [1.0 / lever] * 3)  # a radian moves the farthest mated point by the lever
        self.local = [
            (_resolve_local_frame(m.ref_a, bodies.get(occ_map[m.occ_a].part_id)),
             _resolve_local_frame(m.ref_b, bodies.get(occ_map[m.occ_b].part_id)))
            for m in mates
        ]
        self.fixed = {oid: tf.to_matrix() for oid, tf in base_tfs.items() if oid not in moving}
        self.slot = {oid: i * 6 for i, oid in enumerate(moving)}
        self.scale = np.array(scale)
        self.stay = np.tile([_STAY_SHIFT] * 3 + [_STAY_TURN] * 3, len(moving))

    def poses(self, x: np.ndarray) -> dict[str, RigidTransform]:
        out: dict[str, RigidTransform] = dict(self.base_tfs)
        for i, oid in enumerate(self.moving):
            shift, turn = x[i * 6 : i * 6 + 3], x[i * 6 + 3 : i * 6 + 6]
            matrix = np.eye(4)
            matrix[:3, :3] = _turn(turn) @ self.rotation[oid]
            matrix[:3, 3] = self.place[oid] + shift - matrix[:3, :3] @ self.pivot[oid]
            out[oid] = _Fixed(matrix)
        return out

    def linear(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Residuals of all mates and their exact derivatives by the shifts and turns."""
        states: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray | None]] = {
            oid: (matrix[:3, :3], matrix[:3, 3], None) for oid, matrix in self.fixed.items()
        }
        for oid, i in self.slot.items():
            shift, turn = x[i : i + 3], x[i + 3 : i + 6]
            angle = float(np.linalg.norm(turn))
            k = _skew(turn)
            if angle > 1e-4:
                left = (np.eye(3) + (1 - math.cos(angle)) / angle**2 * k
                        + (angle - math.sin(angle)) / angle**3 * (k @ k))  # turn vector -> small world turn
            else:
                left = np.eye(3) + k / 2 + (k @ k) / 6
            rotation = _turn(turn) @ self.rotation[oid]
            states[oid] = (rotation, self.place[oid] + shift - rotation @ self.pivot[oid], left)

        res: list[np.ndarray] = []
        rows: list[np.ndarray] = []
        for m, ((point_a, dir_a), (point_b, dir_b)) in zip(self.mates, self.local, strict=True):
            ends = [(m.occ_a, point_a, dir_a), (m.occ_b, point_b, dir_b)]
            frame: list[np.ndarray] = []
            for oid, point, direction in ends:
                rotation, shift_, _ = states[oid]
                frame.extend([rotation @ point + shift_, rotation @ direction])
            value, by_frame = _residual_terms(m, frame[0], frame[1], frame[2], frame[3], self.sides.get(m.mate_id, 0.0))
            jacobian = np.zeros((len(value), len(x)))
            for n, (oid, _point, _direction) in enumerate(ends):
                left_ = states[oid][2]
                if left_ is None:
                    continue
                i = self.slot[oid]
                by_point, by_dir = by_frame[:, n * 6 : n * 6 + 3], by_frame[:, n * 6 + 3 : n * 6 + 6]
                arm = frame[n * 2] - (self.place[oid] + x[i : i + 3])  # from the pivot to the point
                jacobian[:, i : i + 3] += by_point
                jacobian[:, i + 3 : i + 6] -= (by_point @ _skew(arm) + by_dir @ _skew(frame[n * 2 + 1])) @ left_
            res.append(value)
            rows.append(jacobian)
        return np.concatenate(res), np.vstack(rows)

    def of_mates(self, x: np.ndarray) -> np.ndarray:
        return self.linear(x)[0]

    def worst(self, x: np.ndarray) -> float:
        return float(np.max(np.abs(self.of_mates(x))))

    def cost(self, x: np.ndarray) -> float:
        """How far from the start."""
        return float(np.sum((self.stay * x) ** 2))

    def from_turns(self, turns: dict[str, np.ndarray]) -> np.ndarray:
        x = np.zeros(6 * len(self.moving))
        for i, oid in enumerate(self.moving):
            if oid in turns:
                x[i * 6 + 3 : i * 6 + 6] = _turn_vector(turns[oid])
        return x

    def aligned(self, order: list[Mate]) -> np.ndarray:
        """Turns that point the directions as the mates want them by the shortest way, one mate after another."""
        tfs = dict(self.base_tfs)
        turns: dict[str, np.ndarray] = {}
        fixed_axis: dict[str, np.ndarray] = {}
        done = {oid for oid in self.occ_map if oid not in self.moving}
        pending = [m for m in order if m.kind in _DIRECTED]
        while pending:
            # first a mate with one side already placed
            m = next((m for m in pending if (m.occ_a in done) != (m.occ_b in done)), pending[0])
            pending.remove(m)
            oid, other = (m.occ_a, m.occ_b) if m.occ_b in done and m.occ_a not in done else (m.occ_b, m.occ_a)
            if oid not in self.moving:
                continue
            _, na, _, nb = _frames(m, tfs, self.bodies, self.occ_map)
            have, want = (na, nb) if oid == m.occ_a else (nb, na)
            want = want * (self.sides.get(m.mate_id) or math.copysign(1.0, float(np.dot(na, nb))))
            axis = fixed_axis.get(oid)
            if axis is None:
                normal = np.cross(have, want)
                sine = float(np.linalg.norm(normal))
                if sine < 1e-9:  # already there, or exactly opposite: then any axis across
                    normal = np.cross(have, np.eye(3)[int(np.argmin(np.abs(have)))])
                angle = math.atan2(sine, float(np.dot(have, want)))
                step = _turn(normal / np.linalg.norm(normal) * angle)
                fixed_axis[oid] = want
            else:  # keep the direction met before: turn about it as close as possible
                u, v = have - axis * np.dot(have, axis), want - axis * np.dot(want, axis)
                step = _turn(axis * math.atan2(float(np.dot(np.cross(u, v), axis)), float(np.dot(u, v))))
            turns[oid] = step @ turns.get(oid, np.eye(3))
            matrix = tfs[oid].to_matrix().copy()
            matrix[:3, :3] = turns[oid] @ self.rotation[oid]
            matrix[:3, 3] = self.place[oid] - matrix[:3, :3] @ self.pivot[oid]
            tfs[oid] = _Fixed(matrix)
            done.add(oid)
        return self.from_turns(turns)

    def span(self) -> float:
        """How far apart the mated points are now, mm."""
        middles = [*self.place.values(), *(matrix[:3, 3] for matrix in self.fixed.values())]
        return float(max(np.linalg.norm(a - b) for a in middles for b in middles))

    def run(self, start: np.ndarray) -> tuple[np.ndarray, float]:
        """Search with the pull to the start, then close the mates without it by the smallest steps."""
        def pulled(x: np.ndarray) -> np.ndarray:
            return np.concatenate([self.of_mates(x), self.stay * x])

        def pulled_jacobian(x: np.ndarray) -> np.ndarray:
            return np.vstack([self.linear(x)[1], np.diag(self.stay)])

        x = least_squares(
            pulled, start, jac=pulled_jacobian, method="trf", x_scale=self.scale,
            ftol=1e-10, xtol=1e-10, gtol=1e-10, max_nfev=50,
        ).x
        res, jacobian = self.linear(x)
        for _ in range(_POLISH_STEPS if float(np.max(np.abs(res))) < _NEAR else 0):
            if float(np.max(np.abs(res))) < 1e-9:
                break
            move = np.linalg.lstsq(jacobian * self.scale, -res, rcond=1e-9)[0] * self.scale
            for _halving in range(12):
                trial = self.of_mates(x + move)
                if np.linalg.norm(trial) < np.linalg.norm(res):
                    break
                move = move / 2
            else:
                break
            x = x + move
            res, jacobian = self.linear(x)
        return x, float(np.max(np.abs(res)))


def _solve_mate_subset(
    mates: list[Mate],
    occ_map: dict[str, Occurrence],
    bodies: dict[str, BodyResult],
    free_ids: list[str],
    base_tfs: dict[str, RigidTransform],
    sides: dict[str, float],
    quick: bool = False,
) -> tuple[dict[str, RigidTransform], float]:
    """quick: without the restarts, for narrowing down a conflict."""
    start_r = max(
        (abs(v) for m in mates for v in _mate_residuals(m, base_tfs, bodies, occ_map, sides)), default=0.0
    )
    moving = [oid for oid in free_ids if any(oid in (m.occ_a, m.occ_b) for m in mates)]
    if not moving or start_r <= MATE_TOL:
        return copy.deepcopy(base_tfs), start_r

    search = _Search(mates, occ_map, bodies, moving, base_tfs, sides)
    found: list[tuple[float, np.ndarray, float]] = []
    nearest_miss = (float("inf"), np.zeros(6 * len(moving)))

    tried: list[np.ndarray] = []

    def attempt(start: np.ndarray) -> None:
        nonlocal nearest_miss
        # Parts that are not turned give the same starts several times, and a search repeats itself exactly
        if any(np.array_equal(start, old) for old in tried):
            return
        tried.append(start)
        x, worst = search.run(start)
        if worst <= MATE_TOL:
            found.append((search.cost(x), x, worst))
        elif worst < nearest_miss[0]:
            nearest_miss = (worst, x)

    attempt(np.zeros(6 * len(moving)))
    # A search from where the parts are may still turn them more than needed: compare with the shortest turns
    turned = not found or any(np.linalg.norm(found[0][1][i * 6 + 3 : i * 6 + 6]) > 1e-3 for i in range(len(moving)))
    if turned:
        attempt(search.aligned(mates))
        attempt(search.aligned(mates[::-1]))
    if not found and not quick and len(moving) > 1:
        attempt(_part_by_part(search))
    if not found and not quick:
        for turn in _RESTART_TURNS:
            attempt(search.from_turns({oid: _turn(np.array(turn, dtype=float)) for oid in moving}))
            if len(found) >= _ENOUGH_SOLUTIONS:
                break
    if not found and not quick:
        random = np.random.default_rng(0)  # the same assembly, the same answer
        span = max(100.0, min(nearest_miss[0], 1e5), search.span())
        for _ in range(_MOVED_RESTARTS):
            start = search.from_turns({oid: _turn(random.normal(size=3) * 1.5) for oid in moving})
            for i in range(len(moving)):
                start[i * 6 : i * 6 + 3] = random.uniform(-span, span, 3)
            attempt(start)
            if found:
                break
    if not found:
        return _as_transforms(search, nearest_miss[1]), nearest_miss[0]
    _, x, worst = min(found, key=lambda item: item[0])
    return _as_transforms(search, x), worst


def _part_by_part(search: _Search) -> np.ndarray:
    """A start for a chain: place one part against those already placed, then the next.

    Where mated points lie metres from each other, a small turn of one part moves the next by metres, and the joint
    search follows that curve too slowly to arrive.
    """
    placed = dict(search.base_tfs)
    waiting = list(search.moving)
    done = set(search.fixed)
    while waiting:
        groups = {o: [m for m in search.mates if o in (m.occ_a, m.occ_b) and {m.occ_a, m.occ_b} - {o} <= done]
                  for o in waiting}
        oid = max(waiting, key=lambda o: len(groups[o]))
        if not groups[oid]:
            break
        placed, _ = _solve_mate_subset(
            groups[oid], search.occ_map, search.bodies, [oid], placed, search.sides)
        waiting.remove(oid)
        done.add(oid)

    x = np.zeros(6 * len(search.moving))
    for i, oid in enumerate(search.moving):
        matrix = placed[oid].to_matrix()
        x[i * 6 : i * 6 + 3] = matrix[:3, :3] @ search.pivot[oid] + matrix[:3, 3] - search.place[oid]
        x[i * 6 + 3 : i * 6 + 6] = _turn_vector(matrix[:3, :3] @ search.rotation[oid].T)
    return x


def _as_transforms(search: _Search, x: np.ndarray) -> dict[str, RigidTransform]:
    """Euler angles are written for the answer only; a part that did not turn keeps the angles it had."""
    out = copy.deepcopy(search.base_tfs)
    poses = search.poses(x)
    for i, oid in enumerate(search.moving):
        matrix = poses[oid].to_matrix()
        if np.linalg.norm(x[i * 6 + 3 : i * 6 + 6]) < 1e-9:
            base = out[oid]
            tx, ty, tz = (float(v) for v in matrix[:3, 3])
            out[oid] = RigidTransform(tx, ty, tz, base.rx, base.ry, base.rz)
        else:
            out[oid] = RigidTransform.from_matrix(matrix[:3, :3], matrix[:3, 3])
    return out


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

    def solve(subset: list[Mate], quick: bool) -> tuple[dict[str, RigidTransform], float]:
        return _solve_mate_subset(subset, occ_map, bodies_by_part_id, free_ids, base_tfs, sides, quick)

    def narrowed(quick: bool) -> list[Mate]:
        """Deletion-based MUS finder for mutually exclusive mates."""
        working = list(mates)
        i = 0
        while i < len(working):
            candidate = working[:i] + working[i + 1 :]
            if candidate and solve(candidate, quick)[1] > MATE_TOL:
                working = candidate
            else:
                i += 1
        return working

    # The restarts cost the most exactly when a set cannot be met, so the conflicting group is found without them
    # and only then asked with them. A group that cannot be met proves that the whole set cannot either.
    solved_tfs, max_r = solve(mates, quick=True)
    working: list[Mate] = []
    if max_r > MATE_TOL:
        working = narrowed(quick=True)
        if solve(working, quick=False)[1] <= MATE_TOL:
            solved_tfs, max_r = solve(mates, quick=False)
            if max_r > MATE_TOL:
                working = narrowed(quick=False)
    if max_r > MATE_TOL:
        mus_ids = [m.mate_id for m in working]
        # The whole set can be met either way round only if the conflicting group can: that one is cheap to ask first
        _, either_way = _solve_mate_subset(working, occ_map, bodies_by_part_id, free_ids, base_tfs, {})
        if either_way <= MATE_TOL:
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
