"""A solved part is never turned over silently (SLD-MATE-ORIENTATION), and a DOF number is true or absent (SLD-DOF)."""

from __future__ import annotations

import math
import random

import pytest

from app.cad.assembly_solver import Mate, Occurrence, RigidTransform, solve_assembly

FLOOR = {"point": [56.0, 28.0, 5.0], "normal": [0.0, 0.0, 1.0]}
END = {"point": [4.0, 4.0, 0.0], "normal": [0.0, 0.0, -1.0]}  # the outward normal of the pin's end face
STARTS = [(200, 0, 44), (0, 0, 44), (52, 24, 30), (52, 24, 8), (100, 60, 20), (-50, 10, 60), (52, 24, 5), (60, 20, 100)]


def _solve(mates, b: RigidTransform):
    occs = [Occurrence("A", "a", 1, "A", grounded=True), Occurrence("B", "b", 1, "B", transform=b)]
    return solve_assembly(occs, mates, {})


def _mates(*kinds: str, ref_a=FLOOR, ref_b=END):
    return [Mate(k, k, "A", ref_a, "B", ref_b) for k in kinds]


def _up(result) -> float:
    return float(result.transforms["B"].to_matrix()[2, 2])  # 1: not turned over


@pytest.mark.parametrize("start", STARTS)
def test_a_pin_is_seated_without_being_turned_over(start: tuple[float, float, float]) -> None:
    r = _solve(_mates("coincident_plane", "coaxial"), RigidTransform(*start))
    assert r.status == "SOLVED", r.message
    assert _up(r) == pytest.approx(1.0, abs=1e-4)
    seat = r.transforms["B"].to_matrix() @ [4.0, 4.0, 0.0, 1.0]
    assert seat[:3] == pytest.approx([56.0, 28.0, 5.0], abs=1e-3)


def test_a_pose_that_is_already_turned_over_on_purpose_stays() -> None:
    flush = {"point": [4.0, 4.0, 0.0], "normal": [0.0, 0.0, 1.0]}  # same direction: the faces are flush
    r = _solve(_mates("coincident_plane", ref_b=flush), RigidTransform(10, 10, 20))
    assert r.status == "SOLVED" and _up(r) == pytest.approx(1.0, abs=1e-4)


def test_mates_that_need_a_part_turned_over_are_reported_not_applied() -> None:
    other = {"point": [4.0, 4.0, 20.0], "normal": [0.0, 0.0, 1.0]}
    side = {"point": [0.0, 0.0, -15.0], "normal": [0.0, 0.0, 1.0]}
    mates = [Mate("floor", "coincident_plane", "A", FLOOR, "B", END), Mate("top", "coincident_plane", "A", side, "B", other)]
    start = RigidTransform(1, 2, 3)  # the pin would have to hang upside down to reach both
    r = _solve(mates, start)
    assert r.status == "CONFLICT", r.transforms["B"]
    assert r.transforms["B"] == start


# ---------------- Degrees of freedom ----------------
@pytest.mark.parametrize(("kinds", "dof"), [
    (("coincident_plane",), 3), (("parallel_plane",), 4), (("coaxial",), 2),
    (("coincident_plane", "coaxial"), 1), (("coincident_plane", "parallel_plane"), 3), (("coaxial", "coaxial"), 2),
])
def test_dof_counts_independent_constraints(kinds: tuple[str, ...], dof: int) -> None:
    mates = [Mate(f"{k}{i}", k, "A", FLOOR, "B", END) for i, k in enumerate(kinds)]
    r = _solve(mates, RigidTransform(52, 24, 8, 0, 0, math.pi / 7))
    assert r.status == "SOLVED", r.message
    assert r.dof_per_occurrence == {"A": 0, "B": dof}


def test_dof_of_a_distance_mate_and_of_a_free_part() -> None:
    mate = Mate("d", "distance", "A", FLOOR, "B", END, {"distanceMm": 10.0})
    assert _solve([mate], RigidTransform(52, 24, 30)).dof_per_occurrence == {"A": 0, "B": 5}
    assert _solve([], RigidTransform()).dof_per_occurrence == {"A": 0, "B": 6}


def test_dof_is_not_shown_where_it_cannot_be_counted_per_part() -> None:
    occs = [Occurrence("A", "a", 1, "A", grounded=True), Occurrence("B", "b", 1, "B"), Occurrence("C", "c", 1, "C")]
    chain = [Mate("m1", "coincident_plane", "A", FLOOR, "B", END), Mate("m2", "coincident_plane", "B", FLOOR, "C", END)]
    assert solve_assembly(occs, chain, {}).dof_per_occurrence == {"A": 0}
    limit = Mate("l", "limit_translation", "A", FLOOR, "B", END, {"minMm": 0.0, "maxMm": 5.0})
    assert _solve([limit], RigidTransform(0, 0, 50)).dof_per_occurrence == {"A": 0}


# ---------------- Precision of the angle (SLD-MATE-PRECISION) ----------------
@pytest.mark.parametrize("kind", ["coincident_plane", "offset_plane", "parallel_plane"])
def test_a_solved_plane_is_not_tilted_beyond_the_model_tolerance(kind: str) -> None:
    rng = random.Random(7)
    worst = 0.0
    for _ in range(40):
        start = [rng.uniform(-80, 80) for _ in range(3)] + [rng.uniform(-1.4, 1.4) for _ in range(3)]
        r = _solve(_mates(kind), RigidTransform(*start))
        assert r.status == "SOLVED", r.message
        normal = r.transforms["B"].to_matrix()[:3, :3] @ END["normal"]
        worst = max(worst, math.hypot(normal[0], normal[1]))
    assert worst < 1e-4  # 0.01 mm on 100 mm


# ---------------- A part that only has to slide is not thrown about (SLD-MATE-FAR) ----------------
@pytest.mark.parametrize("kind", ["coincident_plane", "parallel_plane", "coaxial"])
@pytest.mark.parametrize("start", [(120, 0, 0), (-400, 250, 90), (30, 300, -200)])
def test_a_distant_part_is_mated_without_being_spun(kind: str, start: tuple[float, float, float]) -> None:
    face = {"point": [49.0, 25.0, 12.0], "normal": [0.0, 0.0, 1.0]}
    under = {"point": [49.0, 25.0, 0.0], "normal": [0.0, 0.0, -1.0]}
    r = _solve(_mates(kind, ref_a=face, ref_b=under), RigidTransform(*start))
    assert r.status == "SOLVED", r.message
    turned = r.transforms["B"]
    assert max(abs(turned.rx), abs(turned.ry), abs(turned.rz)) < 1e-3, turned
    if kind == "coincident_plane":
        assert [turned.tx, turned.ty, turned.tz] == pytest.approx([start[0], start[1], 12.0], abs=1e-2)
