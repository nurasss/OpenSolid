"""2D Parametric Sketch Constraint Solver (SLD-F01).

Supports points, lines, circles, geometric & dimensional constraints,
Jacobian SVD-based Degrees of Freedom (DOF) calculation, and deletion-based
Minimal Unsatisfiable Subset (MUS) conflict detection.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from scipy.optimize import least_squares

SOLVER_TOL = 1e-4
SVD_RANK_TOL = 1e-6

ConstraintKind = Literal[
    "fixed",
    "coincident",
    "horizontal",
    "vertical",
    "perpendicular",
    "parallel",
    "distance",
    "horizontal_distance",
    "vertical_distance",
    "length",
    "radius",
    "diameter",
    "equal_length",
    "point_on_line",
    "angle",
]


@dataclass
class Point2D:
    id: str
    x: float
    y: float
    fixed: bool = False


@dataclass
class Line2D:
    id: str
    p1: str
    p2: str


@dataclass
class Circle2D:
    id: str
    center: str
    radius: float


@dataclass
class SketchConstraint:
    id: str
    kind: ConstraintKind
    entity_ids: list[str]
    value: float | None = None
    unit: str = "mm"


@dataclass
class SketchDocument:
    id: str
    points: dict[str, Point2D] = field(default_factory=dict)
    lines: dict[str, Line2D] = field(default_factory=dict)
    circles: dict[str, Circle2D] = field(default_factory=dict)
    constraints: list[SketchConstraint] = field(default_factory=list)
    last_valid_snapshot: dict[str, Any] | None = None


@dataclass
class SketchSolveResult:
    status: Literal["FULLY_CONSTRAINED", "UNDER_CONSTRAINED", "OVER_CONSTRAINED", "CONFLICT"]
    dof: int
    max_residual: float
    points: dict[str, Point2D]
    lines: dict[str, Line2D]
    circles: dict[str, Circle2D]
    conflicting_constraint_ids: list[str]
    redundant_constraint_ids: list[str]
    message: str
    used_last_valid: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "dof": self.dof,
            "maxResidual": round(self.max_residual, 8),
            "points": {
                k: {"id": p.id, "x": round(p.x, 6), "y": round(p.y, 6), "fixed": p.fixed}
                for k, p in self.points.items()
            },
            "lines": {
                k: {"id": ln.id, "p1": ln.p1, "p2": ln.p2} for k, ln in self.lines.items()
            },
            "circles": {
                k: {"id": c.id, "center": c.center, "radius": round(c.radius, 6)}
                for k, c in self.circles.items()
            },
            "conflictingConstraintIds": self.conflicting_constraint_ids,
            "redundantConstraintIds": self.redundant_constraint_ids,
            "message": self.message,
            "usedLastValid": self.used_last_valid,
        }


def _constraint_value_internal(c: SketchConstraint) -> float:
    if c.value is None:
        return 0.0
    if c.kind == "angle":
        return math.radians(c.value) if c.unit.lower() == "deg" else float(c.value)
    unit = c.unit.lower()
    scale = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}.get(unit, 1.0)
    return float(c.value) * scale


def _snapshot_entities(doc: SketchDocument) -> dict[str, Any]:
    return {
        "points": {
            k: {"id": p.id, "x": p.x, "y": p.y, "fixed": p.fixed} for k, p in doc.points.items()
        },
        "lines": {k: {"id": ln.id, "p1": ln.p1, "p2": ln.p2} for k, ln in doc.lines.items()},
        "circles": {
            k: {"id": c.id, "center": c.center, "radius": c.radius}
            for k, c in doc.circles.items()
        },
    }


def _restore_entities(
    snap: dict[str, Any],
) -> tuple[dict[str, Point2D], dict[str, Line2D], dict[str, Circle2D]]:
    pts = {k: Point2D(**v) for k, v in snap["points"].items()}
    lns = {k: Line2D(**v) for k, v in snap["lines"].items()}
    circs = {k: Circle2D(**v) for k, v in snap["circles"].items()}
    return pts, lns, circs


def _build_var_layout(
    points: dict[str, Point2D],
    circles: dict[str, Circle2D],
) -> tuple[list[tuple[str, str]], np.ndarray, list[float], list[float]]:
    keys: list[tuple[str, str]] = []
    x0: list[float] = []
    lb: list[float] = []
    ub: list[float] = []
    for pid in sorted(points.keys()):
        p = points[pid]
        keys.append(("px", pid))
        x0.append(float(p.x))
        lb.append(-np.inf)
        ub.append(np.inf)
        keys.append(("py", pid))
        x0.append(float(p.y))
        lb.append(-np.inf)
        ub.append(np.inf)
    for cid in sorted(circles.keys()):
        c = circles[cid]
        keys.append(("cr", cid))
        x0.append(max(float(c.radius), 1e-3))
        lb.append(1e-4)
        ub.append(np.inf)
    return keys, np.array(x0, dtype=float), lb, ub


def _unpack(
    x: np.ndarray,
    keys: list[tuple[str, str]],
) -> tuple[dict[str, list[float]], dict[str, float]]:
    pts: dict[str, list[float]] = {}
    rads: dict[str, float] = {}
    for val, (kind, eid) in zip(x, keys, strict=True):
        if kind == "px":
            pts.setdefault(eid, [0.0, 0.0])[0] = float(val)
        elif kind == "py":
            pts.setdefault(eid, [0.0, 0.0])[1] = float(val)
        elif kind == "cr":
            rads[eid] = float(val)
    return pts, rads


def _constraint_residuals(
    c: SketchConstraint,
    pts: dict[str, list[float]],
    rads: dict[str, float],
    lines: dict[str, Line2D],
    base_points: dict[str, Point2D],
) -> list[float]:
    val = _constraint_value_internal(c)
    e = c.entity_ids
    kind = c.kind

    def lvec(lid: str) -> tuple[float, float, list[float], list[float]]:
        ln = lines[lid]
        p1, p2 = pts[ln.p1], pts[ln.p2]
        return p2[0] - p1[0], p2[1] - p1[1], p1, p2

    if kind == "fixed":
        pid = e[0]
        bp = base_points[pid]
        tx = float(c.value) if c.value is not None and len(e) == 1 and c.unit == "x" else bp.x
        ty = bp.y
        return [pts[pid][0] - tx, pts[pid][1] - ty]

    if kind == "coincident":
        p1, p2 = pts[e[0]], pts[e[1]]
        return [p1[0] - p2[0], p1[1] - p2[1]]

    if kind == "horizontal":
        if e[0] in lines:
            _, dy, _, _ = lvec(e[0])
            return [dy]
        return [pts[e[0]][1] - pts[e[1]][1]]

    if kind == "vertical":
        if e[0] in lines:
            dx, _, _, _ = lvec(e[0])
            return [dx]
        return [pts[e[0]][0] - pts[e[1]][0]]

    if kind == "perpendicular":
        dx1, dy1, _, _ = lvec(e[0])
        dx2, dy2, _, _ = lvec(e[1])
        len1 = math.hypot(dx1, dy1) or 1.0
        len2 = math.hypot(dx2, dy2) or 1.0
        # Normalized dot product preserves stable conditioning across line scales
        return [((dx1 * dx2 + dy1 * dy2) / (len1 * len2)) * 10.0]

    if kind == "parallel":
        dx1, dy1, _, _ = lvec(e[0])
        dx2, dy2, _, _ = lvec(e[1])
        len1 = math.hypot(dx1, dy1) or 1.0
        len2 = math.hypot(dx2, dy2) or 1.0
        return [((dx1 * dy2 - dy1 * dx2) / (len1 * len2)) * 10.0]

    if kind == "length":
        dx, dy, _, _ = lvec(e[0])
        return [math.hypot(dx, dy) - val]

    if kind == "distance":
        if len(e) == 1 and e[0] in lines:
            dx, dy, _, _ = lvec(e[0])
            return [math.hypot(dx, dy) - val]
        if len(e) == 2 and e[0] in pts and e[1] in pts:
            p1, p2 = pts[e[0]], pts[e[1]]
            return [math.hypot(p2[0] - p1[0], p2[1] - p1[1]) - val]
        if len(e) == 2 and e[0] in pts and e[1] in lines:
            p = pts[e[0]]
            dx, dy, p1, _ = lvec(e[1])
            seg_len = math.hypot(dx, dy) or 1.0
            dist = abs(dx * (p[1] - p1[1]) - dy * (p[0] - p1[0])) / seg_len
            return [dist - val]
        raise ValueError(f"Unsupported entity_ids for distance constraint {c.id}: {e}")

    if kind == "horizontal_distance":
        if len(e) == 1 and e[0] in lines:
            dx, _, _, _ = lvec(e[0])
            return [abs(dx) - val]
        return [abs(pts[e[1]][0] - pts[e[0]][0]) - val]

    if kind == "vertical_distance":
        if len(e) == 1 and e[0] in lines:
            _, dy, _, _ = lvec(e[0])
            return [abs(dy) - val]
        return [abs(pts[e[1]][1] - pts[e[0]][1]) - val]

    if kind == "radius":
        return [rads[e[0]] - val]

    if kind == "diameter":
        return [2.0 * rads[e[0]] - val]

    if kind == "equal_length":
        dx1, dy1, _, _ = lvec(e[0])
        dx2, dy2, _, _ = lvec(e[1])
        return [math.hypot(dx1, dy1) - math.hypot(dx2, dy2)]

    if kind == "point_on_line":
        p = pts[e[0]]
        dx, dy, p1, _ = lvec(e[1])
        seg_len = math.hypot(dx, dy) or 1.0
        return [(dx * (p[1] - p1[1]) - dy * (p[0] - p1[0])) / seg_len]

    if kind == "angle":
        dx1, dy1, _, _ = lvec(e[0])
        dx2, dy2, _, _ = lvec(e[1])
        len1 = math.hypot(dx1, dy1) or 1.0
        len2 = math.hypot(dx2, dy2) or 1.0
        cos_theta = max(-1.0, min(1.0, (dx1 * dx2 + dy1 * dy2) / (len1 * len2)))
        return [(cos_theta - math.cos(val)) * 10.0]

    raise ValueError(f"Unsupported sketch constraint kind: {kind}")


def _build_effective_constraints(doc: SketchDocument) -> list[SketchConstraint]:
    """Include implicit fixed constraints from Point2D.fixed flags."""
    eff = list(doc.constraints)
    explicit_fixed = {c.entity_ids[0] for c in eff if c.kind == "fixed" and c.entity_ids}
    for pid, p in sorted(doc.points.items()):
        if p.fixed and pid not in explicit_fixed:
            eff.append(
                SketchConstraint(
                    id=f"__fixed__:{pid}",
                    kind="fixed",
                    entity_ids=[pid],
                )
            )
    return eff


def _run_lsq(
    constraints: list[SketchConstraint],
    keys: list[tuple[str, str]],
    x0: np.ndarray,
    lb: list[float],
    ub: list[float],
    lines: dict[str, Line2D],
    base_points: dict[str, Point2D],
) -> tuple[np.ndarray, float, np.ndarray | None, list[tuple[str, int]]]:
    if not keys:
        return x0, 0.0, None, []
    if not constraints:
        return x0, 0.0, np.zeros((0, len(keys))), []

    def fun(x: np.ndarray) -> np.ndarray:
        pts, rads = _unpack(x, keys)
        res: list[float] = []
        for c in constraints:
            res.extend(_constraint_residuals(c, pts, rads, lines, base_points))
        return np.array(res, dtype=float)

    # Probe row mapping per constraint
    pts0, rads0 = _unpack(x0, keys)
    row_spans: list[tuple[str, int]] = []
    for c in constraints:
        r = _constraint_residuals(c, pts0, rads0, lines, base_points)
        row_spans.append((c.id, len(r)))

    # Use LM when unconstrained bounds allow it (better numerical behavior on square/over systems)
    has_bounds = any(np.isfinite(b) for b in lb) or any(np.isfinite(b) for b in ub)
    method = "trf" if (has_bounds or sum(n for _, n in row_spans) < len(keys)) else "trf"
    bounds = (lb, ub) if has_bounds else (-np.inf, np.inf)

    result = least_squares(
        fun,
        x0,
        method=method,
        bounds=bounds,
        ftol=1e-12,
        xtol=1e-12,
        gtol=1e-12,
        max_nfev=600,
    )
    max_res = float(np.max(np.abs(result.fun))) if result.fun.size else 0.0
    return result.x, max_res, result.jac, row_spans


def _is_satisfiable(
    subset: list[SketchConstraint],
    keys: list[tuple[str, str]],
    x0: np.ndarray,
    lb: list[float],
    ub: list[float],
    lines: dict[str, Line2D],
    base_points: dict[str, Point2D],
) -> bool:
    _, max_res, _, _ = _run_lsq(subset, keys, x0, lb, ub, lines, base_points)
    return max_res <= SOLVER_TOL


def _find_minimal_conflict_subset(
    constraints: list[SketchConstraint],
    keys: list[tuple[str, str]],
    x0: np.ndarray,
    lb: list[float],
    ub: list[float],
    lines: dict[str, Line2D],
    base_points: dict[str, Point2D],
) -> list[str]:
    """Deletion-based MUS finder returning the minimal unsatisfiable subset of constraints."""
    working = list(constraints)
    # Iterate in reverse so later conflicting constraints are preserved only when truly part of MUS
    i = 0
    while i < len(working):
        candidate = working[:i] + working[i + 1 :]
        if not candidate:
            i += 1
            continue
        if not _is_satisfiable(candidate, keys, x0, lb, ub, lines, base_points):
            # Still unsatisfiable without working[i] -> working[i] is not needed in the MUS
            working = candidate
        else:
            i += 1
    return [c.id for c in working if not c.id.startswith("__fixed__:")]


def _find_redundant_constraints(
    jac: np.ndarray,
    row_spans: list[tuple[str, int]],
    total_rank: int,
) -> list[str]:
    """Identify linearly dependent (redundant) constraints in a consistent system."""
    if jac.size == 0 or jac.shape[0] <= total_rank:
        return []
    redundant: list[str] = []
    # Compute row slices for each constraint
    slices: list[tuple[str, int, int]] = []
    offset = 0
    for cid, count in row_spans:
        slices.append((cid, offset, offset + count))
        offset += count

    # Check incrementally in order: a constraint is redundant if its rows do not increase matrix rank
    kept_rows: list[np.ndarray] = []
    kept_rank = 0
    for cid, start, end in slices:
        if cid.startswith("__fixed__:"):
            kept_rows.append(jac[start:end])
            kept_rank = int(np.linalg.matrix_rank(np.vstack(kept_rows), tol=SVD_RANK_TOL))
            continue
        trial = np.vstack([*kept_rows, jac[start:end]]) if kept_rows else jac[start:end]
        trial_rank = int(np.linalg.matrix_rank(trial, tol=SVD_RANK_TOL))
        if trial_rank == kept_rank:
            redundant.append(cid)
        else:
            kept_rows.append(jac[start:end])
            kept_rank = trial_rank
    return redundant


def solve_sketch(doc: SketchDocument, update_doc: bool = True) -> SketchSolveResult:
    """Solve parametric sketch constraints and compute exact DOF & conflicts."""
    pts_copy = copy.deepcopy(doc.points)
    lns_copy = copy.deepcopy(doc.lines)
    circs_copy = copy.deepcopy(doc.circles)
    eff = _build_effective_constraints(doc)

    keys, x0, lb, ub = _build_var_layout(pts_copy, circs_copy)
    sol_x, max_res, jac, row_spans = _run_lsq(eff, keys, x0, lb, ub, lns_copy, pts_copy)

    if max_res > SOLVER_TOL:
        # Conflict! Run deletion-based MUS finder and preserve last valid state.
        mus = _find_minimal_conflict_subset(eff, keys, x0, lb, ub, lns_copy, pts_copy)
        if not mus:
            # Implicit fixed vs explicit constraint conflict: return all non-fixed constraints
            mus = [c.id for c in doc.constraints]
        if doc.last_valid_snapshot is not None:
            lv_pts, lv_lns, lv_circs = _restore_entities(doc.last_valid_snapshot)
            used_last = True
        else:
            lv_pts, lv_lns, lv_circs = pts_copy, lns_copy, circs_copy
            used_last = False
        return SketchSolveResult(
            status="CONFLICT",
            dof=0,
            max_residual=max_res,
            points=lv_pts,
            lines=lv_lns,
            circles=lv_circs,
            conflicting_constraint_ids=mus,
            redundant_constraint_ids=[],
            message=(
                f"Conflicting constraints detected (minimal group: {', '.join(mus)}). "
                "Previous valid sketch geometry preserved."
            ),
            used_last_valid=used_last,
        )

    # Consistent solution: apply solved coordinates
    solved_pts_map, solved_rads = _unpack(sol_x, keys)
    for pid, xy in solved_pts_map.items():
        pts_copy[pid].x = xy[0]
        pts_copy[pid].y = xy[1]
    for cid, r in solved_rads.items():
        circs_copy[cid].radius = r

    # Exact Jacobian SVD rank -> DOF
    if jac is not None and jac.size > 0:
        sv = np.linalg.svd(jac, compute_uv=False)
        tol = SVD_RANK_TOL * max(1.0, float(sv[0])) if sv.size else SVD_RANK_TOL
        rank = int(np.sum(sv > tol))
    else:
        rank = 0
    num_vars = len(keys)
    dof = max(0, num_vars - rank)
    redundant = (
        _find_redundant_constraints(jac, row_spans, rank) if jac is not None else []
    )

    if redundant:
        status: Literal[
            "FULLY_CONSTRAINED", "UNDER_CONSTRAINED", "OVER_CONSTRAINED", "CONFLICT"
        ] = "OVER_CONSTRAINED"
        msg = f"Consistent but over-constrained (redundant: {', '.join(redundant)})."
    elif dof == 0:
        status = "FULLY_CONSTRAINED"
        msg = "Sketch is fully constrained (DOF = 0)."
    else:
        status = "UNDER_CONSTRAINED"
        msg = f"Sketch is under-constrained (DOF = {dof})."

    if update_doc:
        doc.points = copy.deepcopy(pts_copy)
        doc.circles = copy.deepcopy(circs_copy)
        doc.last_valid_snapshot = _snapshot_entities(doc)

    return SketchSolveResult(
        status=status,
        dof=dof,
        max_residual=max_res,
        points=pts_copy,
        lines=lns_copy,
        circles=circs_copy,
        conflicting_constraint_ids=[],
        redundant_constraint_ids=redundant,
        message=msg,
        used_last_valid=False,
    )


def extract_closed_profiles(
    doc: SketchDocument,
) -> list[dict[str, Any]]:
    """Extract ordered closed 2D profiles (polygons/rectangles and circles) from a sketch."""
    profiles: list[dict[str, Any]] = []

    # Circles are standalone closed loops
    for cid in sorted(doc.circles.keys()):
        c = doc.circles[cid]
        center = doc.points[c.center]
        profiles.append(
            {
                "kind": "circle",
                "id": cid,
                "center": [center.x, center.y],
                "radius": c.radius,
            }
        )

    # Build adjacency graph over line endpoints (snapped to 1e-4 mm for coincident points)
    def snap_key(pid: str) -> tuple[int, int]:
        p = doc.points[pid]
        return (round(p.x * 1000), round(p.y * 1000))

    adj: dict[tuple[int, int], list[tuple[tuple[int, int], str]]] = {}
    key_coords: dict[tuple[int, int], tuple[float, float]] = {}
    for lid in sorted(doc.lines.keys()):
        ln = doc.lines[lid]
        k1, k2 = snap_key(ln.p1), snap_key(ln.p2)
        if k1 == k2:
            continue
        key_coords[k1] = (doc.points[ln.p1].x, doc.points[ln.p1].y)
        key_coords[k2] = (doc.points[ln.p2].x, doc.points[ln.p2].y)
        adj.setdefault(k1, []).append((k2, lid))
        adj.setdefault(k2, []).append((k1, lid))

    visited_edges: set[str] = set()
    for lid in sorted(doc.lines.keys()):
        if lid in visited_edges:
            continue
        ln = doc.lines[lid]
        start, curr = snap_key(ln.p1), snap_key(ln.p2)
        if start == curr:
            continue
        loop_keys = [start, curr]
        loop_edges = [lid]
        visited_edges.add(lid)
        prev = start
        while curr != start:
            nxt_candidates = [
                (nk, elid) for nk, elid in adj.get(curr, []) if elid not in visited_edges
            ]
            if not nxt_candidates:
                break
            nxt, nxt_edge = nxt_candidates[0]
            visited_edges.add(nxt_edge)
            loop_edges.append(nxt_edge)
            if nxt == start:
                curr = nxt
                break
            loop_keys.append(nxt)
            prev, curr = curr, nxt
            _ = prev
        if curr == start and len(loop_keys) >= 3:
            pts_2d = [[key_coords[k][0], key_coords[k][1]] for k in loop_keys]
            # Ensure CCW orientation via signed shoelace area
            area2 = sum(
                pts_2d[i][0] * pts_2d[(i + 1) % len(pts_2d)][1]
                - pts_2d[(i + 1) % len(pts_2d)][0] * pts_2d[i][1]
                for i in range(len(pts_2d))
            )
            if area2 < 0:
                pts_2d.reverse()
                loop_edges.reverse()
            profiles.append(
                {
                    "kind": "polygon",
                    "id": f"loop_{loop_edges[0]}",
                    "vertices": pts_2d,
                    "edgeIds": loop_edges,
                }
            )
    return profiles


def make_rectangle_sketch(
    sketch_id: str,
    width: float,
    height: float,
    origin_x: float = 0.0,
    origin_y: float = 0.0,
    fix_origin: bool = True,
) -> SketchDocument:
    """Create a fully constrained parametric rectangle sketch (DOF = 0)."""
    pts = {
        "p0": Point2D("p0", origin_x, origin_y, fixed=fix_origin),
        "p1": Point2D("p1", origin_x + width, origin_y),
        "p2": Point2D("p2", origin_x + width, origin_y + height),
        "p3": Point2D("p3", origin_x, origin_y + height),
    }
    lns = {
        "l0": Line2D("l0", "p0", "p1"),
        "l1": Line2D("l1", "p1", "p2"),
        "l2": Line2D("l2", "p2", "p3"),
        "l3": Line2D("l3", "p3", "p0"),
    }
    cons = [
        SketchConstraint("c_h0", "horizontal", ["l0"]),
        SketchConstraint("c_perp1", "perpendicular", ["l0", "l1"]),
        SketchConstraint("c_perp2", "perpendicular", ["l1", "l2"]),
        SketchConstraint("c_perp3", "perpendicular", ["l2", "l3"]),
        SketchConstraint("c_w", "length", ["l0"], value=width, unit="mm"),
        SketchConstraint("c_h", "length", ["l1"], value=height, unit="mm"),
    ]
    return SketchDocument(id=sketch_id, points=pts, lines=lns, constraints=cons)
