"""Unit tests for assembly mates (SLD-F04), clash detection (SLD-F05), BOM (SLD-F06), and section."""

from __future__ import annotations

import math

import numpy as np

from app.cad.assembly_solver import Mate, Occurrence, RigidTransform, solve_assembly
from app.cad.bom_engine import compute_bom
from app.cad.clash_detector import detect_clashes
from app.cad.kernel import make_box_body, tessellate_body
from app.cad.section_engine import compute_assembly_section


def test_sld_f04_coaxial_preserved_after_shaft_length_change() -> None:
    shaft_short = make_box_body("b_shaft", "f0", 50.0, 10.0, 10.0)
    collar = make_box_body("b_collar", "f0", 10.0, 20.0, 20.0)

    occ_shaft = Occurrence("occ_shaft", "part_shaft", 1, "SHF-01", grounded=True)
    occ_collar = Occurrence(
        "occ_collar",
        "part_collar",
        1,
        "CLR-01",
        grounded=False,
        transform=RigidTransform(tx=15.0, ty=5.0, tz=-3.0),
    )
    mate_coax = Mate(
        mate_id="m_coax",
        kind="coaxial",
        occ_a="occ_shaft",
        ref_a={"point": [0.0, 5.0, 5.0], "axis": [1.0, 0.0, 0.0]},
        occ_b="occ_collar",
        ref_b={"point": [0.0, 10.0, 10.0], "axis": [1.0, 0.0, 0.0]},
    )

    def collar_axis_world(tf: RigidTransform) -> tuple[float, float, float]:
        m = tf.to_matrix()
        pt = m[:3, :3] @ np.array([0.0, 10.0, 10.0]) + m[:3, 3]
        return float(pt[0]), float(pt[1]), float(pt[2])

    res1 = solve_assembly([occ_shaft, occ_collar], [mate_coax], {"part_shaft": shaft_short, "part_collar": collar})
    assert res1.status == "SOLVED"
    _, y1, z1 = collar_axis_world(res1.transforms["occ_collar"])
    assert math.isclose(y1, 5.0, abs_tol=1e-3)
    assert math.isclose(z1, 5.0, abs_tol=1e-3)

    # Lengthen shaft from 50 mm to 120 mm -> coaxiality remains intact!
    shaft_long = make_box_body("b_shaft", "f0", 120.0, 10.0, 10.0)
    res2 = solve_assembly([occ_shaft, occ_collar], [mate_coax], {"part_shaft": shaft_long, "part_collar": collar})
    assert res2.status == "SOLVED"
    _, y2, z2 = collar_axis_world(res2.transforms["occ_collar"])
    assert math.isclose(y2, 5.0, abs_tol=1e-3)
    assert math.isclose(z2, 5.0, abs_tol=1e-3)


def test_sld_f04_mutually_exclusive_mates_detected() -> None:
    box = make_box_body("b", "f0", 10.0, 10.0, 10.0)
    occ_a = Occurrence("occ_a", "p", 1, "A", grounded=True)
    occ_b = Occurrence("occ_b", "p", 1, "B", grounded=False, transform=RigidTransform(tx=10.0))
    m1 = Mate(
        mate_id="m_off_10",
        kind="offset_plane",
        occ_a="occ_a",
        ref_a={"point": [10.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0]},
        occ_b="occ_b",
        ref_b={"point": [0.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0]},
        parameters={"offsetMm": 10.0},
    )
    m2 = Mate(
        mate_id="m_off_30",
        kind="offset_plane",
        occ_a="occ_a",
        ref_a={"point": [10.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0]},
        occ_b="occ_b",
        ref_b={"point": [0.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0]},
        parameters={"offsetMm": 30.0},
    )
    res = solve_assembly([occ_a, occ_b], [m1, m2], {"p": box})
    assert res.status == "CONFLICT"
    assert set(res.conflicting_mate_ids) == {"m_off_10", "m_off_30"}


def test_sld_f05_touching_vs_1mm_penetration() -> None:
    box = make_box_body("b", "f0", 10.0, 10.0, 10.0)
    occ_a = Occurrence("occ_a", "p", 1, "A", transform=RigidTransform(tx=0.0))
    # Exactly touching at x = 10.0 -> NO clash!
    occ_touch = Occurrence("occ_b", "p", 1, "B", transform=RigidTransform(tx=10.0))
    r_touch = detect_clashes([occ_a, occ_touch], {"p": box}, tolerance_mm=0.01)
    assert r_touch["hasClash"] is False
    assert len(r_touch["clashes"]) == 0
    assert len(r_touch["touching"]) == 1

    # 1 mm penetration (starts at x = 9.0) -> CLASH flagged with pair IDs!
    occ_clash = Occurrence("occ_b", "p", 1, "B", transform=RigidTransform(tx=9.0))
    r_clash = detect_clashes([occ_a, occ_clash], {"p": box}, tolerance_mm=0.01)
    assert r_clash["hasClash"] is True
    assert len(r_clash["clashes"]) == 1
    assert r_clash["clashes"][0]["occA"] == "occ_a"
    assert r_clash["clashes"][0]["occB"] == "occ_b"
    assert math.isclose(r_clash["clashes"][0]["penetrationDepthMm"], 1.0, abs_tol=1e-2)
    assert math.isclose(r_clash["clashes"][0]["intersectionVolumeMm3"], 100.0, abs_tol=1e-1)


def test_sld_f06_and_s02_bom_grouping_and_visibility_invariance() -> None:
    occs = [
        Occurrence("o1", "plate", 1, "PLT-100", "STEEL_S235", visible=True),
        Occurrence("o2", "plate", 1, "PLT-100", "STEEL_S235", visible=True),
        Occurrence("o3", "plate", 1, "PLT-100", "STEEL_S235", visible=False),  # Hidden!
        Occurrence("o4", "plate", 2, "PLT-100", "STEEL_S235", visible=True),   # New rev!
    ]
    bom = compute_bom(occs, {"plate@1": 48000.0, "plate@2": 57600.0})
    assert len(bom) == 2
    assert bom[0].part_rev == 1 and bom[0].quantity == 3 and bom[0].hidden_count == 1
    assert bom[1].part_rev == 2 and bom[1].quantity == 1 and bom[1].hidden_count == 0


def test_section_engine_100_occurrences_fast() -> None:
    box = make_box_body("b", "f0", 100.0, 50.0, 10.0)
    mesh = tessellate_body(box)
    verts = np.array(mesh["vertices"], dtype=float).reshape(-1, 3)
    idxs = np.array(mesh["indices"], dtype=np.int32)
    occs = []
    for i in range(100):
        tf = np.eye(4, dtype=float)
        tf[0, 3] = i * 110.0
        occs.append({"occurrenceId": f"occ_{i}", "partId": "b", "vertices": verts, "indices": idxs, "transform": tf})
    sec = compute_assembly_section(occs, [0.0, 0.0, 5.0], [0.0, 0.0, 1.0])
    assert sec["cutOccurrenceCount"] == 100
    assert sec["elapsedMs"] < 2000.0
