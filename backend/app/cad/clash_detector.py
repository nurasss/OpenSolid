"""Assembly clash & interference detection (SLD-F05).

Distinguishes exact face touching (zero intersection volume -> TOUCHING, NOT a clash)
and sub-tolerance overlap (penetrationDepth <= toleranceMm -> WITHIN_TOLERANCE)
from true interference (volume > 0 and penetrationDepth > toleranceMm -> CLASH).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.cad.assembly_solver import Occurrence
from app.cad.kernel import (
    MODEL_LINEAR_TOL_MM,
    BodyResult,
    boolean_common_volume,
    compute_bbox,
    transform_shape,
)

ClashKind = Literal["CLASH", "TOUCHING", "WITHIN_TOLERANCE"]


@dataclass
class ClashPair:
    occ_a: str
    occ_b: str
    kind: ClashKind
    intersection_volume_mm3: float
    penetration_depth_mm: float
    tolerance_mm: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "occA": self.occ_a,
            "occB": self.occ_b,
            "kind": self.kind,
            "intersectionVolumeMm3": round(self.intersection_volume_mm3, 6),
            "penetrationDepthMm": round(self.penetration_depth_mm, 6),
            "toleranceMm": self.tolerance_mm,
        }


def detect_clashes(
    occurrences: list[Occurrence],
    bodies_by_part_id: dict[str, BodyResult],
    tolerance_mm: float = MODEL_LINEAR_TOL_MM,
) -> dict[str, Any]:
    """Run broad-phase AABB + narrow-phase OCCT BRepAlgoAPI_Common clash checks."""
    transformed: list[tuple[Occurrence, Any, Any]] = []
    for occ in occurrences:
        body = bodies_by_part_id.get(occ.part_id)
        if body is None:
            continue
        tshape = transform_shape(body.shape, occ.transform.to_matrix())
        tbbox = compute_bbox(tshape)
        transformed.append((occ, tshape, tbbox))

    clashes: list[ClashPair] = []
    touching: list[ClashPair] = []
    within_tol: list[ClashPair] = []

    n = len(transformed)
    for i in range(n):
        occ_a, shape_a, bb_a = transformed[i]
        for j in range(i + 1, n):
            occ_b, shape_b, bb_b = transformed[j]
            if not bb_a.overlaps(bb_b, tol=tolerance_mm):
                continue

            inter_vol, inter_bb = boolean_common_volume(shape_a, shape_b)
            # Volume tolerance scaled to avoid floating-point dust on coincident planes
            vol_eps = max(1e-6, tolerance_mm**3)
            if inter_vol <= vol_eps:
                touching.append(
                    ClashPair(
                        occ_a=occ_a.occurrence_id,
                        occ_b=occ_b.occurrence_id,
                        kind="TOUCHING",
                        intersection_volume_mm3=0.0,
                        penetration_depth_mm=0.0,
                        tolerance_mm=tolerance_mm,
                    )
                )
                continue

            sx, sy, sz = inter_bb.size
            penetration = min(sx, sy, sz)
            if penetration > tolerance_mm:
                clashes.append(
                    ClashPair(
                        occ_a=occ_a.occurrence_id,
                        occ_b=occ_b.occurrence_id,
                        kind="CLASH",
                        intersection_volume_mm3=inter_vol,
                        penetration_depth_mm=penetration,
                        tolerance_mm=tolerance_mm,
                    )
                )
            else:
                within_tol.append(
                    ClashPair(
                        occ_a=occ_a.occurrence_id,
                        occ_b=occ_b.occurrence_id,
                        kind="WITHIN_TOLERANCE",
                        intersection_volume_mm3=inter_vol,
                        penetration_depth_mm=penetration,
                        tolerance_mm=tolerance_mm,
                    )
                )

    return {
        "toleranceMm": tolerance_mm,
        "hasClash": len(clashes) > 0,
        "clashes": [c.to_dict() for c in clashes],
        "touching": [t.to_dict() for t in touching],
        "withinTolerance": [w.to_dict() for w in within_tol],
    }
