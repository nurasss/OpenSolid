"""Demo workspace seeder creating canonical SLD-S01, SLD-S02, SLD-N01, and E05 records.

All referenced assembly revisions resolve to REAL persisted revisions built via OCCT:
- `part_plate_01` rev 1 (draft, 10 mm height, 48 000 mm^3, 3 loops on top face)
- `part_plate_02` rev 1 (10 mm) & rev 2 (12 mm, 57 600 mm^3, derived_from part_plate_01@1, same article PLT-100x50)
- `asm_plates_01` has 4 occurrences: occ_1..3 -> part_plate_01@1, occ_4 -> part_plate_02@2 (BOM groups 3 + 1 with NO hardcoded volumes!)
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cad.rebuild_engine import Feature, rebuild_part
from app.core.security import ensure_org_and_user
from app.db.models import Artifact, Membership, Project, Revision
from app.services.revision_service import compute_geometry_hash


def make_s01_feature_dicts(height: float = 10.0) -> list[dict[str, Any]]:
    return [
        {
            "featureId": "f_base",
            "kind": "extrude",
            "parentIds": [],
            "sketchId": "sk_base",
            "parameters": {
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 100.0, "height": 50.0},
                "distance": height,
            },
            "unit": "mm",
            "resultBodyId": None,
            "state": "VALID",
        },
        {
            "featureId": "f_cut_1",
            "kind": "cut",
            "parentIds": ["f_base"],
            "sketchId": "sk_cut_1",
            "parameters": {
                "profile": {"kind": "rect", "x": 20.0, "y": 20.0, "width": 10.0, "height": 10.0},
                "throughAll": True,
            },
            "unit": "mm",
            "resultBodyId": None,
            "state": "VALID",
        },
        {
            "featureId": "f_cut_2",
            "kind": "cut",
            "parentIds": ["f_cut_1"],
            "sketchId": "sk_cut_2",
            "parameters": {
                "profile": {"kind": "rect", "x": 70.0, "y": 20.0, "width": 10.0, "height": 10.0},
                "throughAll": True,
            },
            "unit": "mm",
            "resultBodyId": None,
            "state": "VALID",
        },
    ]


def _default_base_sketch() -> dict[str, Any]:
    return {
        "sk_base": {
            "id": "sk_base",
            "points": {
                "p0": {"id": "p0", "x": 0, "y": 0, "fixed": True},
                "p1": {"id": "p1", "x": 100, "y": 0, "fixed": False},
                "p2": {"id": "p2", "x": 100, "y": 50, "fixed": False},
                "p3": {"id": "p3", "x": 0, "y": 50, "fixed": False},
            },
            "lines": {
                "l0": {"id": "l0", "p1": "p0", "p2": "p1"},
                "l1": {"id": "l1", "p1": "p1", "p2": "p2"},
                "l2": {"id": "l2", "p1": "p2", "p2": "p3"},
                "l3": {"id": "l3", "p1": "p3", "p2": "p0"},
            },
            "circles": {},
            "constraints": [
                {"id": "c_h0", "kind": "horizontal", "entityIds": ["l0"], "value": None, "unit": "mm"},
                {"id": "c_p1", "kind": "perpendicular", "entityIds": ["l0", "l1"], "value": None, "unit": "mm"},
                {"id": "c_p2", "kind": "perpendicular", "entityIds": ["l1", "l2"], "value": None, "unit": "mm"},
                {"id": "c_p3", "kind": "perpendicular", "entityIds": ["l2", "l3"], "value": None, "unit": "mm"},
                {"id": "c_w", "kind": "length", "entityIds": ["l0"], "value": 100, "unit": "mm"},
                {"id": "c_h", "kind": "length", "entityIds": ["l1"], "value": 50, "unit": "mm"},
            ],
        }
    }


def _build_revision_record(
    org_id: str,
    artifact_id: str,
    rev: int,
    height_mm: float,
    author_id: str,
    status: str = "draft",
) -> Revision:
    feat_dicts = make_s01_feature_dicts(height=height_mm)
    report = rebuild_part([Feature.from_dict(f) for f in feat_dicts])
    metrics = report.body.to_metrics_dict() if report.body else {}
    snap = {
        "features": [{**f, "resultBodyId": f"body_{f['featureId']}"} for f in feat_dicts],
        "sketches": _default_base_sketch(),
    }
    ghash = compute_geometry_hash(metrics, snapshot=snap)
    return Revision(
        org_id=org_id,
        artifact_id=artifact_id,
        rev=rev,
        status=status,
        snapshot=snap,
        metrics=metrics,
        geometry_hash=ghash,
        author_id=author_id,
        release_blocked=False,
    )


def seed_demo_project(
    db: Session,
    org_id: str = "org_local",
    user_id: str = "usr_local_admin",
    project_id: str = "proj_opensolid_demo",
    empty: bool = False,
) -> dict[str, Any]:
    ensure_org_and_user(db, org_id, user_id)
    mem = db.execute(
        select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    ).scalar_one_or_none()
    if mem is None:
        db.add(
            Membership(
                org_id=org_id,
                user_id=user_id,
                role="admin",
                can_export=True,
                can_remote_assist=False,
            )
        )

    proj = db.get(Project, project_id)
    if proj is None:
        proj = Project(
            project_id=project_id,
            org_id=org_id,
            name="OpenSolid Wave 5 Demo" if not empty else "Empty Project",
            default_unit="mm",
            schema_version="1.1",
            owner_id=user_id,
            description="Parametric plate with two through cutouts (SLD-S01 / S02 / S03 / N01 / E05).",
        )
        db.add(proj)
        db.flush()

    if empty:
        db.commit()
        return {"projectId": project_id, "empty": True, "artifacts": []}

    # 1. Seed SLD-S01 Part (draft rev 1, 10 mm -> 48 000 mm^3, 3 loops on top face)
    plate_id = "part_plate_01"
    plate = db.get(Artifact, plate_id)
    if plate is None:
        plate = Artifact(
            artifact_id=plate_id,
            org_id=org_id,
            project_id=project_id,
            kind="part",
            title="Пластина с двумя вырезами",
            article="PLT-100x50",
            material_code="STEEL_S235",
            current_rev=1,
            status="draft",
            owner_app="OpenSolid",
        )
        db.add(plate)
        db.flush()
        db.add(_build_revision_record(org_id, plate_id, rev=1, height_mm=10.0, author_id=user_id, status="draft"))

    # 2. Seed real rev 2 pilot plate (12 mm -> 57 600 mm^3) so EVERY BOM line in asm_plates_01 resolves to a REAL body
    #    without disturbing part_plate_01 starting at draft rev 1!
    plate2_id = "part_plate_02"
    plate2 = db.get(Artifact, plate2_id)
    if plate2 is None:
        plate2 = Artifact(
            artifact_id=plate2_id,
            org_id=org_id,
            project_id=project_id,
            kind="part",
            title="Пластина с двумя вырезами (пилот 12 мм)",
            article="PLT-100x50",
            material_code="STEEL_S235",
            current_rev=2,
            status="draft",
            derived_from=f"{plate_id}@1",
            owner_app="OpenSolid",
        )
        db.add(plate2)
        db.flush()
        db.add(_build_revision_record(org_id, plate2_id, rev=1, height_mm=10.0, author_id=user_id, status="approved"))
        db.add(_build_revision_record(org_id, plate2_id, rev=2, height_mm=12.0, author_id=user_id, status="draft"))

    # 3. Seed SLD-S02 Assembly (4 occurrences: 3 at rev 1, 1 pinned at real rev 2!)
    asm_id = "asm_plates_01"
    asm = db.get(Artifact, asm_id)
    if asm is None:
        asm = Artifact(
            artifact_id=asm_id,
            org_id=org_id,
            project_id=project_id,
            kind="assembly",
            title="Сборка 4 пластин (SLD-S02)",
            article="ASM-PLT-04",
            material_code="STEEL_S235",
            current_rev=1,
            status="draft",
            owner_app="OpenSolid",
        )
        db.add(asm)
        db.flush()
        db.add(
            Revision(
                org_id=org_id,
                artifact_id=asm_id,
                rev=1,
                status="draft",
                snapshot={
                    "occurrences": [
                        {
                            "occurrenceId": "occ_1",
                            "partId": plate_id,
                            "partRev": 1,
                            "article": "PLT-100x50",
                            "materialCode": "STEEL_S235",
                            "visible": True,
                            "grounded": True,
                            "transform": {"tx": 0, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
                            "name": "Пластина #1 (rev 1, 10 мм)",
                        },
                        {
                            "occurrenceId": "occ_2",
                            "partId": plate_id,
                            "partRev": 1,
                            "article": "PLT-100x50",
                            "materialCode": "STEEL_S235",
                            "visible": True,
                            "grounded": False,
                            "transform": {"tx": 120, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
                            "name": "Пластина #2 (rev 1, 10 мм)",
                        },
                        {
                            "occurrenceId": "occ_3",
                            "partId": plate_id,
                            "partRev": 1,
                            "article": "PLT-100x50",
                            "materialCode": "STEEL_S235",
                            "visible": True,
                            "grounded": False,
                            "transform": {"tx": 0, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
                            "name": "Пластина #3 (rev 1, 10 мм)",
                        },
                        {
                            "occurrenceId": "occ_4",
                            "partId": plate2_id,
                            "partRev": 2,
                            "article": "PLT-100x50",
                            "materialCode": "STEEL_S235",
                            "visible": True,
                            "grounded": False,
                            "transform": {"tx": 120, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
                            "name": "Пластина #4 (rev 2, 12 мм, pinned)",
                            "pinReason": "Pilot height 12 mm check (SLD-S02 / S03)",
                        },
                    ],
                    "mates": [],
                },
                # Volumes are resolved live from real Revision records — never hardcoded!
                metrics={},
                author_id=user_id,
            )
        )

    db.commit()
    return {
        "projectId": project_id,
        "empty": False,
        "artifacts": [plate_id, plate2_id, asm_id],
    }
