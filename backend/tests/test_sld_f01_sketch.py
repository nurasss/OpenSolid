"""Unit tests for 2D parametric sketch solver (SLD-F01)."""

from __future__ import annotations

import math

from app.cad.sketch_solver import (
    Circle2D,
    Line2D,
    Point2D,
    SketchConstraint,
    SketchDocument,
    extract_closed_profiles,
    make_rectangle_sketch,
    solve_sketch,
)


def test_fully_constrained_square_zero_dof() -> None:
    sq = make_rectangle_sketch("sk_sq", 50.0, 50.0)
    res = solve_sketch(sq)
    assert res.status == "FULLY_CONSTRAINED"
    assert res.dof == 0
    assert res.max_residual < 1e-4
    # Verify exact side lengths after solving
    p0, p1, p2 = res.points["p0"], res.points["p1"], res.points["p2"]
    assert math.isclose(math.hypot(p1.x - p0.x, p1.y - p0.y), 50.0, abs_tol=1e-4)
    assert math.isclose(math.hypot(p2.x - p1.x, p2.y - p1.y), 50.0, abs_tol=1e-4)


def test_under_constrained_square_has_positive_dof() -> None:
    pts = {
        "p0": Point2D("p0", 0.0, 0.0, fixed=True),
        "p1": Point2D("p1", 10.0, 0.0),
        "p2": Point2D("p2", 10.0, 10.0),
    }
    lns = {"l0": Line2D("l0", "p0", "p1"), "l1": Line2D("l1", "p1", "p2")}
    doc = SketchDocument(
        id="sk_under",
        points=pts,
        lines=lns,
        constraints=[SketchConstraint("c_h0", "horizontal", ["l0"])],
    )
    res = solve_sketch(doc)
    assert res.status == "UNDER_CONSTRAINED"
    assert res.dof > 0


def test_contradicting_dimension_detected_as_minimal_conflict() -> None:
    sq = make_rectangle_sketch("sk_conflict", 50.0, 50.0)
    first = solve_sketch(sq)
    assert first.status == "FULLY_CONSTRAINED"

    # Add a contradicting length constraint on the same line l0 (60 mm vs 50 mm)
    sq.constraints.append(SketchConstraint("c_w_conflict", "length", ["l0"], value=60.0, unit="mm"))
    res = solve_sketch(sq)
    assert res.status == "CONFLICT"
    assert res.used_last_valid is True
    # Minimal conflicting group must contain the contradicting pair (c_w and c_w_conflict)
    assert set(res.conflicting_constraint_ids) == {"c_w", "c_w_conflict"}
    # Previous valid geometry preserved (l0 still 50 mm)
    assert math.isclose(res.points["p1"].x - res.points["p0"].x, 50.0, abs_tol=1e-4)


def test_circle_radius_and_profile_extraction() -> None:
    doc = SketchDocument(
        id="sk_circ",
        points={"c0": Point2D("c0", 20.0, 25.0, fixed=True)},
        circles={"circ0": Circle2D("circ0", "c0", 5.0)},
        constraints=[SketchConstraint("c_r", "diameter", ["circ0"], value=10.0, unit="mm")],
    )
    res = solve_sketch(doc)
    assert res.status == "FULLY_CONSTRAINED"
    assert res.dof == 0
    assert math.isclose(res.circles["circ0"].radius, 5.0, abs_tol=1e-4)
    profs = extract_closed_profiles(doc)
    assert len(profs) == 1
    assert profs[0]["kind"] == "circle"
    assert math.isclose(profs[0]["radius"], 5.0, abs_tol=1e-4)


def test_unit_aware_constraint_cm_to_mm() -> None:
    sq = make_rectangle_sketch("sk_cm", 100.0, 50.0)
    # Replace width constraint with 12 cm -> expects 120 mm
    for c in sq.constraints:
        if c.id in ("c_w", "c_w2"):
            c.value = 12.0
            c.unit = "cm"
    res = solve_sketch(sq)
    assert res.status == "FULLY_CONSTRAINED"
    assert math.isclose(res.points["p1"].x - res.points["p0"].x, 120.0, abs_tol=1e-4)
