"""Poses the solver is asked for on the screen (SLD-MATE-GIMBAL, -LARGE, -TURN, acceptance of 89c9e04)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from app.cad.assembly_solver import MATE_TOL, Mate, Occurrence, RigidTransform, solve_assembly


def faces(x: float, y: float, z: float) -> dict[str, dict[str, list[float]]]:
    given = {
        "top": ([x / 2, y / 2, z], [0, 0, 1]), "bottom": ([x / 2, y / 2, 0], [0, 0, -1]),
        "left": ([0, y / 2, z / 2], [-1, 0, 0]), "right": ([x, y / 2, z / 2], [1, 0, 0]),
        "front": ([x / 2, 0, z / 2], [0, -1, 0]), "back": ([x / 2, y, z / 2], [0, 1, 0]),
    }
    return {name: {"point": p, "normal": n} for name, (p, n) in given.items()}


def solve(size: tuple[float, float, float], kind: str, face_a: str, face_b: str, start: RigidTransform, **parameters: float):
    f = faces(*size)
    occurrences = [Occurrence("A", "p", 1, "a", grounded=True), Occurrence("B", "p", 1, "a", transform=start)]
    return solve_assembly(occurrences, [Mate("m", kind, "A", f[face_a], "B", f[face_b], parameters)], {})  # type: ignore[arg-type]


def turned_degrees(before: RigidTransform, after: RigidTransform) -> float:
    change = after.to_matrix()[:3, :3] @ before.to_matrix()[:3, :3].T
    return math.degrees(math.acos(max(-1.0, min(1.0, (float(np.trace(change)) - 1) / 2))))


def needed_degrees(kind: str, size: tuple[float, float, float], face_a: str, face_b: str, start: RigidTransform) -> float:
    f = faces(*size)
    na = np.array(f[face_a]["normal"], float)
    nb = start.to_matrix()[:3, :3] @ np.array(f[face_b]["normal"], float)
    along = float(na @ nb)
    side = math.copysign(1.0, along) if abs(along) > 0.1 else (math.copysign(1.0, along or 1) if kind == "coaxial" else -1.0)
    return math.degrees(math.acos(max(-1.0, min(1.0, side * along))))


@pytest.mark.parametrize("ry", [math.pi / 2, -math.pi / 2, math.pi / 2 - 1e-7])
def test_a_part_at_ninety_degrees_about_y_can_still_be_turned(ry: float) -> None:
    for face_b in ("top", "bottom", "left", "right", "front", "back"):
        start = RigidTransform(rx=0.3, ry=ry, rz=-0.4)
        result = solve((100, 50, 10), "parallel_plane", "top", face_b, start)
        assert result.status == "SOLVED", (face_b, result.max_residual)


def test_the_three_steps_from_the_screen_that_ended_in_a_false_conflict() -> None:
    pose = RigidTransform()
    for kind, face_a, face_b in (("coincident_plane", "back", "left"), ("coincident_plane", "back", "top"),
                                 ("parallel_plane", "top", "back")):
        result = solve((100, 50, 10), kind, face_a, face_b, pose)
        assert result.status == "SOLVED", (kind, face_a, face_b, result.max_residual)
        pose = result.transforms["B"]


MATES = [("coincident_plane", {}), ("offset_plane", {"offsetMm": 10.0}), ("offset_plane", {"offsetMm": 5000.0}),
         ("parallel_plane", {}), ("coaxial", {}), ("distance", {"distanceMm": 0.0}), ("distance", {"distanceMm": 500.0})]
STARTS = [RigidTransform(), RigidTransform(10000, -7000, 4000),
          RigidTransform(200, 100, 50, math.radians(30), 0, math.radians(30))]


@pytest.mark.parametrize("size", [(100, 50, 10), (3000, 1500, 100), (10000, 2000, 200)])
@pytest.mark.parametrize("kind,parameters", MATES)
def test_one_face_mate_is_always_met_without_an_extra_turn(size: tuple[float, float, float], kind: str,
                                                           parameters: dict[str, float]) -> None:
    for start in STARTS:
        for face_a in ("top", "left"):
            for face_b in ("top", "bottom", "left", "right", "front", "back"):
                result = solve(size, kind, face_a, face_b, start, **parameters)
                assert result.status == "SOLVED", (face_a, face_b, start, result.max_residual)
                assert result.max_residual <= MATE_TOL
                need = 0.0 if kind == "distance" else needed_degrees(kind, size, face_a, face_b, start)
                assert turned_degrees(start, result.transforms["B"]) <= need + 1.0, (face_a, face_b, start, need)


def test_angles_of_an_answer_give_back_the_same_turn_also_at_the_poles() -> None:
    for ry in (math.pi / 2, -math.pi / 2, math.pi / 2 - 1e-9, 1.2, 0.0):
        matrix = RigidTransform(rx=0.7, ry=ry, rz=-2.1).to_matrix()[:3, :3]
        back = RigidTransform.from_matrix(matrix, np.zeros(3)).to_matrix()[:3, :3]
        assert np.allclose(back, matrix, atol=1e-8), ry
