"""v1.2.0 schema upgrade: snapshot_version, job leases, and safe factory-demo link repair.

Revision ID: 0003_v1_2_schema_upgrade
Revises: 0002_v1_1_contour_data
Create Date: 2026-12-24
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0003_v1_2_schema_upgrade"
down_revision = "0002_v1_1_contour_data"
branch_labels = None
depends_on = None


def _is_unmodified_v10_demo(conn: sa.Connection) -> tuple[bool, dict[str, Any] | None, str]:
    """Return (is_exact_factory_demo, asm_rev1_row_dict, reason)."""
    proj = conn.execute(
        sa.text("SELECT project_id, owner_id, org_id FROM projects WHERE project_id = 'proj_opensolid_demo'")
    ).mappings().first()
    if proj is None:
        return False, None, "no_demo_project"

    plate1 = conn.execute(
        sa.text(
            "SELECT artifact_id, org_id, project_id, article, material_code, current_rev, status, owner_app "
            "FROM artifacts WHERE artifact_id = 'part_plate_01'"
        )
    ).mappings().first()
    if plate1 is None:
        return False, None, "missing_part_plate_01"

    if (
        plate1["article"] != "PLT-100x50"
        or plate1["material_code"] != "STEEL_S235"
        or plate1["owner_app"] != "OpenSolid"
    ):
        return False, None, "plate1_metadata_modified"

    if plate1["status"] != "draft":
        return False, None, f"plate1_protected_status:{plate1['status']}"

    p1_revs = conn.execute(
        sa.text(
            "SELECT rev, status, decision_signature, metrics, snapshot "
            "FROM revisions WHERE artifact_id = 'part_plate_01' ORDER BY rev"
        )
    ).mappings().all()
    if len(p1_revs) != 1 or p1_revs[0]["rev"] != 1:
        return False, None, "plate1_has_user_revisions"
    if p1_revs[0]["status"] != "draft" or p1_revs[0]["decision_signature"] is not None:
        return False, None, "plate1_rev1_protected"

    p1_metrics = p1_revs[0]["metrics"]
    if isinstance(p1_metrics, str):
        p1_metrics = json.loads(p1_metrics)
    vol = float((p1_metrics or {}).get("volumeMm3", 0.0))
    if abs(vol - 48000.0) > 1.0:
        return False, None, f"plate1_volume_modified:{vol}"

    # Check if part_plate_02 already exists
    plate2 = conn.execute(
        sa.text("SELECT artifact_id FROM artifacts WHERE artifact_id = 'part_plate_02'")
    ).first()
    if plate2 is not None:
        return False, None, "plate2_already_present"

    asm_art = conn.execute(
        sa.text("SELECT artifact_id, status FROM artifacts WHERE artifact_id = 'asm_plates_01'")
    ).mappings().first()
    if asm_art is None:
        return False, None, "missing_asm_artifact"
    if asm_art["status"] != "draft":
        return False, None, f"asm_artifact_protected_status:{asm_art['status']}"

    asm_revs = conn.execute(
        sa.text(
            "SELECT id, org_id, artifact_id, rev, status, decision_signature, snapshot, author_id "
            "FROM revisions WHERE artifact_id = 'asm_plates_01' ORDER BY rev"
        )
    ).mappings().all()
    if len(asm_revs) != 1 or asm_revs[0]["rev"] != 1:
        return False, None, "asm_has_multiple_revisions"
    asm_rev = asm_revs[0]
    if asm_rev["status"] != "draft" or asm_rev["decision_signature"] is not None:
        return False, None, "asm_rev1_protected"

    expected_occs = {
        "occ_1": {
            "occurrenceId": "occ_1",
            "partId": "part_plate_01",
            "partRev": 1,
            "article": "PLT-100x50",
            "materialCode": "STEEL_S235",
            "visible": True,
            "grounded": True,
            "transform": {"tx": 0, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        },
        "occ_2": {
            "occurrenceId": "occ_2",
            "partId": "part_plate_01",
            "partRev": 1,
            "article": "PLT-100x50",
            "materialCode": "STEEL_S235",
            "visible": True,
            "grounded": False,
            "transform": {"tx": 120, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        },
        "occ_3": {
            "occurrenceId": "occ_3",
            "partId": "part_plate_01",
            "partRev": 1,
            "article": "PLT-100x50",
            "materialCode": "STEEL_S235",
            "visible": True,
            "grounded": False,
            "transform": {"tx": 0, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        },
        "occ_4": {
            "occurrenceId": "occ_4",
            "partId": "part_plate_01",
            "partRev": 2,
            "article": "PLT-100x50",
            "materialCode": "STEEL_S235",
            "visible": True,
            "grounded": False,
            "transform": {"tx": 120, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        },
    }

    snap = asm_rev["snapshot"]
    if isinstance(snap, str):
        snap = json.loads(snap)
    if not isinstance(snap, dict):
        return False, None, "asm_snapshot_not_dict"
    if set(snap.keys()) - {"occurrences", "mates"}:
        return False, None, "asm_snapshot_extra_keys"
    if snap.get("mates", []) != []:
        return False, None, "asm_mates_modified"
    occs = snap.get("occurrences", [])
    if len(occs) != 4:
        return False, None, "asm_occurrences_modified"
    occ_map = {o.get("occurrenceId"): o for o in occs if isinstance(o, dict)}
    if set(occ_map.keys()) != set(expected_occs.keys()):
        return False, None, "asm_occurrence_ids_modified"

    for oid, exp in expected_occs.items():
        actual = occ_map[oid]
        for field in ("partId", "partRev", "article", "materialCode", "visible", "grounded"):
            if actual.get(field) != exp[field]:
                return False, None, f"asm_{oid}_{field}_modified"
        t_act = actual.get("transform")
        t_exp = exp["transform"]
        if not isinstance(t_act, dict) or set(t_act.keys()) != set(t_exp.keys()):
            return False, None, f"asm_{oid}_transform_keys_modified"
        for k, v in t_exp.items():
            if abs(float(t_act.get(k, -999999)) - float(v)) > 1e-6:
                return False, None, f"asm_{oid}_transform_{k}_modified"

    # Also verify part_plate_01 snapshot still has the unmodified S01 geometry (10mm height, 2 cuts)
    p1_snap = p1_revs[0]["snapshot"]
    if isinstance(p1_snap, str):
        p1_snap = json.loads(p1_snap)
    p1_feats = (p1_snap or {}).get("features", [])
    if len(p1_feats) != 3 or abs(float(p1_feats[0].get("parameters", {}).get("distance", 0.0)) - 10.0) > 1e-6:
        return False, None, "plate1_features_modified"

    return True, dict(asm_rev, snapshot_dict=snap, org_id=plate1["org_id"], project_id=plate1["project_id"], author_id=asm_rev["author_id"]), "exact_v10_draft_demo"


def _repair_factory_demo(conn: sa.Connection) -> None:
    is_demo, info, reason = _is_unmodified_v10_demo(conn)
    if not is_demo or info is None:
        return

    # Lazy import CAD engine only when an exact legacy v1.0 demo database needs repair
    from app.cad.rebuild_engine import Feature, rebuild_part
    from app.services.revision_service import compute_geometry_hash
    from app.services.seed_service import _default_base_sketch, make_s01_feature_dicts

    now = datetime.now(UTC)
    org_id = info["org_id"]
    project_id = info["project_id"]
    author_id = info["author_id"]

    conn.execute(
        sa.text(
            "INSERT INTO artifacts "
            "(artifact_id, org_id, project_id, kind, title, article, material_code, current_rev, status, "
            "is_stale, derived_from, owner_app, snapshot_version, created_at, updated_at) "
            "VALUES "
            "('part_plate_02', :org_id, :project_id, 'part', :title, 'PLT-100x50', 'STEEL_S235', 2, 'draft', "
            ":is_stale, 'part_plate_01@1', 'OpenSolid', 1, :now, :now)"
        ),
        {
            "org_id": org_id,
            "project_id": project_id,
            "title": "Пластина с двумя вырезами (пилот 12 мм)",
            "is_stale": False,
            "now": now,
        },
    )

    for rev_num, height_mm, status in ((1, 10.0, "approved"), (2, 12.0, "draft")):
        feat_dicts = make_s01_feature_dicts(height=height_mm)
        rep = rebuild_part([Feature.from_dict(f) for f in feat_dicts])
        metrics = rep.body.to_metrics_dict() if rep.body else {}
        snap = {
            "features": [{**f, "resultBodyId": f"body_{f['featureId']}"} for f in feat_dicts],
            "sketches": _default_base_sketch(),
        }
        ghash = compute_geometry_hash(metrics, snapshot=snap)
        conn.execute(
            sa.text(
                "INSERT INTO revisions "
                "(org_id, artifact_id, rev, status, snapshot, metrics, geometry_hash, author_id, release_blocked, created_at) "
                "VALUES "
                "(:org_id, 'part_plate_02', :rev, :status, :snapshot, :metrics, :ghash, :author_id, :blocked, :now)"
            ),
            {
                "org_id": org_id,
                "rev": rev_num,
                "status": status,
                "snapshot": json.dumps(snap),
                "metrics": json.dumps(metrics),
                "ghash": ghash,
                "author_id": author_id,
                "blocked": False,
                "now": now,
            },
        )

    # Update occ_4 link to the newly materialized real 12 mm revision
    new_snap = dict(info["snapshot_dict"])
    new_occs = []
    for o in new_snap.get("occurrences", []):
        if o.get("occurrenceId") == "occ_4":
            o = {**o, "partId": "part_plate_02", "partRev": 2}
        new_occs.append(o)
    new_snap["occurrences"] = new_occs

    conn.execute(
        sa.text("UPDATE revisions SET snapshot = :snap WHERE id = :id"),
        {"snap": json.dumps(new_snap), "id": info["id"]},
    )
    conn.execute(
        sa.text(
            "INSERT INTO audit_logs "
            "(occurred_at, org_id, actor_id, actor_role, action, target_type, target_id, prev_rev, new_rev, trace_id, outcome, meta) "
            "VALUES (:now, :org_id, 'system-migration', 'admin', 'migration.0003.demo_repair', 'artifact', 'asm_plates_01', 1, 1, :trace_id, 'ok', :meta)"
        ),
        {
            "now": now,
            "org_id": org_id,
            "trace_id": f"mig-0003-{uuid.uuid4().hex[:8]}",
            "meta": json.dumps({"reason": reason, "repairedOcc": "occ_4", "newRef": "part_plate_02@2"}),
        },
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    art_cols = {c["name"] for c in inspector.get_columns("artifacts")}
    if "snapshot_version" not in art_cols:
        with op.batch_alter_table("artifacts") as batch_op:
            batch_op.add_column(
                sa.Column("snapshot_version", sa.Integer(), nullable=False, server_default="1")
            )

    job_cols = {c["name"] for c in inspector.get_columns("jobs")}
    with op.batch_alter_table("jobs") as batch_op:
        if "max_attempts" not in job_cols:
            batch_op.add_column(sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"))
        if "worker_id" not in job_cols:
            batch_op.add_column(sa.Column("worker_id", sa.String(length=128), nullable=True))
        if "lease_until" not in job_cols:
            batch_op.add_column(sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))

    _repair_factory_demo(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    job_cols = {c["name"] for c in inspector.get_columns("jobs")}
    with op.batch_alter_table("jobs") as batch_op:
        if "lease_until" in job_cols:
            batch_op.drop_column("lease_until")
        if "worker_id" in job_cols:
            batch_op.drop_column("worker_id")
        if "max_attempts" in job_cols:
            batch_op.drop_column("max_attempts")

    art_cols = {c["name"] for c in inspector.get_columns("artifacts")}
    if "snapshot_version" in art_cols:
        with op.batch_alter_table("artifacts") as batch_op:
            batch_op.drop_column("snapshot_version")
