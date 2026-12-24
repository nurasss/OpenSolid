"""Main FastAPI application exposing all OpenSolid REST APIs (API-02, API-03, Wave 5)."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import Depends, FastAPI, File, Header, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cad.assembly_solver import Mate, Occurrence, RigidTransform, solve_assembly
from app.cad.bom_engine import compute_bom
from app.cad.clash_detector import detect_clashes
from app.cad.exchange_io import (
    NonPlanarFaceError,
    export_face_dxf_bytes,
    export_step_bytes,
    export_stl_bytes,
    extract_face_loops,
    import_step_and_validate,
)
from app.cad.kernel import KernelError, make_box_body, tessellate_body
from app.cad.rebuild_engine import (
    Feature,
    PartRebuildCache,
    rebind_feature_reference,
    rebuild_part,
)
from app.cad.section_engine import compute_assembly_section
from app.cad.sketch_solver import (
    Circle2D,
    Line2D,
    Point2D,
    SketchConstraint,
    SketchDocument,
    extract_closed_profiles,
    solve_sketch,
)
from app.cad.topo_naming import TopoRef
from app.core.audit import list_audit_logs, log_audit
from app.core.errors import ProblemError, register_exception_handlers
from app.core.idempotency import (
    check_idempotency,
    compute_semantic_fingerprint,
    parse_if_match_rev,
    store_idempotency,
)
from app.core.ratelimit import rate_limiter
from app.core.security import Principal, ensure_org_and_user, get_principal, require_permission
from app.db.models import (
    Artifact,
    Comment,
    ConflictRecord,
    DiagnosticQuarantine,
    ExternalIdMapping,
    Membership,
    Operation,
    OutboxEvent,
    Project,
    Revision,
    Transfer,
)
from app.db.session import Base, SessionLocal, engine, get_db
from app.services.revision_service import (
    apply_impact_decision,
    build_impact_preview,
    compute_geometry_hash,
    create_conflict,
    resolve_conflict,
    transition_revision_status,
    unpublish_artifact,
)
from app.services.seed_service import seed_demo_project
from app.services.storage_service import (
    export_project_package,
    store_blob,
    validate_project_package,
)
from app.services.transfer_service import (
    accept_transfer,
    propose_transfer,
    reject_transfer,
    serialize_transfer,
)
from app.worker import enqueue_job

# In-memory rebuild cache per artifact (disposable; canonical state persists in DB)
_PART_CACHES: dict[str, PartRebuildCache] = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    if os.environ.get("OPENSOLID_AUTO_SEED", "true").lower() in ("1", "true", "yes"):
        with SessionLocal() as db:
            seed_demo_project(db)
    yield


app = FastAPI(
    title="OpenSolid API",
    version="1.0.0",
    description="NURAS LABS Wave 5 Parametric 3D CAD & Assembly Engine API",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Trace-Id", "ETag"],
)

register_exception_handlers(app)


@app.middleware("http")
async def trace_and_ratelimit_middleware(request: Request, call_next):
    trace_id = request.headers.get("X-Trace-Id") or f"tr-{uuid.uuid4().hex[:12]}"
    request.state.trace_id = trace_id
    if request.url.path.startswith("/v1/") and os.environ.get("OPENSOLID_RATE_LIMIT_ENABLED", "true").lower() == "true":
        org_key = request.headers.get("X-Org-Id", "org_local")
        actor_key = request.headers.get("X-User-Id", "anon")
        try:
            rate_limiter.check(f"{org_key}:{actor_key}", trace_id)
        except ProblemError as exc:
            return JSONResponse(
                status_code=exc.status,
                media_type="application/problem+json",
                headers={**exc.headers, "X-Trace-Id": trace_id},
                content={
                    "type": f"https://opensolid.nuraslabs.local/problems/{exc.code.lower()}",
                    "title": exc.title,
                    "status": exc.status,
                    "detail": exc.detail,
                    "code": exc.code,
                    "traceId": trace_id,
                    "allowedAction": exc.allowed_action,
                },
            )
    resp = await call_next(request)
    resp.headers["X-Trace-Id"] = trace_id
    return resp


def _get_artifact_or_404(db: Session, principal: Principal, artifact_id: str) -> Artifact:
    art = db.execute(
        select(Artifact).where(
            Artifact.org_id == principal.org_id,
            Artifact.artifact_id == artifact_id,
        )
    ).scalar_one_or_none()
    if art is None:
        raise ProblemError(
            404,
            "ARTIFACT_NOT_FOUND",
            "Artifact not found",
            f"Artifact '{artifact_id}' not found in organization '{principal.org_id}'.",
            "Verify the artifact ID and active organization.",
            trace_id=principal.trace_id,
        )
    return art


def _get_latest_revision(db: Session, art: Artifact, rev: int | None = None) -> Revision:
    target_rev = rev if rev is not None else art.current_rev
    row = db.execute(
        select(Revision).where(
            Revision.artifact_id == art.artifact_id,
            Revision.rev == target_rev,
        )
    ).scalar_one_or_none()
    if row is None:
        raise ProblemError(
            404,
            "REVISION_NOT_FOUND",
            "Revision not found",
            f"Revision {target_rev} missing for '{art.artifact_id}'.",
            "Check revision number.",
        )
    return row


def _rebuild_from_snapshot(artifact_id: str, snapshot: dict[str, Any], use_cache: bool = True):
    feats = [Feature.from_dict(f) for f in snapshot.get("features", [])]
    cache = _PART_CACHES.setdefault(artifact_id, PartRebuildCache()) if use_cache else PartRebuildCache()
    return rebuild_part(feats, cache=cache)


def _serialize_artifact(art: Artifact, rev_row: Revision | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "artifactId": art.artifact_id,
        "orgId": art.org_id,
        "projectId": art.project_id,
        "kind": art.kind,
        "title": art.title,
        "article": art.article,
        "materialCode": art.material_code,
        "currentRev": art.current_rev,
        "status": art.status,
        "isStale": art.is_stale,
        "staleReason": art.stale_reason,
        "unpublishedReason": art.unpublished_reason,
        "derivedFrom": art.derived_from,
        "ownerApp": art.owner_app,
        "confirmedContourHash": art.confirmed_contour_hash,
        "confirmedContourFaceRef": art.confirmed_contour_face_ref,
        "updatedAt": (
            art.updated_at.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
            if art.updated_at and art.updated_at.tzinfo is None
            else (art.updated_at.isoformat().replace("+00:00", "Z") if art.updated_at else "")
        ),
    }
    if rev_row is not None:
        out["snapshot"] = rev_row.snapshot
        out["metrics"] = rev_row.metrics
        out["geometryHash"] = rev_row.geometry_hash
        out["releaseBlocked"] = rev_row.release_blocked
        out["decisionSignature"] = rev_row.decision_signature
        out["decisionReason"] = rev_row.decision_reason
    return out


# ---------------- Health ----------------
@app.get("/healthz")
@app.get("/v1/health")
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "opensolid-api",
        "version": "1.0.0",
        "timeUtc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


# ---------------- Projects & CORE-01/PKG-01 ----------------
@app.get("/v1/projects")
def list_projects(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.execute(select(Project).where(Project.org_id == principal.org_id)).scalars().all()
    return [
        {
            "projectId": p.project_id,
            "orgId": p.org_id,
            "name": p.name,
            "defaultUnit": p.default_unit,
            "schemaVersion": p.schema_version,
            "ownerId": p.owner_id,
            "description": p.description,
        }
        for p in rows
    ]


@app.post("/v1/projects/seed-demo", status_code=201)
def api_seed_demo(
    payload: dict[str, Any] | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    p = payload or {}
    empty = bool(p.get("empty", False))
    pid = str(p.get("projectId") or (f"proj_empty_{uuid.uuid4().hex[:6]}" if empty else "proj_opensolid_demo"))
    return seed_demo_project(db, org_id=principal.org_id, user_id=principal.user_id, project_id=pid, empty=empty)


@app.get("/v1/projects/{project_id}/artifacts")
def list_project_artifacts(
    project_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Artifact).where(
            Artifact.org_id == principal.org_id,
            Artifact.project_id == project_id,
        )
    ).scalars().all()
    out: list[dict[str, Any]] = []
    for a in rows:
        if not principal.has_perm("read_draft") and a.status != "published":
            continue
        rev = db.execute(
            select(Revision).where(Revision.artifact_id == a.artifact_id, Revision.rev == a.current_rev)
        ).scalar_one_or_none()
        out.append(_serialize_artifact(a, rev))
    return out


@app.post("/v1/projects/{project_id}/export-package")
def api_export_package(
    project_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> Response:
    require_permission(principal, "export")
    with tempfile.TemporaryDirectory() as tmp:
        out_zip = Path(tmp) / f"{project_id}.opensolid.zip"
        export_project_package(db, principal.org_id, project_id, out_zip)
        data = out_zip.read_bytes()
    log_audit(
        db, principal, "project.export_package", "project", project_id, meta={"byteLength": len(data)}
    )
    db.commit()
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{project_id}.opensolid.zip"'},
    )


@app.post("/v1/projects/import-package/validate")
async def api_validate_package(
    file: UploadFile = File(...),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    raw = await file.read()
    with tempfile.TemporaryDirectory() as tmp:
        zp = Path(tmp) / "upload.zip"
        zp.write_bytes(raw)
        res = validate_project_package(zp)
    if not res.get("ok"):
        raise ProblemError(
            422,
            str(res.get("code", "CORRUPT_PACKAGE")),
            "Package validation failed",
            str(res.get("detail", "Package failed integrity checks.")),
            "Working project remains untouched. Re-export a clean package and retry.",
            trace_id=principal.trace_id,
        )
    return res


# ---------------- API-02 Revisions Command ----------------
@app.get("/v1/artifacts/{artifact_id}")
def get_artifact(
    artifact_id: str,
    rev: int | None = Query(default=None),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    if art.status != "published":
        require_permission(principal, "read_draft")
    else:
        require_permission(principal, "read_published")
    rev_row = _get_latest_revision(db, art, rev=rev)
    data = _serialize_artifact(art, rev_row)
    if art.kind == "part" and rev_row.snapshot.get("features"):
        rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot)
        data["rebuild"] = rep.to_dict()
        if rep.body is not None:
            data["mesh"] = tessellate_body(rep.body)
            data["metrics"] = rep.body.to_metrics_dict()
    return data


@app.get("/v1/artifacts/{artifact_id}/revisions")
def list_revisions(
    artifact_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    rows = db.execute(
        select(Revision).where(Revision.artifact_id == art.artifact_id).order_by(Revision.rev.desc())
    ).scalars().all()
    return [
        {
            "artifactId": r.artifact_id,
            "rev": r.rev,
            "status": r.status,
            "metrics": r.metrics,
            "geometryHash": r.geometry_hash,
            "authorId": r.author_id,
            "reviewerId": r.reviewer_id,
            "decisionReason": r.decision_reason,
            "decisionSignature": r.decision_signature,
            "releaseBlocked": r.release_blocked,
        }
        for r in rows
    ]


@app.post("/v1/artifacts/{artifact_id}/revisions")
def create_revision(
    artifact_id: str,
    payload: dict[str, Any],
    if_match: str | None = Header(default=None, alias="If-Match"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    prefer: str | None = Header(default=None, alias="Prefer"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """API-02 + SYNC-11 + SYNC-12 command creating a new revision.

    Mandatory check order (SYNC-12):
      1. Permissions & org scope (403) FIRST
      2. Idempotency-Key lookup vs semantic fingerprint (replay / OP_MISMATCH / OP_UNVERIFIED)
      3. If-Match base revision check (412) ONLY for new operations
    """
    # 1. Auth & scope check FIRST
    require_permission(principal, "edit")
    art = _get_artifact_or_404(db, principal, artifact_id)

    # 2. Idempotency check BEFORE If-Match
    scope = f"POST:/v1/artifacts/{artifact_id}/revisions"
    fingerprint = compute_semantic_fingerprint(payload)
    replayed = check_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, principal.trace_id)
    if replayed is not None:
        code, body = replayed
        return JSONResponse(status_code=code, content={**body, "replayed": True})

    # 3. If-Match base revision check ONLY for new operations
    if if_match is not None:
        try:
            expected_rev = parse_if_match_rev(if_match)
        except ValueError as exc:
            raise ProblemError(
                422,
                "INVALID_IF_MATCH",
                "Invalid If-Match header",
                str(exc),
                "Provide a valid integer revision tag (e.g. \"1\").",
                trace_id=principal.trace_id,
            ) from exc
        if expected_rev is not None and expected_rev != art.current_rev:
            # Record 3-way conflict (SYNC-13) if snapshot supplied
            curr_rev = _get_latest_revision(db, art)
            base_rev_row = db.execute(
                select(Revision).where(Revision.artifact_id == art.artifact_id, Revision.rev == expected_rev)
            ).scalar_one_or_none()
            cfl = create_conflict(
                db,
                principal.org_id,
                art.artifact_id,
                base_rev=expected_rev,
                server_rev=art.current_rev,
                base_snapshot=base_rev_row.snapshot if base_rev_row else {},
                local_snapshot=payload.get("snapshot", {}),
                server_snapshot=curr_rev.snapshot,
            )
            db.commit()
            raise ProblemError(
                412,
                "PRECONDITION_FAILED",
                "Base revision has changed",
                f"Expected rev {expected_rev}, but current rev is {art.current_rev}. Conflict '{cfl.conflict_id}' recorded.",
                "Open Conflict Review to compare, save a new copy, or manually merge.",
                trace_id=principal.trace_id,
                diagnostics={"conflictId": cfl.conflict_id, "serverRev": art.current_rev},
            )

    # Async queue mode (202 Accepted)
    if prefer and "respond-async" in prefer.lower():
        op, _job = enqueue_job(
            db,
            principal.org_id,
            kind="create_revision",
            payload={"artifactId": art.artifact_id, "rev": art.current_rev + 1},
        )
        body = {"operationId": op.operation_id, "status": "accepted", "artifactId": art.artifact_id}
        store_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, 202, body)
        db.commit()
        return JSONResponse(status_code=202, content=body)

    snapshot = payload.get("snapshot", {})
    metrics: dict[str, Any] = payload.get("metrics", {})
    release_blocked = False
    ghash: str | None = None
    if art.kind == "part" and snapshot.get("features"):
        rep = _rebuild_from_snapshot(art.artifact_id, snapshot)
        release_blocked = rep.release_blocked
        if rep.body is not None:
            metrics = rep.body.to_metrics_dict()
            ghash = compute_geometry_hash(metrics)

    prev_rev = art.current_rev
    new_rev = prev_rev + 1
    art.current_rev = new_rev
    art.status = "draft"
    # Geometry changed -> invalidate previously confirmed contour hash (SLD-S03!)
    if art.confirmed_contour_hash and ghash != art.confirmed_contour_hash:
        art.is_stale = True
        art.stale_reason = "Geometry changed; planar contour must be re-confirmed before OpenLaser release."

    rev_obj = Revision(
        org_id=principal.org_id,
        artifact_id=art.artifact_id,
        rev=new_rev,
        status="draft",
        snapshot=snapshot,
        metrics=metrics,
        geometry_hash=ghash,
        author_id=principal.user_id,
        release_blocked=release_blocked,
    )
    db.add(rev_obj)
    # Atomic outbox event (SYNC-11)
    db.add(
        OutboxEvent(
            event_id=f"obx-{uuid.uuid4().hex[:10]}",
            org_id=principal.org_id,
            topic="artifact.revision.created",
            operation_key=idempotency_key or f"auto-{uuid.uuid4().hex[:8]}",
            payload={"artifactId": art.artifact_id, "rev": new_rev, "geometryHash": ghash},
            status="pending",
        )
    )
    resp_body: dict[str, Any] = {
        "artifactId": art.artifact_id,
        "rev": new_rev,
        "previousRev": prev_rev,
        "status": "draft",
        "metrics": metrics,
        "geometryHash": ghash,
        "releaseBlocked": release_blocked,
    }
    store_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, 201, resp_body)
    log_audit(
        db,
        principal,
        action="artifact.revision.create",
        target_type="artifact",
        target_id=art.artifact_id,
        prev_rev=prev_rev,
        new_rev=new_rev,
        meta={"releaseBlocked": release_blocked},
    )
    db.commit()
    return JSONResponse(status_code=201, content=resp_body, headers={"ETag": f'"{new_rev}"'})


# ---------------- Sketch Solve ----------------
@app.post("/v1/sketches/solve")
def api_solve_sketch(
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    require_permission(principal, "read_draft")
    pts = {k: Point2D(**v) for k, v in payload.get("points", {}).items()}
    lns = {k: Line2D(**v) for k, v in payload.get("lines", {}).items()}
    circs = {k: Circle2D(**v) for k, v in payload.get("circles", {}).items()}
    cons = [
        SketchConstraint(
            id=c["id"],
            kind=c["kind"],
            entity_ids=c["entityIds"],
            value=c.get("value"),
            unit=c.get("unit", "mm"),
        )
        for c in payload.get("constraints", [])
    ]
    doc = SketchDocument(
        id=str(payload.get("id", "sk_live")),
        points=pts,
        lines=lns,
        circles=circs,
        constraints=cons,
        last_valid_snapshot=payload.get("lastValidSnapshot"),
    )
    res = solve_sketch(doc)
    out = res.to_dict()
    out["profiles"] = extract_closed_profiles(doc) if res.status != "CONFLICT" else []
    return out


# ---------------- Part Rebuild / Rebind / Contour / Export ----------------
@app.post("/v1/parts/{artifact_id}/rebuild")
def api_rebuild_part(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    raw_features = payload.get("features", rev_row.snapshot.get("features", []))
    preview_only = bool(payload.get("preview", False))

    feats = [Feature.from_dict(f) for f in raw_features]
    cache = PartRebuildCache() if preview_only else _PART_CACHES.setdefault(art.artifact_id, PartRebuildCache())
    rep = rebuild_part(feats, cache=cache)

    resp: dict[str, Any] = {"rebuild": rep.to_dict(), "preview": preview_only}
    if rep.body is not None:
        metrics = rep.body.to_metrics_dict()
        resp["metrics"] = metrics
        resp["mesh"] = tessellate_body(rep.body)
        resp["geometryHash"] = compute_geometry_hash(metrics)

    if not preview_only:
        snap = dict(rev_row.snapshot)
        snap["features"] = [f.to_dict() for f in feats]
        rev_row.snapshot = snap
        rev_row.release_blocked = rep.release_blocked
        if rep.body is not None:
            new_hash = resp["geometryHash"]
            if art.confirmed_contour_hash and new_hash != art.confirmed_contour_hash:
                art.is_stale = True
                art.stale_reason = "Geometry changed; contour re-confirmation required."
            rev_row.metrics = resp["metrics"]
            rev_row.geometry_hash = new_hash
        log_audit(
            db,
            principal,
            action="part.rebuild",
            target_type="artifact",
            target_id=art.artifact_id,
            prev_rev=art.current_rev,
            new_rev=art.current_rev,
            meta={"ok": rep.ok, "releaseBlocked": rep.release_blocked},
        )
        db.commit()
    return resp


@app.post("/v1/parts/{artifact_id}/rebind")
def api_rebind_part(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    feature_id = str(payload["featureId"])
    new_face_ref = payload["newFaceRef"]
    feats = [Feature.from_dict(f) for f in rev_row.snapshot.get("features", [])]
    cache = _PART_CACHES.setdefault(art.artifact_id, PartRebuildCache())
    rep = rebind_feature_reference(feats, feature_id, new_face_ref, cache=cache)

    snap = dict(rev_row.snapshot)
    snap["features"] = [f.to_dict() for f in feats]
    rev_row.snapshot = snap
    rev_row.release_blocked = rep.release_blocked
    out: dict[str, Any] = {"rebuild": rep.to_dict()}
    if rep.body is not None:
        metrics = rep.body.to_metrics_dict()
        ghash = compute_geometry_hash(metrics)
        rev_row.metrics = metrics
        rev_row.geometry_hash = ghash
        out["metrics"] = metrics
        out["mesh"] = tessellate_body(rep.body)
        out["geometryHash"] = ghash
    log_audit(
        db,
        principal,
        action="part.rebind",
        target_type="artifact",
        target_id=art.artifact_id,
        new_rev=art.current_rev,
        meta={"featureId": feature_id, "newFaceRef": new_face_ref.get("canonical", "")},
    )
    db.commit()
    return out


@app.post("/v1/parts/{artifact_id}/confirm-contour")
def api_confirm_contour(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "review")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    if rev_row.release_blocked:
        raise ProblemError(
            409,
            "RELEASE_BLOCKED",
            "Cannot confirm contour while references are broken",
            "Resolve split or deleted face references before confirming flat contour.",
            "Rebind broken features and rebuild cleanly.",
            trace_id=principal.trace_id,
        )
    rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot)
    if rep.body is None:
        raise ProblemError(422, "NO_BODY", "No valid solid body", "Build part first.", "Rebuild.", trace_id=principal.trace_id)

    face_ref_dict = payload.get("faceRef")
    if face_ref_dict:
        tref = TopoRef.from_dict(face_ref_dict)
    else:
        top = next((f for f in rep.body.face_summaries if f.is_planar and f.normal[2] > 0.99), None)
        if top is None:
            raise ProblemError(422, "NO_PLANAR_FACE", "No planar top face found", "Select a planar face explicitly.", "Specify faceRef.", trace_id=principal.trace_id)
        tref = top.topo_ref

    try:
        loops = extract_face_loops(rep.body, tref)
    except NonPlanarFaceError as exc:
        raise ProblemError(422, "NON_PLANAR_FACE", "Non-planar face rejected", str(exc), "Select a planar face.", trace_id=principal.trace_id) from exc

    ghash = rev_row.geometry_hash or compute_geometry_hash(rep.body.to_metrics_dict())
    art.confirmed_contour_hash = ghash
    art.confirmed_contour_face_ref = tref.canonical
    art.is_stale = False
    art.stale_reason = None
    log_audit(
        db,
        principal,
        action="part.confirm_contour",
        target_type="artifact",
        target_id=art.artifact_id,
        new_rev=art.current_rev,
        meta={"faceRef": tref.canonical, "loopCount": loops["loopCount"]},
    )
    db.commit()
    return {
        "artifactId": art.artifact_id,
        "rev": art.current_rev,
        "geometryHash": ghash,
        "confirmedFaceRef": tref.canonical,
        "loops": loops,
    }


@app.post("/v1/parts/{artifact_id}/export/{fmt}")
def api_export_part(
    artifact_id: str,
    fmt: str,
    face_ref: str | None = Query(default=None),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> Response:
    require_permission(principal, "export")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot)
    if rep.body is None:
        raise ProblemError(422, "NO_BODY", "No body to export", "Rebuild part first.", "Fix geometry.", trace_id=principal.trace_id)

    fmt_low = fmt.lower()
    if fmt_low == "step":
        data = export_step_bytes(rep.body.shape)
        media = "application/step"
        ext = "step"
    elif fmt_low == "stl":
        data = export_stl_bytes(rep.body.shape)
        media = "model/stl"
        ext = "stl"
    elif fmt_low == "dxf":
        if face_ref:
            parts = face_ref.split(":", 2)
            tref = TopoRef(feature_id=parts[0], entity_type=parts[1], local_key=parts[2])  # type: ignore[arg-type]
        else:
            top = next((f for f in rep.body.face_summaries if f.is_planar and f.normal[2] > 0.99), None)
            if top is None:
                raise ProblemError(422, "NO_PLANAR_FACE", "No planar face found", "Select a planar face.", "Specify face_ref.", trace_id=principal.trace_id)
            tref = top.topo_ref
        try:
            data, meta = export_face_dxf_bytes(rep.body, tref)
        except (NonPlanarFaceError, KernelError) as exc:
            raise ProblemError(422, "NON_PLANAR_FACE", "DXF export failed", str(exc), "Select a planar face.", trace_id=principal.trace_id) from exc
        _ = meta
        media = "application/dxf"
        ext = "dxf"
    else:
        raise ProblemError(422, "UNSUPPORTED_FORMAT", "Unsupported export format", f"Format '{fmt}' not supported.", "Use step, stl, or dxf.", trace_id=principal.trace_id)

    blob_info = store_blob(principal.org_id, data)
    log_audit(
        db,
        principal,
        action=f"part.export.{fmt_low}",
        target_type="artifact",
        target_id=art.artifact_id,
        new_rev=art.current_rev,
        meta={"format": fmt_low, "sha256": blob_info["sha256"], "byteLength": blob_info["byteLength"]},
    )
    db.commit()
    return Response(
        content=data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{art.artifact_id}_r{art.current_rev}.{ext}"',
            "X-Content-SHA256": blob_info["sha256"],
        },
    )


@app.post("/v1/exchange/step/validate")
async def api_validate_step_upload(
    file: UploadFile = File(...),
    expected_volume_mm3: float | None = Query(default=None),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    raw = await file.read()
    with tempfile.TemporaryDirectory() as tmp:
        sp = Path(tmp) / "upload.step"
        sp.write_bytes(raw)
        return import_step_and_validate(sp, expected_volume_mm3=expected_volume_mm3, use_sandbox=True)


# ---------------- Assemblies (SLD-F04, F05, F06, Section) ----------------
@app.get("/v1/assemblies/{artifact_id}/bom")
def api_get_bom(
    artifact_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    occs = [
        Occurrence(
            occurrence_id=o["occurrenceId"],
            part_id=o["partId"],
            part_rev=int(o["partRev"]),
            article=o["article"],
            material_code=o.get("materialCode", "STEEL_S235"),
            visible=bool(o.get("visible", True)),
            grounded=bool(o.get("grounded", False)),
            transform=RigidTransform.from_dict(o.get("transform")),
            name=o.get("name", ""),
            pin_reason=o.get("pinReason"),
        )
        for o in rev_row.snapshot.get("occurrences", [])
    ]
    part_vols = rev_row.metrics.get("partVolumes", {})
    lines = compute_bom(occs, part_vols)
    return {
        "artifactId": art.artifact_id,
        "rev": art.current_rev,
        "lines": [ln.to_dict() for ln in lines],
        "totalInstances": len(occs),
        "visibilityAffectsBom": False,
    }


@app.post("/v1/assemblies/{artifact_id}/solve")
def api_solve_assembly(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    occs = [
        Occurrence(
            occurrence_id=o["occurrenceId"],
            part_id=o["partId"],
            part_rev=int(o["partRev"]),
            article=o["article"],
            material_code=o.get("materialCode", "STEEL_S235"),
            visible=bool(o.get("visible", True)),
            grounded=bool(o.get("grounded", False)),
            transform=RigidTransform.from_dict(o.get("transform")),
        )
        for o in payload.get("occurrences", [])
    ]
    mates = [
        Mate(
            mate_id=m["mateId"],
            kind=m["kind"],
            occ_a=m["occA"],
            ref_a=m["refA"],
            occ_b=m["occB"],
            ref_b=m["refB"],
            parameters=m.get("parameters", {}),
        )
        for m in payload.get("mates", [])
    ]
    bodies: dict[str, Any] = {}
    for o in occs:
        if o.part_id not in bodies:
            part_art = db.execute(
                select(Artifact).where(Artifact.org_id == principal.org_id, Artifact.artifact_id == o.part_id)
            ).scalar_one_or_none()
            if part_art is not None:
                prev = _get_latest_revision(db, part_art)
                rep = _rebuild_from_snapshot(part_art.artifact_id, prev.snapshot)
                if rep.body is not None:
                    bodies[o.part_id] = rep.body
            else:
                bodies[o.part_id] = make_box_body(o.part_id, "f0", 10.0, 10.0, 10.0)

    solve_res = solve_assembly(occs, mates, bodies)
    for o in occs:
        o.transform = solve_res.transforms[o.occurrence_id]
    clash_res = detect_clashes(occs, bodies, tolerance_mm=float(payload.get("toleranceMm", 0.01)))
    _ = art
    return {"solve": solve_res.to_dict(), "clashes": clash_res}


@app.post("/v1/assemblies/{artifact_id}/section")
def api_section_assembly(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    occs_raw = payload.get("occurrences", rev_row.snapshot.get("occurrences", []))
    plane_origin = payload.get("planeOrigin", [0.0, 0.0, 5.0])
    plane_normal = payload.get("planeNormal", [0.0, 0.0, 1.0])

    # Build cached tessellation per part
    meshes: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for o in occs_raw:
        pid = o["partId"]
        if pid not in meshes:
            part_art = db.execute(
                select(Artifact).where(Artifact.org_id == principal.org_id, Artifact.artifact_id == pid)
            ).scalar_one_or_none()
            if part_art is not None:
                prev = _get_latest_revision(db, part_art)
                rep = _rebuild_from_snapshot(part_art.artifact_id, prev.snapshot)
                body = rep.body or make_box_body(pid, "f0", 100.0, 50.0, 10.0)
            else:
                body = make_box_body(pid, "f0", 100.0, 50.0, 10.0)
            m = tessellate_body(body)
            meshes[pid] = (
                np.array(m["vertices"], dtype=float).reshape(-1, 3),
                np.array(m["indices"], dtype=np.int32),
            )

    prepared = []
    for o in occs_raw:
        v, ix = meshes[o["partId"]]
        tf = RigidTransform.from_dict(o.get("transform")).to_matrix()
        prepared.append({
            "occurrenceId": o["occurrenceId"],
            "partId": o["partId"],
            "vertices": v,
            "indices": ix,
            "transform": tf,
        })
    return compute_assembly_section(prepared, plane_origin, plane_normal)


# ---------------- Transfers (PKG-02, X26-X34, E05) ----------------
@app.get("/v1/transfers")
def api_list_transfers(
    project_id: str | None = Query(default=None),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(Transfer).where(Transfer.org_id == principal.org_id)
    if project_id:
        stmt = stmt.where(Transfer.project_id == project_id)
    stmt = stmt.order_by(Transfer.created_at.desc())
    return [serialize_transfer(t) for t in db.execute(stmt).scalars().all()]


@app.post("/v1/transfers")
def api_propose_transfer(
    envelope: dict[str, Any],
    if_match: str | None = Header(default=None, alias="If-Match"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> JSONResponse:
    base_rev = parse_if_match_rev(if_match) if if_match else None
    code, body = propose_transfer(db, principal, envelope, base_rev_expected=base_rev)
    return JSONResponse(status_code=code, content=body)


@app.post("/v1/transfers/{transfer_id}/accept")
def api_accept_transfer(
    transfer_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return accept_transfer(db, principal, transfer_id)


@app.post("/v1/transfers/{transfer_id}/reject")
def api_reject_transfer(
    transfer_id: str,
    payload: dict[str, Any] | None = None,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    reason = str((payload or {}).get("reason", ""))
    return reject_transfer(db, principal, transfer_id, reason=reason)


# ---------------- Operations & Jobs ----------------
@app.get("/v1/operations/{operation_id}")
def api_get_operation(
    operation_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    op = db.execute(
        select(Operation).where(
            Operation.org_id == principal.org_id,
            Operation.operation_id == operation_id,
        )
    ).scalar_one_or_none()
    if op is None:
        raise ProblemError(404, "OPERATION_NOT_FOUND", "Operation not found", f"'{operation_id}' not found.", "Check ID.", trace_id=principal.trace_id)
    return {
        "operationId": op.operation_id,
        "kind": op.kind,
        "status": op.status,
        "progressPct": op.progress_pct,
        "result": op.result,
        "error": op.error,
        "cancelRequested": op.cancel_requested,
    }


@app.post("/v1/operations/{operation_id}/cancel")
def api_cancel_operation(
    operation_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    op = db.execute(
        select(Operation).where(
            Operation.org_id == principal.org_id,
            Operation.operation_id == operation_id,
        )
    ).scalar_one_or_none()
    if op is None:
        raise ProblemError(404, "OPERATION_NOT_FOUND", "Operation not found", f"'{operation_id}' not found.", "Check ID.", trace_id=principal.trace_id)
    op.cancel_requested = True
    if op.status in ("pending", "running"):
        op.status = "canceled"
    db.commit()
    return {"operationId": op.operation_id, "status": op.status, "cancelRequested": True}


# ---------------- Lifecycle (REV-01), Impact (REV-03), Conflicts (SYNC-13) ----------------
@app.post("/v1/artifacts/{artifact_id}/status")
def api_transition_status(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    res = transition_revision_status(db, principal, art, str(payload["targetStatus"]), payload.get("reason"))
    db.commit()
    return res


@app.post("/v1/artifacts/{artifact_id}/unpublish")
def api_unpublish(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    res = unpublish_artifact(db, principal, art, str(payload.get("reason", "")))
    db.commit()
    return res


@app.get("/v1/artifacts/{artifact_id}/impact")
def api_impact_preview(
    artifact_id: str,
    base_rev: int = Query(...),
    new_rev: int = Query(...),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _get_artifact_or_404(db, principal, artifact_id)
    return build_impact_preview(db, principal.org_id, artifact_id, base_rev, new_rev)


@app.post("/v1/artifacts/{artifact_id}/impact/decide")
def api_impact_decide(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    res = apply_impact_decision(db, principal, art, str(payload["decision"]), payload.get("reason"))
    db.commit()
    return res


@app.get("/v1/conflicts")
def api_list_conflicts(
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.execute(select(ConflictRecord).where(ConflictRecord.org_id == principal.org_id)).scalars().all()
    return [
        {
            "conflictId": c.conflict_id,
            "artifactId": c.artifact_id,
            "baseRev": c.base_rev,
            "serverRev": c.server_rev,
            "baseSnapshot": c.base_snapshot,
            "localSnapshot": c.local_snapshot,
            "serverSnapshot": c.server_snapshot,
            "status": c.status,
            "resolutionArtifactId": c.resolution_artifact_id,
            "resolutionNote": c.resolution_note,
        }
        for c in rows
    ]


@app.post("/v1/conflicts/{conflict_id}/resolve")
def api_resolve_conflict(
    conflict_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfl = db.execute(
        select(ConflictRecord).where(
            ConflictRecord.org_id == principal.org_id,
            ConflictRecord.conflict_id == conflict_id,
        )
    ).scalar_one_or_none()
    if cfl is None:
        raise ProblemError(404, "CONFLICT_NOT_FOUND", "Conflict not found", f"'{conflict_id}' not found.", "Check ID.", trace_id=principal.trace_id)
    res = resolve_conflict(db, principal, cfl, str(payload["action"]), payload.get("mergedSnapshot"), str(payload.get("note", "")))
    db.commit()
    return res


# ---------------- Comments, Audit (SEC-04), Diagnostics, Memberships ----------------
@app.post("/v1/artifacts/{artifact_id}/comments", status_code=201)
def api_add_comment(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "comment")
    art = _get_artifact_or_404(db, principal, artifact_id)
    c = Comment(
        comment_id=f"cmt-{uuid.uuid4().hex[:10]}",
        org_id=principal.org_id,
        artifact_id=art.artifact_id,
        rev=art.current_rev,
        author_id=principal.user_id,
        body=str(payload["body"]),
    )
    db.add(c)
    log_audit(db, principal, "comment.add", "artifact", art.artifact_id, new_rev=art.current_rev)
    db.commit()
    return {"commentId": c.comment_id, "artifactId": c.artifact_id, "rev": c.rev, "body": c.body}


@app.post("/v1/memberships", status_code=201)
def api_set_membership(
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "admin_members")
    uid = str(payload["userId"])
    ensure_org_and_user(db, principal.org_id, uid)
    mem = db.execute(
        select(Membership).where(Membership.org_id == principal.org_id, Membership.user_id == uid)
    ).scalar_one_or_none()
    if mem is None:
        mem = Membership(
            org_id=principal.org_id,
            user_id=uid,
            role=str(payload["role"]),
            can_export=bool(payload.get("canExport", False)),
            can_remote_assist=bool(payload.get("canRemoteAssist", False)),
        )
        db.add(mem)
    else:
        mem.role = str(payload["role"])
        mem.can_export = bool(payload.get("canExport", mem.can_export))
        mem.can_remote_assist = bool(payload.get("canRemoteAssist", mem.can_remote_assist))
    log_audit(db, principal, "membership.update", "user", uid, meta={"role": mem.role})
    db.commit()
    return {"orgId": principal.org_id, "userId": uid, "role": mem.role, "canExport": mem.can_export, "canRemoteAssist": mem.can_remote_assist}


@app.get("/v1/audit")
def api_list_audit(
    action: str | None = Query(default=None),
    limit: int = Query(default=200),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    require_permission(principal, "audit_read")
    return list_audit_logs(db, principal.org_id, action=action, limit=limit)


@app.get("/v1/audit/export")
def api_export_audit(
    fmt: str = Query(default="json"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> Response:
    """SEC-04: Exporting the audit log requires audit_read + export AND writes an audit.export entry."""
    require_permission(principal, "audit_read")
    require_permission(principal, "export")
    log_audit(db, principal, "audit.export", "audit_log", principal.org_id, meta={"format": fmt})
    db.commit()
    rows = list_audit_logs(db, principal.org_id, limit=1000)
    if fmt.lower() == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=["id", "occurredAt", "actorId", "actorRole", "action", "targetType", "targetId", "prevRev", "newRev", "traceId", "outcome"],
        )
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k) for k in writer.fieldnames})
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="opensolid-audit.csv"'},
        )
    return Response(
        content=json.dumps(rows, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="opensolid-audit.json"'},
    )


@app.get("/v1/diagnostics/quarantine")
def api_list_quarantine(
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    require_permission(principal, "audit_read")
    rows = db.execute(
        select(DiagnosticQuarantine).where(DiagnosticQuarantine.org_id == principal.org_id)
    ).scalars().all()
    return [
        {"id": r.id, "traceId": r.trace_id, "reason": r.reason, "rawEnvelope": r.raw_envelope}
        for r in rows
    ]


@app.get("/v1/external-ids")
def api_list_external_ids(
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.execute(
        select(ExternalIdMapping).where(ExternalIdMapping.org_id == principal.org_id)
    ).scalars().all()
    return [
        {
            "externalApp": r.external_app,
            "externalId": r.external_id,
            "internalArtifactId": r.internal_artifact_id,
        }
        for r in rows
    ]


@app.post("/v1/remote-assist/session")
def api_remote_assist(principal: Principal = Depends(get_principal)) -> dict[str, Any]:
    require_permission(principal, "remote_assist")
    return {"sessionId": f"ra-{uuid.uuid4().hex[:8]}", "status": "granted"}


# Optional static frontend hosting for single-container local production preview
_FRONTEND_DIST = Path("/home/antigravity/OpenSolid/frontend/dist")
if _FRONTEND_DIST.exists():
    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        target = _FRONTEND_DIST / full_path
        if full_path and target.exists() and target.is_file():
            return FileResponse(target)
        return FileResponse(_FRONTEND_DIST / "index.html")
