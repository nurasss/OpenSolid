"""v1.2.0 schema upgrade: snapshot_version, job leases, and safe factory-demo link repair.

Revision ID: 0003_v1_2_schema_upgrade
Revises: 0002_v1_1_contour_data
Create Date: 2026-12-24
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0003_v1_2_schema_upgrade"
down_revision = "0002_v1_1_contour_data"
branch_labels = None
depends_on = None


logger = logging.getLogger("alembic.opensolid_0003")

DEMO_PROJECT = "proj_opensolid_demo"
PLATE = "part_plate_01"
ASM = "asm_plates_01"

# Frozen copy of what the v1.0 seeder (9fb6a2e, 5bde5d3) wrote. Do not import it from the
# application: the seeder changes between releases, the data in old databases does not.
_ARTIFACT_FIELDS: dict[str, Any] = {
    "project_id": DEMO_PROJECT,
    "material_code": "STEEL_S235",
    "current_rev": 1,
    "status": "draft",
    "stale_reason": None,
    "unpublished_reason": None,
    "derived_from": None,
    "owner_app": "OpenSolid",
    "confirmed_contour_hash": None,
    "confirmed_contour_face_ref": None,
    "confirmed_contour_data": None,
}
FACTORY_ARTIFACTS: dict[str, dict[str, Any]] = {
    PLATE: {
        **_ARTIFACT_FIELDS, "kind": "part", "title": "Пластина с двумя вырезами", "article": "PLT-100x50",
    },
    ASM: {
        **_ARTIFACT_FIELDS, "kind": "assembly", "title": "Сборка 4 пластин (SLD-S02)", "article": "ASM-PLT-04",
    },
}


def _feature(fid: str, kind: str, parents: list[str], sketch: str, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "featureId": fid,
        "kind": kind,
        "parentIds": parents,
        "sketchId": sketch,
        "parameters": params,
        "unit": "mm",
        "resultBodyId": f"body_{fid}",
        "state": "VALID",
    }


def _rect(x: int, y: int, width: int, height: int) -> dict[str, Any]:
    return {"kind": "rect", "x": x, "y": y, "width": width, "height": height}


def _constraint(cid: str, kind: str, entities: list[str], value: int | None = None) -> dict[str, Any]:
    return {"id": cid, "kind": kind, "entityIds": entities, "value": value, "unit": "mm"}


def _occurrence(n: int, part_rev: int, tx: int, ty: int, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "occurrenceId": f"occ_{n}",
        "partId": PLATE,
        "partRev": part_rev,
        "article": "PLT-100x50",
        "materialCode": "STEEL_S235",
        "visible": True,
        "grounded": n == 1,
        "transform": {"tx": tx, "ty": ty, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        "name": name,
        **extra,
    }


FACTORY_SNAPSHOTS: dict[str, dict[str, Any]] = {
    PLATE: {
        "features": [
            _feature("f_base", "extrude", [], "sk_base", {"profile": _rect(0, 0, 100, 50), "distance": 10}),
            _feature("f_cut_1", "cut", ["f_base"], "sk_cut_1", {"profile": _rect(20, 20, 10, 10), "throughAll": True}),
            _feature("f_cut_2", "cut", ["f_cut_1"], "sk_cut_2", {"profile": _rect(70, 20, 10, 10), "throughAll": True}),
        ],
        "sketches": {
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
                    _constraint("c_h0", "horizontal", ["l0"]),
                    _constraint("c_p1", "perpendicular", ["l0", "l1"]),
                    _constraint("c_p2", "perpendicular", ["l1", "l2"]),
                    _constraint("c_p3", "perpendicular", ["l2", "l3"]),
                    _constraint("c_w", "length", ["l0"], 100),
                    _constraint("c_h", "length", ["l1"], 50),
                ],
            }
        },
    },
    ASM: {
        "occurrences": [
            _occurrence(1, 1, 0, 0, "Пластина #1 (rev 1)"),
            _occurrence(2, 1, 120, 0, "Пластина #2 (rev 1)"),
            _occurrence(3, 1, 0, 70, "Пластина #3 (rev 1)"),
            _occurrence(
                4, 2, 120, 70, "Пластина #4 (rev 2, pinned)", pinReason="Pilot height 12 mm check (SLD-S02 / S03)"
            ),
        ],
        "mates": [],
    },
}
FACTORY_ASM_METRICS = {"partVolumes": {"part_plate_01@1": 48000, "part_plate_01@2": 57600}}

# Any row here means that somebody already worked with the demo (or that 0003 has already repaired it),
# even when the content looks like the factory one again
ACTIVITY = (
    ("audit_logs", "target_id"),
    ("comments", "artifact_id"),
    ("conflicts", "artifact_id"),
    ("transfers", "source_artifact_id"),
    ("external_id_mappings", "internal_artifact_id"),
)


def _json(value: Any) -> Any:
    """SQLite returns JSON columns as text, PostgreSQL as objects. Unreadable text matches nothing."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _difference(actual: Any, expected: Any, path: str) -> str | None:
    """Path of the first difference, or None. Extra and missing keys count, 10 equals 10.0, 1 is not True."""
    if isinstance(actual, dict) and isinstance(expected, dict):
        for key in sorted(set(actual) | set(expected)):
            if key not in actual or key not in expected:
                return f"{path}.{key}"
            if diff := _difference(actual[key], expected[key], f"{path}.{key}"):
                return diff
        return None
    if isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            return path
        for i, (a, e) in enumerate(zip(actual, expected, strict=True)):
            if diff := _difference(a, e, f"{path}[{i}]"):
                return diff
        return None
    same = actual == expected and isinstance(actual, bool) == isinstance(expected, bool)
    return None if same else path


def _is_unmodified_v10_demo(conn: sa.Connection) -> tuple[bool, dict[str, Any] | None, str]:
    """Return (is_exact_factory_demo, asm_rev1_row_dict, reason).

    The repair replaces a link inside a stored revision, so everything has to match the v1.0 factory
    demo exactly. Any difference or trace of work means "leave the data alone".
    """
    proj = conn.execute(
        sa.text("SELECT project_id FROM projects WHERE project_id = :p"), {"p": DEMO_PROJECT}
    ).first()
    if proj is None:
        return False, None, "no_demo_project"
    if conn.execute(sa.text("SELECT 1 FROM artifacts WHERE artifact_id = 'part_plate_02'")).first() is not None:
        return False, None, "plate2_already_present"

    rows: dict[str, dict[str, Any]] = {}
    for aid, expected in FACTORY_ARTIFACTS.items():
        art = conn.execute(sa.text("SELECT * FROM artifacts WHERE artifact_id = :a"), {"a": aid}).mappings().first()
        if art is None:
            return False, None, f"missing:{aid}"
        # A JSON column may hold the literal null
        actual = {k: _json(art[k]) if k == "confirmed_contour_data" else art[k] for k in expected}
        if diff := _difference(actual, expected, aid):
            return False, None, f"modified:{diff}"
        if art["is_stale"]:
            return False, None, f"modified:{aid}.is_stale"

        revs = conn.execute(
            sa.text("SELECT * FROM revisions WHERE artifact_id = :a ORDER BY rev"), {"a": aid}
        ).mappings().all()
        if len(revs) != 1 or revs[0]["rev"] != 1:
            return False, None, f"has_user_revisions:{aid}"
        rev = revs[0]
        if rev["status"] != "draft" or rev["release_blocked"] or any(
            rev[k] is not None for k in ("reviewer_id", "decision_reason", "decision_signature")
        ):
            return False, None, f"protected_revision:{aid}@1"
        if diff := _difference(_json(rev["snapshot"]), FACTORY_SNAPSHOTS[aid], f"{aid}@1"):
            return False, None, f"modified:{diff}"
        rows[aid] = dict(rev)

    if diff := _difference(_json(rows[ASM]["metrics"]), FACTORY_ASM_METRICS, f"{ASM}@1.metrics"):
        return False, None, f"modified:{diff}"
    # Computed by the CAD kernel, so compared with a tolerance
    metrics = _json(rows[PLATE]["metrics"])
    volume = metrics.get("volumeMm3") if isinstance(metrics, dict) else None
    if not isinstance(volume, (int, float)) or abs(volume - 48000.0) > 1.0:
        return False, None, f"modified:{PLATE}@1.metrics.volumeMm3"

    for table, column in ACTIVITY:
        used = conn.execute(
            sa.text(f"SELECT 1 FROM {table} WHERE {column} IN (:plate, :asm) LIMIT 1"), {"plate": PLATE, "asm": ASM}
        ).first()
        if used is not None:
            return False, None, f"has_activity:{table}"

    asm = rows[ASM]
    return True, {**asm, "snapshot_dict": _json(asm["snapshot"]), "project_id": DEMO_PROJECT}, "exact_v10_draft_demo"


def _repair_factory_demo(conn: sa.Connection) -> None:
    is_demo, info, reason = _is_unmodified_v10_demo(conn)
    if not is_demo or info is None:
        if reason != "no_demo_project":
            logger.warning(
                "Demo assembly %s left unchanged (%s). See docs/OPERATIONS.md, migration 0003.", ASM, reason
            )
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
            "meta": json.dumps({"reason": reason, "repairedOcc": "occ_4", "newRef": "part_plate_02@2", "check": "full_snapshot"}),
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
