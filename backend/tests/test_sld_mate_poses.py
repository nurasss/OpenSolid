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


def test_a_chain_with_mated_points_kilometres_apart_is_not_a_conflict() -> None:
    # Found by the random sets of session B: a small turn of B moves C by metres
    poses = {
        "A": RigidTransform(*[2133.344975, -3076.847012, -4079.05873, -2.814653, -0.326333, -0.919473]),
        "B": RigidTransform(*[1908.834721, 2245.366646, -2050.817746, -0.81866, 0.698979, 0.485572]),
        "C": RigidTransform(*[-2509.991619, -2994.144867, 2670.040928, 3.020304, -0.340734, -0.043358]),
    }
    occurrences = [Occurrence(k, "p", 1, "a", grounded=k == "A", transform=v) for k, v in poses.items()]
    mates = [
        Mate("AB0", "distance", "A",
             {"point": [-8733.621589, 1071.526959, -2990.409173], "normal": [0.188095, -0.963795, 0.188996]},
             "B",
             {"point": [-18.38112, 64.512812, -11.695784], "normal": [0.950328, -0.188189, 0.247914]}, {"distanceMm": 91.556992}),
        Mate("AB1", "coaxial", "A",
             {"point": [-8575.666462, 1181.987095, -3126.699868], "normal": [-0.704191, 0.682162, 0.196903]},
             "B",
             {"point": [127.319724, 73.48201, -36.147112], "normal": [-0.18457, 0.705971, 0.683768]}, {}),
        Mate("BC0", "distance", "B",
             {"point": [7767.530192, -1780.077491, -6940.352541], "normal": [0.85128, -0.377169, -0.364783]},
             "C",
             {"point": [-30.122215, -49.167938, -85.431196], "normal": [-0.676612, -0.427206, 0.599742]}, {"distanceMm": 0.0}),
        Mate("BC1", "parallel_plane", "B",
             {"point": [7797.333116, -1760.86664, -6908.816216], "normal": [-0.386498, 0.446738, 0.806874]},
             "C",
             {"point": [-74.100445, -23.669861, -28.847728], "normal": [-0.039234, -0.966397, 0.254041]}, {}),
    ]
    result = solve_assembly(occurrences, mates, {})
    assert result.status == "SOLVED", result.max_residual
    assert result.max_residual <= MATE_TOL


def test_a_search_is_not_repeated_from_the_same_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parts that are not turned gave three identical starts, and finding the conflicting mates took three times longer."""
    from app.cad import assembly_solver as solver

    seen: dict[int, list[bytes]] = {}
    run = solver._Search.run

    def recorded(search: solver._Search, start: np.ndarray) -> tuple[np.ndarray, float]:
        seen.setdefault(id(search), []).append(start.tobytes())
        keep.append(search)  # so that ids are not reused
        return run(search, start)

    keep: list[object] = []
    monkeypatch.setattr(solver._Search, "run", recorded)
    f = faces(100, 50, 10)
    occurrences = [Occurrence("A", "p", 1, "a", grounded=True),
                   Occurrence("B", "p", 1, "a", transform=RigidTransform(130, 0, 30))]
    result = solve_assembly(occurrences, [
        Mate("m0", "coincident_plane", "A", f["top"], "B", f["bottom"], {}),
        Mate("m1", "offset_plane", "A", f["top"], "B", f["bottom"], {"offsetMm": 5}),
    ], {})
    assert result.status == "CONFLICT" and result.conflicting_mate_ids == ["m0", "m1"]
    assert seen and all(len(starts) == len(set(starts)) for starts in seen.values())


@pytest.mark.parametrize("length", [10, 100, 2000, 10000])
def test_degrees_of_freedom_do_not_depend_on_the_size_of_the_part(length: int) -> None:
    top = {"point": [length / 2, length / 4, length / 10], "normal": [0, 0, 1]}
    bottom = {"point": [length / 2, length / 4, 0], "normal": [0, 0, -1]}
    for kind, free in (("coincident_plane", 3), ("offset_plane", 3), ("coaxial", 2), ("parallel_plane", 4)):
        result = solve_assembly(
            [Occurrence("A", "p", 1, "a", grounded=True), Occurrence("B", "p", 1, "a")],
            [Mate("m", kind, "A", top, "B", bottom, {"offsetMm": 10} if kind == "offset_plane" else {})], {},
        )
        assert result.dof_per_occurrence["B"] == free, (kind, result.dof_per_occurrence)
