"""Main FastAPI application exposing all OpenSolid REST APIs (API-02, API-03, Wave 5)."""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import quote

import numpy as np
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.cad.assembly_solver import Occurrence, RigidTransform, solve_assembly
from app.cad.bom_engine import compute_bom
from app.cad.clash_detector import detect_clashes
from app.cad.confirmed_face import (
    RECONFIRM,
    ContourNotCurrentError,
    InvalidFaceRefError,
    face_ref_from_json,
    find_confirmed_face,
    parse_face_ref,
)
from app.cad.exchange_io import (
    NonPlanarFaceError,
    export_face_dxf_bytes,
    export_step_bytes,
    export_stl_bytes,
    extract_face_loops,
    import_step_and_validate,
)
from app.cad.kernel import BodyResult, KernelError, tessellate_body
from app.cad.mate_refs import MateRefError, PartFaces, with_evidence
from app.cad.rebuild_engine import (
    Feature,
    PartRebuildCache,
    RebuildReport,
    rebind_feature_reference,
    rebuild_part,
)
from app.cad.sandbox_parser import MAX_FILE_BYTES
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
from app.core import request_json as rj
from app.core.audit import list_audit_logs, log_audit
from app.core.errors import ProblemError, get_trace_id, problem_response, register_exception_handlers
from app.core.idempotency import (
    check_idempotency,
    compute_semantic_fingerprint,
    parse_if_match_rev,
    store_idempotency,
)
from app.core.ratelimit import rate_limiter
from app.core.security import (
    ROLES,
    Principal,
    ensure_org_and_user,
    get_principal,
    is_local_mode,
    make_signed_session_token,
    rate_limit_key,
    require_permission,
    revoke_session_token,
    validate_server_config,
)
from app.core.upload_limit import UploadLimitMiddleware
from app.db import session as db_sess
from app.db.models import (
    Artifact,
    Comment,
    DiagnosticQuarantine,
    ExternalIdMapping,
    Membership,
    Operation,
    Project,
    Revision,
    Transfer,
)
from app.db.session import Base, get_db
from app.services.mate_service import MateResolver, has_face_mates, invalid_mate
from app.services.package_format import PackageError
from app.services.package_import import FOREIGN, import_project_package
from app.services.revision_service import (
    IMMUTABLE_STATUSES,
    ConcurrentWriteError,
    apply_impact_decision,
    build_impact_preview,
    claim_contour_confirmation,
    claim_snapshot_write,
    commit_revision_transaction,
    compute_geometry_hash,
    concurrent_write_problem,
    create_conflict,
    list_visible_conflicts,
    load_conflict_for_edit,
    refresh_conflict,
    resolve_conflict,
    serialize_conflict,
    snapshot_version_of,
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
    source_moved_on,
)
from app.worker import enqueue_job

_REPO_ROOT = Path(__file__).resolve().parents[2]

# In-memory rebuild cache strictly keyed by (artifact_id, rev) so revisions NEVER leak across each other!
# Each entry holds the snapshot version it shows. A published cache is never modified, only replaced.
_PART_CACHES: dict[tuple[str, int], tuple[int, PartRebuildCache]] = {}
_PART_CACHES_LOCK = Lock()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_server_config()
    Base.metadata.create_all(bind=db_sess.engine)
    if is_local_mode() and os.environ.get("OPENSOLID_AUTO_SEED", "true").lower() in ("1", "true", "yes"):
        with db_sess.SessionLocal() as db:
            seed_demo_project(db)
    yield


app = FastAPI(
    title="OpenSolid API",
    version="1.2.0-rc6",
    description="NURAS LABS Wave 5 Parametric 3D CAD & Assembly Engine API",
    lifespan=lifespan,
)

app.router.route_class = rj.StrictRoute

# Largest file the parsers accept; checked again while the request body is received.
MAX_UPLOAD_BYTES = MAX_FILE_BYTES
_UPLOAD_PATHS = frozenset(
    {"/v1/exchange/step/validate", "/v1/projects/import-package/validate", "/v1/projects/import-package"}
)


def _save_upload(upload: UploadFile, target: Path) -> None:
    """Copy an upload to disk in blocks, refusing it as soon as it passes the limit."""
    size = 0
    with target.open("wb") as out:
        while block := upload.file.read(1024 * 1024):
            size += len(block)
            if size > MAX_UPLOAD_BYTES:
                raise HTTPException(413, f"Uploaded file exceeds {MAX_UPLOAD_BYTES} bytes.")
            out.write(block)


# Added first so that CORS and trace headers also cover its refusals.
app.add_middleware(UploadLimitMiddleware, paths=_UPLOAD_PATHS, max_file_bytes=lambda: MAX_UPLOAD_BYTES)
app.add_middleware(
    CORSMiddleware,
    # The desktop application names its own window; a server deployment keeps the open default
    allow_origins=[o for o in os.environ.get("OPENSOLID_CORS_ORIGINS", "*").split(",") if o],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    # The desktop window is another origin than its server: a header not listed here is invisible to the interface
    expose_headers=["X-Trace-Id", "ETag", "X-Face-Ref", "X-Face-Selection", "Content-Disposition", "Retry-After", "Date"],
)

register_exception_handlers(app)


def _record_refusal(request: Request, code: str) -> None:
    """Who was refused what, on which object (D5). Nothing of the request's content is kept."""
    principal: Principal | None = getattr(request.state, "principal", None)
    if principal is None:  # not a known member of an organization: there is no log to write to
        return
    db: Session = request.state.db
    route = request.scope.get("route")
    path = getattr(route, "path", request.url.path)
    try:
        db.rollback()  # what the refused request had begun is not kept, the record of the refusal is
        log_audit(
            db,
            principal,
            action=f"{request.method} {path}"[:64],
            target_type=(path.split("/") + ["", ""])[2][:64],
            target_id=str(next(iter(request.path_params.values()), "-"))[:128],
            outcome="denied",
            meta={"code": code},
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logging.getLogger("opensolid").exception("A refusal could not be written to the audit log")


@app.exception_handler(ProblemError)
async def _handle_refusal(request: Request, exc: ProblemError) -> Response:
    if exc.status == 403:
        await run_in_threadpool(_record_refusal, request, exc.code)
    return problem_response(
        status=exc.status,
        code=exc.code,
        title=exc.title,
        detail=exc.detail,
        allowed_action=exc.allowed_action,
        trace_id=exc.trace_id or get_trace_id(request),
        diagnostics=exc.diagnostics,
        headers=exc.headers,
    )


@app.middleware("http")
async def trace_and_ratelimit_middleware(request: Request, call_next):
    trace_id = request.headers.get("X-Trace-Id") or f"tr-{uuid.uuid4().hex[:12]}"
    request.state.trace_id = trace_id
    if request.url.path.startswith("/v1/") and os.environ.get("OPENSOLID_RATE_LIMIT_ENABLED", "true").lower() == "true":
        try:
            rate_limiter.check(rate_limit_key(request), trace_id)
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


def _readable_revision(db: Session, principal: Principal, art: Artifact, rev: int | None = None) -> Revision:
    """The asked revision, or the latest one this role may see: without `read_draft` only what was published (AUTH-02).

    Every answer that shows geometry, history or structure of an object has to take its revision from here.
    """
    if principal.has_perm("read_draft"):
        return _get_latest_revision(db, art, rev=rev)
    require_permission(principal, "read_published")
    if rev is None:
        rev = db.execute(
            select(func.max(Revision.rev)).where(Revision.artifact_id == art.artifact_id, Revision.status == "published")
        ).scalar_one()
    row = _get_latest_revision(db, art, rev=rev) if rev is not None else None
    if row is None or row.status != "published":
        require_permission(principal, "read_draft")  # refuses and says which permission is missing
    assert row is not None
    return row


def _refuse_blocked_export(principal: Principal, rev_row: Revision, rep: RebuildReport) -> None:
    """The last valid body lacks the broken operation: a file of it would pass for the part (D12)."""
    if rev_row.release_blocked or rep.release_blocked or not rep.ok:
        raise ProblemError(
            409,
            "RELEASE_BLOCKED",
            "The part cannot be exported while it is broken",
            "An operation of the part is not built. The file would hold the previous body without it.",
            "Rebind or correct the operation, rebuild the part and export it again.",
            trace_id=principal.trace_id,
        )


def _rebuild_from_snapshot(
    artifact_id: str,
    snapshot: dict[str, Any],
    rev: int = 1,
    version: int | None = None,
):
    """Rebuild a stored snapshot; without the snapshot version it was read at, the shared cache is not used."""
    feats = [Feature.from_dict(f) for f in snapshot.get("features", [])]
    if version is None:
        return rebuild_part(feats, cache=PartRebuildCache())
    key = (artifact_id, rev)
    cache = _private_cache(key)
    rep = rebuild_part(feats, cache=cache)
    with _PART_CACHES_LOCK:
        # A slow reader must not replace what a later write has published
        if key not in _PART_CACHES or _PART_CACHES[key][0] < version:
            _PART_CACHES[key] = (version, cache)
    return rep


def _private_cache(key: tuple[str, int]) -> PartRebuildCache:
    """Copy of the shared cache to compute on: a result may still be refused."""
    cache = PartRebuildCache()
    with _PART_CACHES_LOCK:
        if (shared := _PART_CACHES.get(key)) is not None:
            cache.entries, cache.last_valid_body = dict(shared[1].entries), shared[1].last_valid_body
    return cache


def _commit_and_publish_cache(db: Session, key: tuple[str, int], version: int, cache: PartRebuildCache) -> None:
    """Commit a geometry write and show its cache as one step, so a later write cannot get in between."""
    db.flush()  # may wait for the database, so not under the lock
    with _PART_CACHES_LOCK:
        db.commit()
        _PART_CACHES[key] = (version, cache)


def _ensure_rev_immutable_guard(art: Artifact, rev_row: Revision, trace_id: str, action: str) -> None:
    if rev_row.status in IMMUTABLE_STATUSES:
        raise ProblemError(
            409,
            "REVISION_IMMUTABLE",
            "Revision is immutable",
            f"Revision {rev_row.rev} of '{art.artifact_id}' has status '{rev_row.status}' and cannot be mutated by '{action}'.",
            "Create a new draft revision via POST /v1/artifacts/{id}/revisions or pass preview=true.",
            trace_id=trace_id,
        )


def _parse_preconditions(
    principal: Principal,
    if_match: str | None,
    x_snapshot_version: str | None,
    payload: dict[str, Any],
    *,
    reject_empty_rev: bool = False,
) -> tuple[int | None, int | None]:
    """Return (expected_rev, expected_snapshot_version); headers win over body fields.

    An empty revision tag counts as no condition unless `reject_empty_rev` is set.
    """
    raw_rev = if_match if if_match is not None else payload.get("expectedRev")
    try:
        if reject_empty_rev and raw_rev == "":
            raise ValueError("The revision tag is empty.")
        expected_rev = parse_if_match_rev(str(raw_rev)) if raw_rev is not None else None
        if expected_rev is not None and abs(expected_rev) > rj.MAX_REV:
            raise ValueError("The revision number is too large.")
    except ValueError as exc:
        raise ProblemError(
            422,
            "INVALID_IF_MATCH",
            "Invalid If-Match header",
            str(exc),
            'Provide a valid integer revision tag (e.g. "1").',
            trace_id=principal.trace_id,
        ) from exc
    raw_ver = x_snapshot_version if x_snapshot_version is not None else payload.get("expectedSnapshotVersion")
    try:
        expected_ver = int(str(raw_ver).strip('"')) if raw_ver is not None else None
        if expected_ver is not None and abs(expected_ver) > rj.MAX_REV:
            raise ValueError("The snapshot version is too large.")
    except ValueError as exc:
        raise ProblemError(
            422,
            "INVALID_SNAPSHOT_VERSION",
            "Invalid X-Snapshot-Version header",
            str(exc),
            "Provide an integer snapshot version.",
            trace_id=principal.trace_id,
        ) from exc
    return expected_rev, expected_ver


def _record_edit_conflict(
    db: Session,
    principal: Principal,
    artifact_id: str,
    base_rev: int | None,
    base_snapshot_version: int | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Keep a rejected edit next to the current server state and commit it (SYNC-13)."""
    art = _get_artifact_or_404(db, principal, artifact_id)
    db.refresh(art)
    server_row = _get_latest_revision(db, art)
    db.refresh(server_row)
    base_rev = art.current_rev if base_rev is None else base_rev
    base_row = db.execute(
        select(Revision).where(Revision.artifact_id == art.artifact_id, Revision.rev == base_rev)
    ).scalar_one_or_none()
    # A rebuild edits the revision in place, so the older state of the SAME revision no longer exists.
    # Report an unknown base instead of passing the server state off as the common ancestor.
    base_overwritten = (
        base_rev == art.current_rev
        and base_snapshot_version is not None
        and base_snapshot_version != snapshot_version_of(art)
    )
    base_snapshot = base_row.snapshot if base_row is not None and not base_overwritten else {}
    if isinstance(payload.get("snapshot"), dict):
        local_snapshot = payload["snapshot"]
    else:
        local_snapshot = dict(base_snapshot or server_row.snapshot)
        for key in ("features", "sketches"):
            if payload.get(key) is not None:
                local_snapshot[key] = payload[key]
    cfl = create_conflict(
        db,
        principal.org_id,
        art,
        author_id=principal.user_id,
        base_rev=base_rev,
        base_snapshot_version=base_snapshot_version,
        base_snapshot=base_snapshot,
        local_snapshot=local_snapshot,
        server_snapshot=server_row.snapshot,
    )
    db.commit()
    _cfl, ctx, art = load_conflict_for_edit(db, principal, cfl.conflict_id)
    return serialize_conflict(cfl, ctx, art)


def _edit_conflict_problem(
    db: Session,
    principal: Principal,
    artifact_id: str,
    base_rev: int | None,
    base_snapshot_version: int | None,
    payload: dict[str, Any],
) -> ProblemError:
    cfl = _record_edit_conflict(db, principal, artifact_id, base_rev, base_snapshot_version, payload)
    return ProblemError(
        412,
        "PRECONDITION_FAILED",
        "Base revision or snapshot version has changed",
        (
            f"Expected rev={base_rev}/snap={base_snapshot_version}, "
            f"but server is rev={cfl['serverRev']}/snap={cfl['serverSnapshotVersion']}. "
            f"Conflict '{cfl['conflictId']}' recorded."
        ),
        "Open Conflict Review to compare, save a copy, or manually merge.",
        trace_id=principal.trace_id,
        diagnostics={
            "conflictId": cfl["conflictId"],
            "serverRev": cfl["serverRev"],
            "serverSnapshotVersion": cfl["serverSnapshotVersion"],
        },
    )


def _claim_or_409(db: Session, principal: Principal, art: Artifact) -> int:
    """Bump snapshot_version for in-place edits so that open comparisons become stale."""
    try:
        return claim_snapshot_write(db, art)[1]
    except ConcurrentWriteError as exc:
        db.rollback()
        raise concurrent_write_problem(principal, art.artifact_id) from exc


def _recheck_immutable_after_claim(db: Session, principal: Principal, art: Artifact, rev_row: Revision, action: str) -> None:
    """A status change does not move the snapshot version, so it may have been committed since the first
    check. The claim now holds the artifact row that every status change has to update.
    """
    db.refresh(rev_row, ["status"])
    try:
        _ensure_rev_immutable_guard(art, rev_row, principal.trace_id, action)
    except ProblemError:
        db.rollback()
        raise


def _shown_metrics(art: Artifact, rev: int, features: list[dict[str, Any]], body: BodyResult) -> dict[str, Any]:
    """Metrics for an answer: each face reference carries the evidence that a mate needs. It is never stored here."""
    return with_evidence(body.to_metrics_dict(), PartFaces(art.artifact_id, rev, [Feature.from_dict(f) for f in features], body))


def _mate_resolver(db: Session, principal: Principal, assembly: Artifact) -> MateResolver:
    loaded: dict[tuple[str, int], tuple[Artifact, Revision, RebuildReport]] = {}

    def load(part_id: str, rev: int) -> tuple[Artifact, Revision, RebuildReport]:
        if (part_id, rev) not in loaded:
            art, row = _load_part_revision_or_404(db, principal, part_id, rev)
            loaded[part_id, rev] = art, row, _rebuild_from_snapshot(part_id, row.snapshot, rev=rev, version=snapshot_version_of(art))
        return loaded[part_id, rev]

    return MateResolver(db, principal, assembly, load)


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
        "status": rev_row.status if rev_row is not None else art.status,
        "isStale": art.is_stale,
        "staleReason": art.stale_reason,
        "unpublishedReason": art.unpublished_reason,
        "derivedFrom": art.derived_from,
        "ownerApp": art.owner_app,
        "confirmedContourHash": art.confirmed_contour_hash,
        "confirmedContourFaceRef": art.confirmed_contour_face_ref,
        "confirmedContourData": art.confirmed_contour_data,
        "snapshotVersion": int(getattr(art, "snapshot_version", 1) or 1),
        "updatedAt": (
            art.updated_at.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
            if art.updated_at and art.updated_at.tzinfo is None
            else (art.updated_at.isoformat().replace("+00:00", "Z") if art.updated_at else "")
        ),
    }
    if rev_row is not None:
        out["rev"] = rev_row.rev
        out["snapshot"] = rev_row.snapshot
        out["metrics"] = rev_row.metrics
        out["geometryHash"] = rev_row.geometry_hash
        out["releaseBlocked"] = rev_row.release_blocked
        out["decisionSignature"] = rev_row.decision_signature
        out["decisionReason"] = rev_row.decision_reason
    return out


def _as_published(data: dict[str, Any], rev_row: Revision) -> dict[str, Any]:
    """For a role without drafts the published revision is the current one; a newer draft is not mentioned."""
    if data["currentRev"] != rev_row.rev:
        for key in ("confirmedContourHash", "confirmedContourFaceRef", "confirmedContourData", "staleReason"):
            data[key] = None
        data["currentRev"], data["isStale"] = rev_row.rev, False
    return data


# ---------------- Health & Auth Session ----------------
@app.get("/healthz")
@app.get("/v1/health")
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "opensolid-api",
        "version": "1.2.0-rc6",
        "localMode": is_local_mode(),
        "instance": os.environ.get("OPENSOLID_INSTANCE"),  # lets the desktop shell know its own server
        "timeUtc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness probe verifying live DB connectivity (OPS-01)."""
    from sqlalchemy import text

    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable", "db": "down"})
    return JSONResponse(
        status_code=200,
        content={"status": "ready", "db": "ok", "version": "1.2.0-rc6", "localMode": is_local_mode()},
    )


@app.post("/v1/auth/session")
def api_issue_session(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Issue a signed session token for an active DB member (LOCAL/TEST MODE ONLY).

    In server mode (OPENSOLID_LOCAL_MODE=false), ID-only session minting is forbidden —
    callers must authenticate via trusted OpenID Connect (Authorization Code + PKCE).
    """
    if not is_local_mode() and os.environ.get("OPENSOLID_ALLOW_TEST_SESSION_MINT", "").lower() not in ("1", "true"):
        raise ProblemError(
            403,
            "OIDC_REQUIRED",
            "Trusted identity proof required",
            "Server mode forbids issuing sessions from bare orgId/userId. Complete OIDC Authorization Code + PKCE sign-in.",
            "Sign in via the configured OpenID Connect provider.",
        )
    org_id = str(payload.get("orgId", "")).strip()
    user_id = str(payload.get("userId", "")).strip()
    if not org_id or not user_id:
        raise ProblemError(422, "INVALID_CREDENTIALS", "orgId and userId required", "Provide orgId and userId.", "Retry with valid credentials.")
    mem = db.execute(
        select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    ).scalar_one_or_none()
    if mem is None:
        raise ProblemError(
            403,
            "NO_MEMBERSHIP",
            "Access denied",
            f"User '{user_id}' has no active membership in '{org_id}'.",
            "Request membership from organization administrator.",
        )
    tok = make_signed_session_token(org_id, user_id, mem.role)
    return {
        "sessionToken": tok,
        "orgId": org_id,
        "userId": user_id,
        "role": mem.role,
        "canExport": mem.can_export,
        "canRemoteAssist": mem.can_remote_assist,
    }


@app.post("/v1/auth/logout")
def api_logout(x_session_token: str | None = Header(default=None, alias="X-Session-Token")) -> dict[str, Any]:
    if x_session_token:
        revoke_session_token(x_session_token)
    return {"status": "logged_out"}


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


@app.post("/v1/projects", status_code=201)
def api_create_project(
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    ensure_org_and_user(db, principal.org_id, principal.user_id)
    name = str(payload.get("name", "")).strip() or "New Project"
    pid = str(payload.get("projectId") or f"proj_{uuid.uuid4().hex[:8]}").strip()
    unit = str(payload.get("defaultUnit", "mm")).strip().lower()
    if unit not in ("mm", "cm", "m", "in"):
        raise ProblemError(422, "INVALID_UNIT", "Unsupported unit", f"Unit '{unit}' not supported.", "Use mm, cm, m, or in.", trace_id=principal.trace_id)
    rj.text(name, "name", 255)
    rj.text(pid, "projectId", 64)
    if db.get(Project, pid) is not None:
        raise ProblemError(409, "PROJECT_EXISTS", "Project ID already exists", f"Project '{pid}' already exists.", "Choose a unique projectId.", trace_id=principal.trace_id)
    proj = Project(
        project_id=pid,
        org_id=principal.org_id,
        name=name,
        default_unit=unit,
        schema_version="1.1",
        owner_id=principal.user_id,
        description=str(payload.get("description", "")),
    )
    db.add(proj)
    log_audit(db, principal, "project.create", "project", pid, meta={"name": name, "defaultUnit": unit})
    db.commit()
    return {
        "projectId": proj.project_id,
        "orgId": proj.org_id,
        "name": proj.name,
        "defaultUnit": proj.default_unit,
        "schemaVersion": proj.schema_version,
        "ownerId": proj.owner_id,
        "description": proj.description,
    }


@app.post("/v1/projects/{project_id}/artifacts", status_code=201)
def api_create_artifact(
    project_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    proj = db.execute(
        select(Project).where(Project.org_id == principal.org_id, Project.project_id == project_id)
    ).scalar_one_or_none()
    if proj is None:
        raise ProblemError(404, "PROJECT_NOT_FOUND", "Project not found", f"Project '{project_id}' not found.", "Verify projectId.", trace_id=principal.trace_id)
    kind = str(payload.get("kind", "part")).strip().lower()
    if kind not in ("part", "assembly", "sketch", "bom"):
        raise ProblemError(422, "INVALID_KIND", "Unsupported artifact kind", f"Kind '{kind}' invalid.", "Use part, assembly, sketch, or bom.", trace_id=principal.trace_id)
    aid = str(payload.get("artifactId") or f"{kind}_{uuid.uuid4().hex[:8]}").strip()
    rj.text(aid, "artifactId", 64)
    if db.get(Artifact, aid) is not None:
        raise ProblemError(409, "ARTIFACT_EXISTS", "Artifact ID exists", f"Artifact '{aid}' already exists.", "Choose a unique artifactId.", trace_id=principal.trace_id)
    title = str(payload.get("title", "")).strip() or f"New {kind}"
    article = str(payload.get("article", "")).strip() or aid.upper()
    material = str(payload.get("materialCode", "STEEL_S235")).strip().upper()
    for value, field, size in ((title, "title", 255), (article, "article", 128), (material, "materialCode", 64)):
        rj.text(value, field, size)
    empty: dict[str, Any] = {"features": [], "sketches": {}} if kind == "part" else {"occurrences": [], "mates": []}
    snapshot = dict(rj.check_snapshot(kind, payload.get("snapshot") or empty))
    metrics: dict[str, Any] = {}
    ghash: str | None = None
    release_blocked = False
    if kind == "part" and snapshot.get("features"):
        rep = _rebuild_from_snapshot(aid, snapshot, rev=1)
        release_blocked = rep.release_blocked
        if rep.body is not None:
            metrics = rep.body.to_metrics_dict()
            ghash = compute_geometry_hash(metrics, snapshot=snapshot)
    art = Artifact(
        artifact_id=aid,
        org_id=principal.org_id,
        project_id=project_id,
        kind=kind,
        title=title,
        article=article,
        material_code=material,
        current_rev=1,
        status="draft",
        owner_app="OpenSolid",
    )
    db.add(art)
    db.flush()
    rev_obj = Revision(
        org_id=principal.org_id,
        artifact_id=aid,
        rev=1,
        status="draft",
        snapshot=snapshot,
        metrics=metrics,
        geometry_hash=ghash,
        author_id=principal.user_id,
        release_blocked=release_blocked,
    )
    db.add(rev_obj)
    log_audit(db, principal, "artifact.create", "artifact", aid, new_rev=1, meta={"kind": kind, "projectId": project_id})
    db.commit()
    return _serialize_artifact(art, rev_obj)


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
        if not principal.has_perm("read_draft"):
            try:
                out.append(_as_published(_serialize_artifact(a, shown := _readable_revision(db, principal, a)), shown))
            except ProblemError:
                pass  # nothing of it was ever published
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
    require_permission(principal, "read_draft")  # a package holds every revision of the project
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
    with tempfile.TemporaryDirectory() as tmp:
        zp = Path(tmp) / "upload.zip"
        await run_in_threadpool(_save_upload, file, zp)
        res = await run_in_threadpool(validate_project_package, zp)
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


@app.post("/v1/projects/import-package", status_code=201)
async def api_import_package(
    file: UploadFile = File(...),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")

    def run() -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            zp = Path(tmp) / "upload.zip"
            _save_upload(file, zp)
            try:
                result = import_project_package(db, principal, zp)
                db.commit()
            except PackageError as exc:
                db.rollback()
                raise ProblemError(
                    422,
                    exc.code,
                    "Package cannot be opened",
                    str(exc),
                    "Nothing was written. Export a new package from the source and try again.",
                    trace_id=principal.trace_id,
                ) from None
            except BaseException:
                db.rollback()
                raise
        return result

    return await run_in_threadpool(run)


# ---------------- API-02 Revisions Command ----------------
@app.get("/v1/artifacts/{artifact_id}")
def get_artifact(
    artifact_id: str,
    rev: int | None = Query(default=None, ge=1, le=rj.MAX_REV),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _readable_revision(db, principal, art, rev=rev)
    data = _serialize_artifact(art, rev_row)
    if not principal.has_perm("read_draft"):
        data = _as_published(data, rev_row)
    if art.kind == "part" and rev_row.snapshot.get("features"):
        rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot, rev=rev_row.rev, version=snapshot_version_of(art))
        data["rebuild"] = rep.to_dict()
        if rep.body is not None:
            data["mesh"] = tessellate_body(rep.body)
            data["metrics"] = (
                _shown_metrics(art, rev_row.rev, rev_row.snapshot["features"], rep.body) if rep.ok else rep.body.to_metrics_dict()
            )
            try:  # only shown: reading an artifact writes nothing
                _confirmed_face(art, rev_row, rep.body)
            except KernelError as exc:
                data["isStale"], data["staleReason"] = True, str(exc)
    if art.kind == "assembly" and has_face_mates(rev_row.snapshot):
        data["mateIssues"] = _mate_resolver(db, principal, art).issues(rev_row.snapshot)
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
    if not principal.has_perm("read_draft"):
        _readable_revision(db, principal, art)
        rows = [r for r in rows if r.status == "published"]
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
            # Made elsewhere: who and what was decided there gives nobody a right or a signature here
            "imported": r.author_id.startswith(FOREIGN),
        }
        for r in rows
    ]


@app.post("/v1/artifacts/{artifact_id}/revisions")
def create_revision(
    artifact_id: str,
    payload: dict[str, Any],
    if_match: str | None = Header(default=None, alias="If-Match"),
    x_snapshot_version: str | None = Header(default=None, alias="X-Snapshot-Version"),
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

    rj.check_snapshot(art.kind, payload.get("snapshot", {}))
    rj.record(payload.get("metrics", {}), "metrics")

    # 2. Idempotency check BEFORE If-Match
    scope = f"POST:/v1/artifacts/{artifact_id}/revisions"
    fingerprint = compute_semantic_fingerprint(payload)
    replayed = check_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, principal.trace_id)
    if replayed is not None:
        code, body = replayed
        return JSONResponse(status_code=code, content={**body, "replayed": True})

    # 3. Base revision / snapshot version check ONLY for new operations
    expected_rev, expected_ver = _parse_preconditions(principal, if_match, x_snapshot_version, {})
    if (expected_rev is not None and expected_rev != art.current_rev) or (
        expected_ver is not None and expected_ver != snapshot_version_of(art)
    ):
        raise _edit_conflict_problem(db, principal, artifact_id, expected_rev, expected_ver, payload)
    observed_rev, observed_ver = art.current_rev, snapshot_version_of(art)
    if art.kind == "assembly" and isinstance(payload.get("snapshot"), dict) and has_face_mates(payload["snapshot"]):
        payload = {**payload, "snapshot": _mate_resolver(db, principal, art).with_evidence(payload["snapshot"])}

    # Async queue mode (202 Accepted) — persist FULL command payload & conditions for worker!
    if prefer and "respond-async" in prefer.lower():
        snapshot = payload.get("snapshot", {})
        op, _job = enqueue_job(
            db,
            principal.org_id,
            kind="create_revision",
            payload={
                "artifactId": art.artifact_id,
                "expectedRev": art.current_rev,
                "expectedSnapshotVersion": snapshot_version_of(art),
                "snapshot": snapshot,
                "metrics": payload.get("metrics", {}),
                "idempotencyKey": idempotency_key,
                "fingerprint": fingerprint,
                "scope": scope,
                "userId": principal.user_id,
                "role": principal.role,
                "traceId": principal.trace_id,
            },
        )
        body = {
            "operationId": op.operation_id,
            "statusUrl": f"/v1/operations/{op.operation_id}",
            "status": "accepted",
            "artifactId": art.artifact_id,
            "expectedRev": art.current_rev,
        }
        store_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, 202, body)
        db.commit()
        return JSONResponse(status_code=202, content=body)

    snapshot = payload.get("snapshot", {})
    metrics: dict[str, Any] = payload.get("metrics", {})
    release_blocked = False
    ghash: str | None = None
    new_rev = art.current_rev + 1
    if art.kind == "part" and snapshot.get("features"):
        rep = _rebuild_from_snapshot(art.artifact_id, snapshot, rev=new_rev)
        release_blocked = rep.release_blocked
        if rep.body is not None:
            metrics = rep.body.to_metrics_dict()
            ghash = compute_geometry_hash(metrics, snapshot=snapshot)

    try:
        resp_body = commit_revision_transaction(
            db,
            principal,
            art,
            snapshot,
            metrics=metrics,
            release_blocked=release_blocked,
            geometry_hash=ghash,
            idempotency_key=idempotency_key,
        )
    except ConcurrentWriteError as exc:
        db.rollback()
        replayed = check_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, principal.trace_id)
        if replayed is not None:
            code, body = replayed
            return JSONResponse(status_code=code, content={**body, "replayed": True})
        if expected_rev is None and expected_ver is None:
            raise concurrent_write_problem(principal, artifact_id) from exc
        raise _edit_conflict_problem(db, principal, artifact_id, observed_rev, observed_ver, payload) from exc
    store_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, 201, resp_body)
    db.commit()
    return JSONResponse(
        status_code=201,
        content=resp_body,
        headers={"ETag": f'"{art.current_rev}"'},
    )


# ---------------- Sketch Solve ----------------
def _read_sketch(
    payload: dict[str, Any],
) -> tuple[dict[str, Point2D], dict[str, Line2D], dict[str, Circle2D], list[SketchConstraint]]:
    def group(key: str) -> dict[str, dict[str, Any]]:
        return {k: rj.record(v, f"{key}.{k}") for k, v in rj.record(payload.get(key, {}), key).items()}

    pts, lns, circs = {}, {}, {}
    for k, v in group("points").items():
        pts[k] = Point2D(
            id=str(rj.text(v.get("id", k), f"points.{k}.id")), x=rj.number(v.get("x"), f"points.{k}.x"),
            y=rj.number(v.get("y"), f"points.{k}.y"), fixed=v.get("fixed") is True,
        )

    def point(v: dict[str, Any], key: str, where: str) -> str:
        if not isinstance(v.get(key), str) or v[key] not in pts:
            raise rj.invalid(f"{where}.{key}", "the id of a point of this sketch is expected")
        return v[key]

    for k, v in group("lines").items():
        at = f"lines.{k}"
        lns[k] = Line2D(id=str(rj.text(v.get("id", k), f"{at}.id")), p1=point(v, "p1", at), p2=point(v, "p2", at))
    for k, v in group("circles").items():
        at = f"circles.{k}"
        circs[k] = Circle2D(
            id=str(rj.text(v.get("id", k), f"{at}.id")), center=point(v, "center", at),
            radius=rj.number(v.get("radius"), f"{at}.radius", above=0),
        )
    cons = []
    for i, c in enumerate(rj.items(payload.get("constraints", []), "constraints")):
        at = f"constraints[{i}]"
        rj.record(c, at)
        ids = rj.items(c.get("entityIds"), f"{at}.entityIds", minimum=1)
        for e in ids:
            if not isinstance(e, str) or not (e in pts or e in lns or e in circs):
                raise rj.invalid(f"{at}.entityIds", "ids of points, lines and circles of this sketch are expected")
        value = c.get("value")
        cons.append(
            SketchConstraint(
                id=str(rj.text(c.get("id"), f"{at}.id")),
                kind=rj.text(c.get("kind"), f"{at}.kind"),  # type: ignore[arg-type]
                entity_ids=ids,
                value=None if value is None else rj.number(value, f"{at}.value"),
                unit=str(rj.text(c.get("unit") or "mm", f"{at}.unit", 16)),
            )
        )
    return pts, lns, circs, cons


@app.post("/v1/sketches/solve")
def api_solve_sketch(
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    require_permission(principal, "read_draft")
    pts, lns, circs, cons = _read_sketch(payload)
    doc = SketchDocument(
        id=str(payload.get("id", "sk_live")),
        points=pts,
        lines=lns,
        circles=circs,
        constraints=cons,
        last_valid_snapshot=payload.get("lastValidSnapshot"),
    )
    try:
        res = solve_sketch(doc)
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
        # The constraints name something that is not in the sketch or not of the right kind
        raise rj.invalid("constraints", f"the sketch cannot be read ({type(exc).__name__}: {str(exc)[:80]})") from exc
    out = res.to_dict()
    out["profiles"] = extract_closed_profiles(doc) if res.status != "CONFLICT" else []
    return out


# ---------------- Part Rebuild / Rebind / Contour / Export ----------------
@app.post("/v1/parts/{artifact_id}/rebuild")
def api_rebuild_part(
    artifact_id: str,
    payload: dict[str, Any],
    if_match: str | None = Header(default=None, alias="If-Match"),
    x_snapshot_version: str | None = Header(default=None, alias="X-Snapshot-Version"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    rj.check_snapshot("part", {"features": payload.get("features", [])}, "request")
    raw_features = payload.get("features", rev_row.snapshot.get("features", []))
    preview_only = bool(payload.get("preview", False))

    scope = f"POST:/v1/parts/{artifact_id}/rebuild"
    request_semantics: dict[str, Any] = {
        "artifactId": artifact_id,
        "sketches": payload.get("sketches"),
        "expectedRev": payload.get("expectedRev"),
        "expectedSnapshotVersion": payload.get("expectedSnapshotVersion"),
    }
    # Omitted features stay omitted: the stored ones may change between a request and its retry
    if "features" in payload:
        request_semantics["features"] = raw_features
    fingerprint = compute_semantic_fingerprint(request_semantics)

    if not preview_only:
        # 1. Idempotency check BEFORE the immutability and precondition checks (SYNC-12): replaying
        #    a completed operation writes nothing, whatever happened to the revision since
        if idempotency_key:
            replayed = check_idempotency(
                db, principal.org_id, scope, idempotency_key, fingerprint, principal.trace_id
            )
            if replayed is not None:
                _code, body = replayed
                return {**body, "replayed": True}

        # 2. A new operation must not touch an immutable revision
        _ensure_rev_immutable_guard(art, rev_row, principal.trace_id, "rebuild")

        # 3. Check expected revision and snapshot version (headers OR body fields)
        expected_rev, expected_ver = _parse_preconditions(principal, if_match, x_snapshot_version, payload)
        if (expected_rev is not None and expected_rev != art.current_rev) or (
            expected_ver is not None and expected_ver != snapshot_version_of(art)
        ):
            raise _edit_conflict_problem(db, principal, artifact_id, expected_rev, expected_ver, payload)

    feats = [Feature.from_dict(f) for f in raw_features]
    cache_key = (art.artifact_id, rev_row.rev)
    cache = PartRebuildCache() if preview_only else _private_cache(cache_key)
    rep = rebuild_part(feats, cache=cache)

    snap_preview = dict(rev_row.snapshot)
    snap_preview["features"] = [f.to_dict() for f in feats]
    if "sketches" in payload and isinstance(payload["sketches"], dict):
        snap_preview["sketches"] = payload["sketches"]

    resp: dict[str, Any] = {"rebuild": rep.to_dict(), "preview": preview_only}
    if rep.body is not None:
        if not rep.body.metrics_computed:
            raise ProblemError(
                500,
                "INCOMPLETE_METRICS",
                "Body metrics were not finalized",
                "Refusing to return or persist an intermediate unfinalized body.",
                "Retry rebuild cleanly.",
                trace_id=principal.trace_id,
            )
        metrics = rep.body.to_metrics_dict()
        resp["metrics"] = metrics
        resp["mesh"] = tessellate_body(rep.body)
        resp["geometryHash"] = compute_geometry_hash(metrics, snapshot=snap_preview)

    if not preview_only:
        observed_rev, observed_ver = art.current_rev, snapshot_version_of(art)
        try:
            _rev, new_snap_ver = claim_snapshot_write(db, art)
        except ConcurrentWriteError as exc:
            db.rollback()
            # The winner may be a parallel copy of this very request
            replayed = check_idempotency(
                db, principal.org_id, scope, idempotency_key, fingerprint, principal.trace_id
            )
            if replayed is not None:
                return {**replayed[1], "replayed": True}
            raise _edit_conflict_problem(
                db, principal, artifact_id, observed_rev, observed_ver, payload
            ) from exc
        _recheck_immutable_after_claim(db, principal, art, rev_row, "rebuild")
        rev_row.snapshot = snap_preview
        rev_row.release_blocked = rep.release_blocked
        resp["snapshotVersion"] = new_snap_ver
        resp["rev"] = observed_rev
        if rep.body is not None:
            new_hash = resp["geometryHash"]
            if art.confirmed_contour_hash and new_hash != art.confirmed_contour_hash:
                art.is_stale = True
                art.stale_reason = "Geometry or feature coordinates changed; planar contour must be re-confirmed."
                art.confirmed_contour_hash = None
                art.confirmed_contour_face_ref = None
                art.confirmed_contour_data = None
            rev_row.metrics = metrics
            rev_row.geometry_hash = new_hash
            if rep.ok:
                resp["metrics"] = _shown_metrics(art, rev_row.rev, snap_preview["features"], rep.body)
        elif rep.release_blocked or art.confirmed_contour_hash:
            art.is_stale = True
            art.stale_reason = (
                "Rebuild blocked by unresolved topological reference."
                if rep.release_blocked
                else "The part has no body any more; planar contour must be re-confirmed."
            )
            art.confirmed_contour_hash = None
            art.confirmed_contour_face_ref = None
            art.confirmed_contour_data = None
        if idempotency_key:
            store_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, 200, resp)
        log_audit(
            db,
            principal,
            action="part.rebuild",
            target_type="artifact",
            target_id=art.artifact_id,
            prev_rev=observed_rev,
            new_rev=observed_rev,
            meta={"ok": rep.ok, "releaseBlocked": rep.release_blocked, "snapshotVersion": new_snap_ver},
        )
        _commit_and_publish_cache(db, cache_key, new_snap_ver, cache)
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
    _ensure_rev_immutable_guard(art, rev_row, principal.trace_id, "rebind")

    feature_id = payload.get("featureId")
    try:
        face_ref_from_json(payload.get("newFaceRef"))
    except InvalidFaceRefError as exc:
        raise _invalid_face_ref(principal, str(exc)) from exc
    new_face_ref = {k: v for k, v in payload["newFaceRef"].items() if k != "evidence"}
    feats = [Feature.from_dict(f) for f in rev_row.snapshot.get("features", [])]
    if not isinstance(feature_id, str) or all(f.feature_id != feature_id for f in feats):
        raise ProblemError(
            422, "INVALID_SCHEMA", "Feature not found", "featureId does not name a feature of this part.",
            "Send the featureId of a feature that needs a face.", trace_id=principal.trace_id,
        )
    cache_key = (art.artifact_id, rev_row.rev)
    cache = _private_cache(cache_key)
    rep = rebind_feature_reference(feats, feature_id, new_face_ref, cache=cache)
    still = next((d for d in rep.diagnostics if d.get("featureId") == feature_id), None)
    if feature_id in rep.broken_feature_ids and still is not None and still.get("code") == "BROKEN_REF":
        # Writing it would replace the list of candidates by a name that leads nowhere
        raise ProblemError(
            422, "FACE_NOT_FOUND", "The selected face does not exist",
            f"The part has no face '{str(new_face_ref.get('canonical', ''))[:120]}'. Nothing was changed.",
            "Select one of the offered faces.", trace_id=principal.trace_id,
        )

    snap = dict(rev_row.snapshot)
    snap["features"] = [f.to_dict() for f in feats]
    new_ver = _claim_or_409(db, principal, art)
    _recheck_immutable_after_claim(db, principal, art, rev_row, "rebind")
    rev_row.snapshot = snap
    rev_row.release_blocked = rep.release_blocked
    out: dict[str, Any] = {"rebuild": rep.to_dict(), "snapshotVersion": new_ver}
    if rep.body is not None:
        metrics = rep.body.to_metrics_dict()
        ghash = compute_geometry_hash(metrics, snapshot=snap)
        if art.confirmed_contour_hash and ghash != art.confirmed_contour_hash:
            art.is_stale = True
            art.confirmed_contour_hash = None
            art.confirmed_contour_face_ref = None
            art.confirmed_contour_data = None
        rev_row.metrics = metrics
        rev_row.geometry_hash = ghash
        out["metrics"] = _shown_metrics(art, rev_row.rev, snap["features"], rep.body) if rep.ok else metrics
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
    _commit_and_publish_cache(db, cache_key, new_ver, cache)
    return out


def _confirmed_face(art: Artifact, rev_row: Revision, body: BodyResult) -> TopoRef | None:
    """The face with a confirmed contour of this very revision. None: nothing is confirmed for it, or it is known as stale.

    Raises ContourNotCurrentError if there is a confirmation, but its face is not certain any more.
    """
    if art.is_stale or not art.confirmed_contour_face_ref or rev_row.rev != art.current_rev:
        return None
    if art.confirmed_contour_hash != rev_row.geometry_hash:
        raise ContourNotCurrentError(f"The contour was confirmed for other geometry; {RECONFIRM}")
    data = art.confirmed_contour_data
    contour = data if data and data.get("rev") == rev_row.rev else None
    return find_confirmed_face(body, art.confirmed_contour_face_ref, contour, rev_row.metrics)


def _requested_face(
    principal: Principal, art: Artifact, rev_row: Revision, body: BodyResult, face_ref: str | None
) -> TopoRef:
    """Face of a DXF or of the loops: the given one, else the confirmed one, else the first horizontal one."""
    try:
        if not face_ref or face_ref == art.confirmed_contour_face_ref:
            if confirmed := _confirmed_face(art, rev_row, body):
                return confirmed
        if face_ref:
            return parse_face_ref(face_ref)
    except ContourNotCurrentError as exc:
        raise ProblemError(
            409,
            "CONTOUR_UNCONFIRMED",
            "The confirmed contour does not match the present geometry",
            str(exc),
            "Select the face, check its loops and confirm the contour again.",
            trace_id=principal.trace_id,
        ) from exc
    except KernelError as exc:
        raise _face_problem(principal, exc) from exc
    top = next((f for f in body.face_summaries if f.is_planar and f.normal[2] > 0.99), None)
    if top is None:
        raise ProblemError(422, "NO_PLANAR_FACE", "No planar top face found", "Select a planar face explicitly.", "Specify face_ref.", trace_id=principal.trace_id)
    return top.topo_ref


def _invalid_face_ref(principal: Principal, detail: str) -> ProblemError:
    return ProblemError(
        422, "INVALID_SCHEMA", "Face reference cannot be read", detail,
        "Send the topoRef of a face from GET /v1/artifacts/{id}.", trace_id=principal.trace_id,
    )


def _selected_face(principal: Principal, art: Artifact, rev_row: Revision, rep: RebuildReport, ref: Any) -> TopoRef:
    """The face a person has selected. Evidence sent with it shows if the part has changed on the server meanwhile."""
    try:
        name = face_ref_from_json(ref)
        if "evidence" not in ref or rep.body is None or not rep.ok:
            return name
        features = [Feature.from_dict(f) for f in rev_row.snapshot.get("features", [])]
        return PartFaces(art.artifact_id, rev_row.rev, features, rep.body).find(name.canonical, ref["evidence"]).topo_ref
    except InvalidFaceRefError as exc:
        raise _invalid_face_ref(principal, str(exc)) from exc
    except MateRefError as exc:
        if exc.reason == "INVALID":
            raise _invalid_face_ref(principal, str(exc)) from exc
        raise ProblemError(
            409,
            "CONTOUR_UNCONFIRMED",
            "The selected face is not certain in the present geometry",
            str(exc),
            "Reload the part, select the face, check its loops and confirm the contour again.",
            trace_id=principal.trace_id,
        ) from exc


def _face_problem(principal: Principal, exc: KernelError) -> ProblemError:
    title = "Non-planar face rejected" if isinstance(exc, NonPlanarFaceError) else "Face cannot be used"
    return ProblemError(422, "NON_PLANAR_FACE", title, str(exc), "Select a planar face.", trace_id=principal.trace_id)


@app.get("/v1/parts/{artifact_id}/face-loops")
def api_get_face_loops(
    artifact_id: str,
    face_ref: str | None = Query(default=None),
    rev: int | None = Query(default=None, ge=1, le=rj.MAX_REV),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return exact OCCT planar face loops & thickness for UI previews and X32 transfers."""
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _readable_revision(db, principal, art, rev=rev)
    rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot, rev=rev_row.rev, version=snapshot_version_of(art))
    if rep.body is None:
        raise ProblemError(422, "NO_BODY", "No valid solid body", "Build part first.", "Rebuild.", trace_id=principal.trace_id)
    tref = _requested_face(principal, art, rev_row, rep.body, face_ref)
    try:
        loops = extract_face_loops(rep.body, tref)
    except KernelError as exc:
        raise _face_problem(principal, exc) from exc
    return {
        **loops,
        "artifactId": art.artifact_id,
        "rev": rev_row.rev,
        "geometryHash": rev_row.geometry_hash,
    }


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
    rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot, rev=rev_row.rev, version=snapshot_version_of(art))
    if rep.body is None:
        raise ProblemError(422, "NO_BODY", "No valid solid body", "Build part first.", "Rebuild.", trace_id=principal.trace_id)

    if (face_ref := payload.get("faceRef")) is not None:
        tref = _selected_face(principal, art, rev_row, rep, face_ref)
    else:
        up = [f for f in rep.body.face_summaries if f.is_planar and f.normal[2] > 0.99]
        if len(up) > 1:  # choosing one of them would be choosing for the person
            raise ProblemError(422, "FACE_NOT_SELECTED", "No face is selected", f"{len(up)} planar faces look up, so none of them is taken by default.", "Select a face and send its faceRef.", trace_id=principal.trace_id)
        if not up:
            raise ProblemError(422, "NO_PLANAR_FACE", "No planar top face found", "Select a planar face explicitly.", "Specify faceRef.", trace_id=principal.trace_id)
        tref = up[0].topo_ref

    try:
        loops = extract_face_loops(rep.body, tref)
    except KernelError as exc:
        raise _face_problem(principal, exc) from exc

    metrics = rep.body.to_metrics_dict()
    ghash = compute_geometry_hash(metrics, snapshot=rev_row.snapshot)
    try:
        claim_contour_confirmation(
            db,
            art,
            geometry_hash=ghash,
            face_ref=tref.canonical,
            data={**loops, "rev": rev_row.rev, "geometryHash": ghash},
        )
    except ConcurrentWriteError as exc:
        db.rollback()
        raise concurrent_write_problem(principal, artifact_id) from exc
    rev_row.geometry_hash = ghash
    log_audit(
        db,
        principal,
        action="part.confirm_contour",
        target_type="artifact",
        target_id=art.artifact_id,
        new_rev=art.current_rev,
        meta={"faceRef": tref.canonical, "loopCount": loops["loopCount"], "thicknessMm": loops["thicknessMm"]},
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
    rev: int | None = Query(default=None, ge=1, le=rj.MAX_REV),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> Response:
    require_permission(principal, "export")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _readable_revision(db, principal, art, rev=rev)
    rep = _rebuild_from_snapshot(art.artifact_id, rev_row.snapshot, rev=rev_row.rev, version=snapshot_version_of(art))
    if rep.body is None:
        raise ProblemError(422, "NO_BODY", "No body to export", "Rebuild part first.", "Fix geometry.", trace_id=principal.trace_id)
    _refuse_blocked_export(principal, rev_row, rep)

    fmt_low = fmt.lower()
    face_headers: dict[str, str] = {}
    face_meta: dict[str, str] = {}
    if fmt_low == "step":
        data = export_step_bytes(rep.body.shape)
        media = "application/step"
        ext = "step"
    elif fmt_low == "stl":
        data = export_stl_bytes(rep.body.shape)
        media = "model/stl"
        ext = "stl"
    elif fmt_low == "dxf":
        # A file for cutting shows a face that was named or confirmed, never one the server picked (SLD-DXF-SELECTION)
        if not face_ref:
            try:
                confirmed = _confirmed_face(art, rev_row, rep.body)
            except (ContourNotCurrentError, KernelError):
                confirmed = None  # _requested_face explains why
            else:
                if confirmed is None:
                    raise ProblemError(
                        422, "FACE_NOT_SELECTED", "No face is selected for the DXF",
                        "The request names no face and this revision has no current confirmed contour.",
                        "Select a planar face and send face_ref, or confirm its contour first.", trace_id=principal.trace_id,
                    )
        tref = _requested_face(principal, art, rev_row, rep.body, face_ref)
        try:
            data, meta = export_face_dxf_bytes(rep.body, tref)
        except (NonPlanarFaceError, KernelError) as exc:
            raise ProblemError(422, "NON_PLANAR_FACE", "DXF export failed", str(exc), "Select a planar face.", trace_id=principal.trace_id) from exc
        # The answer and the audit log say which face it was and why
        chosen = "explicit" if face_ref else "confirmed"
        face_meta = {"faceRef": meta["faceRef"]["canonical"], "faceSelection": chosen}
        face_headers = {"X-Face-Ref": quote(face_meta["faceRef"], safe=":"), "X-Face-Selection": chosen}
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
        meta={"format": fmt_low, "sha256": blob_info["sha256"], "byteLength": blob_info["byteLength"], **face_meta},
    )
    db.commit()
    return Response(
        content=data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{art.artifact_id}_r{rev_row.rev}.{ext}"',
            "X-Content-SHA256": blob_info["sha256"],
            **face_headers,
        },
    )


@app.post("/v1/exchange/step/validate")
async def api_validate_step_upload(
    file: UploadFile = File(...),
    expected_volume_mm3: float | None = Query(default=None),
    principal: Principal = Depends(get_principal),
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        sp = Path(tmp) / "upload.step"
        await run_in_threadpool(_save_upload, file, sp)
        return await run_in_threadpool(
            import_step_and_validate, sp, expected_volume_mm3=expected_volume_mm3, use_sandbox=True
        )


# ---------------- Assemblies (SLD-F04, F05, F06, Section) ----------------
def _load_part_revision_or_404(
    db: Session,
    principal: Principal,
    part_id: str,
    part_rev: int,
) -> tuple[Artifact, Revision]:
    part_art = db.execute(
        select(Artifact).where(Artifact.org_id == principal.org_id, Artifact.artifact_id == part_id)
    ).scalar_one_or_none()
    if part_art is None:
        raise ProblemError(
            404,
            "PART_NOT_FOUND",
            "Referenced part not found",
            f"Assembly references missing part '{part_id}' (rev {part_rev}).",
            "Add the missing part or update the occurrence reference.",
            trace_id=principal.trace_id,
        )
    rev_row = db.execute(
        select(Revision).where(Revision.artifact_id == part_art.artifact_id, Revision.rev == part_rev)
    ).scalar_one_or_none()
    if rev_row is None:
        raise ProblemError(
            404,
            "PART_REVISION_NOT_FOUND",
            "Referenced part revision not found",
            f"Assembly references '{part_id}' rev {part_rev}, which does not exist.",
            "Pin occurrence to an existing revision or create the missing revision first.",
            trace_id=principal.trace_id,
        )
    return part_art, _readable_revision(db, principal, part_art, rev=part_rev)


@app.get("/v1/assemblies/{artifact_id}/bom")
def api_get_bom(
    artifact_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _readable_revision(db, principal, art)
    occs = [
        Occurrence(
            occurrence_id=o["occurrenceId"],
            part_id=o["partId"],
            part_rev=int(o["partRev"]),
            article=o.get("article") or o["partId"],
            material_code=o.get("materialCode") or "STEEL_S235",
            visible=bool(o.get("visible", True)),
            grounded=bool(o.get("grounded", False)),
            transform=RigidTransform.from_dict(o.get("transform")),
            name=o.get("name", ""),
            pin_reason=o.get("pinReason"),
        )
        for o in rev_row.snapshot.get("occurrences", [])
    ]
    # Compute EVERY (partId, partRev) volume strictly from its real persisted Revision record!
    part_vols: dict[str, float] = {}
    for occ in occs:
        rkey = f"{occ.part_id}@{occ.part_rev}"
        if rkey not in part_vols:
            part_art, part_rev_row = _load_part_revision_or_404(db, principal, occ.part_id, occ.part_rev)
            vol = part_rev_row.metrics.get("volumeMm3")
            if vol is None and part_rev_row.snapshot.get("features"):
                rep = _rebuild_from_snapshot(
                    part_art.artifact_id, part_rev_row.snapshot, rev=part_rev_row.rev, version=snapshot_version_of(part_art)
                )
                vol = rep.body.volume_mm3 if rep.body is not None else 0.0
            part_vols[rkey] = float(vol or 0.0)
    lines = compute_bom(occs, part_vols)
    return {
        "artifactId": art.artifact_id,
        "rev": rev_row.rev,
        "lines": [ln.to_dict() for ln in lines],
        "totalInstances": len(occs),
        "visibilityAffectsBom": False,
        "volumesVerifiedFromBodies": True,
    }


def _part_rev(value: Any, principal: Principal) -> int:
    """A revision number is a whole number; a fraction or a boolean is refused, not rounded."""
    text = str(value) if type(value) is int else value
    if isinstance(text, str) and text.isascii() and text.isdigit() and len(text) <= 9:
        return int(text)
    raise ProblemError(
        422, "INVALID_PART_REVISION", "Part revision is not a number", f"partRev is {value!r:.40}, not a whole number.",
        "Send partRev as the number of an existing revision.", trace_id=principal.trace_id,
    )


@app.post("/v1/assemblies/{artifact_id}/occurrences", status_code=201)
def api_add_occurrence(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    _ensure_rev_immutable_guard(art, rev_row, principal.trace_id, "add_occurrence")
    part_id = str(payload.get("partId") or "")
    if not part_id:
        raise ProblemError(
            422, "INVALID_PAYLOAD", "Part is not named", "An occurrence needs partId.",
            "Send partId of an existing part.", trace_id=principal.trace_id,
        )
    part_rev = _part_rev(payload.get("partRev", 1), principal)
    part_art, _ = _load_part_revision_or_404(db, principal, part_id, part_rev)
    rj.check_transform(payload.get("transform"), "transform")
    snap = dict(rev_row.snapshot)
    occs = list(snap.get("occurrences", []))
    occ_id = str(payload.get("occurrenceId") or f"occ_{len(occs) + 1}_{uuid.uuid4().hex[:4]}")
    new_occ = {
        "occurrenceId": occ_id,
        "partId": part_id,
        "partRev": part_rev,
        "article": str(payload.get("article") or part_art.article),
        "materialCode": str(payload.get("materialCode") or part_art.material_code),
        "visible": bool(payload.get("visible", True)),
        "grounded": bool(payload.get("grounded", False)),
        "transform": payload.get("transform") or {"tx": 0, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        "name": str(payload.get("name") or f"{part_art.title} (r{part_rev})"),
        "pinReason": payload.get("pinReason"),
    }
    occs.append(new_occ)
    snap["occurrences"] = occs
    _claim_or_409(db, principal, art)
    _recheck_immutable_after_claim(db, principal, art, rev_row, "add_occurrence")
    rev_row.snapshot = snap
    log_audit(db, principal, "assembly.occurrence.add", "artifact", art.artifact_id, new_rev=art.current_rev, meta={"occId": occ_id, "partId": part_id, "partRev": part_rev})
    db.commit()
    return new_occ


@app.patch("/v1/assemblies/{artifact_id}/occurrences/{occ_id}")
def api_update_occurrence(
    artifact_id: str,
    occ_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_permission(principal, "edit")
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _get_latest_revision(db, art)
    _ensure_rev_immutable_guard(art, rev_row, principal.trace_id, "update_occurrence")
    rj.check_transform(payload.get("transform"), "transform")
    snap = dict(rev_row.snapshot)
    occs = [dict(o) for o in snap.get("occurrences", [])]
    found = next((o for o in occs if o["occurrenceId"] == occ_id), None)
    if found is None:
        raise ProblemError(404, "OCCURRENCE_NOT_FOUND", "Occurrence not found", f"'{occ_id}' not found.", "Check occurrence ID.", trace_id=principal.trace_id)
    moved = False
    if "partRev" in payload:
        new_rev = _part_rev(payload["partRev"], principal)
        _load_part_revision_or_404(db, principal, found["partId"], new_rev)
        moved = new_rev != int(found.get("partRev", 1))
        found["partRev"] = new_rev
    for k in ("visible", "grounded", "transform", "name", "pinReason"):
        if k in payload:
            found[k] = payload[k]
    snap["occurrences"] = occs
    if moved and has_face_mates(snap):
        resolver = _mate_resolver(db, principal, art)
        if issues := resolver.issues(snap, occ_id):
            raise resolver.refuse(issues)
        snap = resolver.with_evidence(snap)
    _claim_or_409(db, principal, art)
    _recheck_immutable_after_claim(db, principal, art, rev_row, "update_occurrence")
    rev_row.snapshot = snap
    db.commit()
    return found


@app.post("/v1/assemblies/{artifact_id}/solve")
def api_solve_assembly(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    _readable_revision(db, principal, art)
    snapshot = {k: payload.get(k) or [] for k in ("occurrences", "mates")}
    rj.check_occurrences(snapshot["occurrences"])
    try:
        occs = [
            Occurrence(
                occurrence_id=str(o["occurrenceId"]),
                part_id=o["partId"],
                part_rev=int(o["partRev"]),
                article=o.get("article") or o["partId"],
                material_code=o.get("materialCode", "STEEL_S235"),
                visible=bool(o.get("visible", True)),
                grounded=bool(o.get("grounded", False)),
                transform=RigidTransform.from_dict(o.get("transform")),
            )
            for o in snapshot["occurrences"]
        ]
        tolerance = float(payload.get("toleranceMm", 0.01))
        if not all(np.isfinite(list(o.transform.to_dict().values())).all() for o in occs) or not np.isfinite(tolerance):
            raise ValueError("positions and tolerance are finite numbers")
        if len({o.occurrence_id for o in occs}) != len(occs):
            raise ValueError("occurrenceId is not unique")
        if not isinstance(snapshot["mates"], list):
            raise TypeError("mates is a list")
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise invalid_mate(principal, f"{type(exc).__name__}: {exc}") from exc
    for o in occs:  # may this role see the parts at all, before any answer speaks about their faces
        _load_part_revision_or_404(db, principal, o.part_id, o.part_rev)
    # Every face is proven before anything is solved
    mates = _mate_resolver(db, principal, art).solver_mates(snapshot)
    # Load bodies strictly keyed by (partId, partRev) — NEVER substitute latest revision or dummy box!
    bodies_by_rev: dict[str, Any] = {}
    for o in occs:
        rev_key = f"{o.part_id}@{o.part_rev}"
        if rev_key not in bodies_by_rev:
            part_art, prev = _load_part_revision_or_404(db, principal, o.part_id, o.part_rev)
            rep = _rebuild_from_snapshot(part_art.artifact_id, prev.snapshot, rev=prev.rev, version=snapshot_version_of(part_art))
            if rep.body is None:
                raise ProblemError(409, "PART_BODY_INVALID", "Referenced part body invalid", f"Cannot build '{rev_key}'.", "Fix broken features on referenced part revision.", trace_id=principal.trace_id)
            bodies_by_rev[rev_key] = rep.body

    # Map occurrence-specific body lookup via synthetic keys matching solver expectations
    occs_solver = [
        Occurrence(
            occurrence_id=o.occurrence_id,
            part_id=f"{o.part_id}@{o.part_rev}",
            part_rev=o.part_rev,
            article=o.article,
            material_code=o.material_code,
            visible=o.visible,
            grounded=o.grounded,
            transform=o.transform,
        )
        for o in occs
    ]
    solve_res = solve_assembly(occs_solver, mates, bodies_by_rev)
    for o in occs_solver:
        o.transform = solve_res.transforms[o.occurrence_id]
    clash_res = detect_clashes(occs_solver, bodies_by_rev, tolerance_mm=tolerance)
    return {"solve": solve_res.to_dict(), "clashes": clash_res}


@app.post("/v1/assemblies/{artifact_id}/section")
def api_section_assembly(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    rev_row = _readable_revision(db, principal, art)
    occs_raw = rj.check_occurrences(payload.get("occurrences", rev_row.snapshot.get("occurrences", [])))
    plane_origin = payload.get("planeOrigin", [0.0, 0.0, 5.0])
    plane_normal = payload.get("planeNormal", [0.0, 0.0, 1.0])
    for vector, name in ((plane_origin, "planeOrigin"), (plane_normal, "planeNormal")):
        if len(rj.items(vector, name)) != 3:
            raise rj.invalid(name, "three numbers are expected")
        for v in vector:
            rj.number(v, name)
    if not any(plane_normal):
        raise rj.invalid("planeNormal", "a direction that is not zero is expected")

    # Build cached tessellation strictly keyed by (partId, partRev)!
    meshes: dict[tuple[str, int], tuple[np.ndarray, np.ndarray]] = {}
    for o in occs_raw:
        pid = str(o["partId"])
        prev_no = int(o.get("partRev", 1))
        cache_key = (pid, prev_no)
        if cache_key not in meshes:
            part_art, prev = _load_part_revision_or_404(db, principal, pid, prev_no)
            rep = _rebuild_from_snapshot(part_art.artifact_id, prev.snapshot, rev=prev.rev, version=snapshot_version_of(part_art))
            if rep.body is None:
                raise ProblemError(
                    409,
                    "PART_BODY_INVALID",
                    "Referenced part body invalid",
                    f"Cannot build '{pid}@{prev_no}' for section.",
                    "Resolve broken references on the part revision.",
                    trace_id=principal.trace_id,
                )
            m = tessellate_body(rep.body)
            meshes[cache_key] = (
                np.array(m["vertices"], dtype=float).reshape(-1, 3),
                np.array(m["indices"], dtype=np.int32),
            )

    prepared = []
    for o in occs_raw:
        pid = str(o["partId"])
        prev_no = int(o.get("partRev", 1))
        v, ix = meshes[(pid, prev_no)]
        tf = RigidTransform.from_dict(o.get("transform")).to_matrix()
        prepared.append({
            "occurrenceId": o["occurrenceId"],
            "partId": pid,
            "partRev": prev_no,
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
    if not principal.has_perm("read_draft"):  # proposals carry contours, sizes and lists of drafts
        return []
    stmt = select(Transfer).where(Transfer.org_id == principal.org_id)
    if project_id:
        stmt = stmt.where(Transfer.project_id == project_id)
    stmt = stmt.order_by(Transfer.created_at.desc())
    return [
        {**serialize_transfer(t), "isStale": t.is_stale or source_moved_on(db, t)} for t in db.execute(stmt).scalars().all()
    ]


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
        # Who may not read drafts any more still learns how the operation ended, not what it made
        "result": op.result if principal.has_perm("read_draft") else None,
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
    # A finished operation stays as it ended, also when it ends while this request runs
    db.execute(
        update(Operation)
        .where(Operation.operation_id == op.operation_id, Operation.status.in_(("pending", "running")))
        .values(status="canceled", cancel_requested=True)
    )
    db.commit()
    db.refresh(op)
    return {"operationId": op.operation_id, "status": op.status, "cancelRequested": op.cancel_requested}


# ---------------- Lifecycle (REV-01), Impact (REV-03), Conflicts (SYNC-13) ----------------
@app.post("/v1/artifacts/{artifact_id}/status")
def api_transition_status(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    try:
        res = transition_revision_status(db, principal, art, str(rj.text(payload.get("targetStatus"), "targetStatus", 32)),
                                         rj.text(payload.get("reason") or None, "reason", 4096, optional=True))
    except ConcurrentWriteError as exc:
        db.rollback()
        raise concurrent_write_problem(principal, artifact_id) from exc
    except ProblemError:
        db.rollback()
        raise
    db.commit()
    return res


@app.post("/v1/artifacts/{artifact_id}/unpublish")
def api_unpublish(
    artifact_id: str,
    payload: dict[str, Any],
    if_match: str | None = Header(default=None, alias="If-Match"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    require_permission(principal, "unpublish")  # access comes before the precondition (SYNC-12)
    expected_rev, _ = _parse_preconditions(
        principal, if_match, None, {"expectedRev": payload.get("expectedRev")}, reject_empty_rev=True
    )
    try:
        res = unpublish_artifact(db, principal, art, str(payload.get("reason", "")), expected_rev=expected_rev)
    except ConcurrentWriteError as exc:
        db.rollback()
        raise concurrent_write_problem(principal, artifact_id) from exc
    db.commit()
    return res


@app.get("/v1/artifacts/{artifact_id}/impact")
def api_impact_preview(
    artifact_id: str,
    base_rev: int = Query(..., ge=1, le=rj.MAX_REV),
    new_rev: int = Query(..., ge=1, le=rj.MAX_REV),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _get_artifact_or_404(db, principal, artifact_id)
    require_permission(principal, "read_draft")
    return build_impact_preview(db, principal.org_id, artifact_id, base_rev, new_rev)


@app.post("/v1/artifacts/{artifact_id}/impact/decide")
def api_impact_decide(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    art = _get_artifact_or_404(db, principal, artifact_id)
    try:
        res = apply_impact_decision(db, principal, art, str(rj.text(payload.get("decision"), "decision", 32)),
                                    rj.text(payload.get("reason") or None, "reason", 4096, optional=True))
    except ConcurrentWriteError as exc:
        db.rollback()
        raise concurrent_write_problem(principal, artifact_id) from exc
    db.commit()
    return res


@app.get("/v1/conflicts")
def api_list_conflicts(
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Only the author sees a rejected edit, and only while their role still allows reading drafts."""
    return list_visible_conflicts(db, principal)


@app.post("/v1/artifacts/{artifact_id}/conflicts", status_code=201)
def api_open_conflict(
    artifact_id: str,
    payload: dict[str, Any],
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Compare a preserved local edit with the server without trying to apply it.

    Used for edits that were refused without a conflict record (e.g. 409 REVISION_IMMUTABLE) or whose
    conflict was closed elsewhere. Repeating the call returns the same open conflict.
    """
    require_permission(principal, "edit")
    if not isinstance(payload.get("snapshot"), dict) and not isinstance(payload.get("features"), list):
        raise ProblemError(
            422,
            "LOCAL_EDIT_REQUIRED",
            "Local edit required",
            "Provide the local edit as 'features' or a full 'snapshot'.",
            "Send the preserved edit and retry.",
            trace_id=principal.trace_id,
        )
    rj.check_snapshot("part", {"features": payload.get("features") or []}, "request")
    base_rev, base_ver = _parse_preconditions(
        principal,
        None,
        None,
        {"expectedRev": payload.get("baseRev"), "expectedSnapshotVersion": payload.get("baseSnapshotVersion")},
    )
    return _record_edit_conflict(db, principal, artifact_id, base_rev, base_ver, payload)


@app.post("/v1/conflicts/{conflict_id}/refresh")
def api_refresh_conflict(
    conflict_id: str,
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Start a new comparison of the same local edit with the latest server state."""
    cfl, _ctx, art = load_conflict_for_edit(db, principal, conflict_id)
    res = refresh_conflict(db, principal, cfl, art)
    db.commit()
    return res


@app.post("/v1/conflicts/{conflict_id}/resolve")
def api_resolve_conflict(
    conflict_id: str,
    payload: dict[str, Any],
    if_match: str | None = Header(default=None, alias="If-Match"),
    x_snapshot_version: str | None = Header(default=None, alias="X-Snapshot-Version"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfl, ctx, art = load_conflict_for_edit(db, principal, conflict_id)
    if isinstance(payload.get("mergedSnapshot"), dict):
        rj.check_snapshot(art.kind, payload["mergedSnapshot"], "mergedSnapshot")
    expected_rev, expected_ver = _parse_preconditions(principal, if_match, x_snapshot_version, payload)
    action = str(payload.get("action", ""))
    scope = f"POST:/v1/conflicts/{conflict_id}/resolve"
    fingerprint = compute_semantic_fingerprint(
        {
            "action": action,
            "mergedSnapshot": payload.get("mergedSnapshot"),
            "expectedRev": expected_rev,
            "expectedSnapshotVersion": expected_ver,
        }
    )

    def replay() -> dict[str, Any] | None:
        stored = check_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, principal.trace_id)
        return {**stored[1], "replayed": True} if stored is not None else None

    if (replayed := replay()) is not None:
        return replayed
    try:
        res = resolve_conflict(
            db,
            principal,
            cfl,
            ctx,
            art,
            action,
            payload.get("mergedSnapshot"),
            str(payload.get("note") or ""),
            if_match_rev=expected_rev,
            expected_snapshot_version=expected_ver,
        )
        store_idempotency(db, principal.org_id, scope, idempotency_key, fingerprint, 200, res)
        db.commit()
        return res
    except ProblemError as exc:
        # A parallel copy of this very request may have closed the conflict first
        if exc.code == "CONFLICT_ALREADY_RESOLVED" and (replayed := replay()) is not None:
            return replayed
        raise
    except ConcurrentWriteError as exc:
        db.rollback()
        raise ProblemError(
            412,
            "CONFLICT_STALE",
            "Server state changed while the merge was being saved",
            f"'{art.artifact_id}' was changed by another request. The conflict stays open and nothing was written.",
            "Refresh and perform a fresh comparison against the latest server revision before merging.",
            trace_id=principal.trace_id,
            diagnostics={"conflictId": conflict_id},
        ) from exc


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
        body=str(rj.text(payload.get("body"), "body", 65536)),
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
    uid, role = payload.get("userId"), payload.get("role")
    flags = [payload[k] for k in ("canExport", "canRemoteAssist") if k in payload]
    if (
        not isinstance(uid, str)
        or not uid.strip()
        or not isinstance(role, str)
        or role not in ROLES
        or not all(isinstance(flag, bool) for flag in flags)
    ):
        raise ProblemError(
            422,
            "INVALID_SCHEMA",
            "Invalid membership",
            "userId must be a non-empty string, role a known role, canExport and canRemoteAssist booleans.",
            f"Use one of the roles: {', '.join(sorted(ROLES))}.",
            trace_id=principal.trace_id,
        )
    ensure_org_and_user(db, principal.org_id, uid)
    mem = db.execute(
        select(Membership).where(Membership.org_id == principal.org_id, Membership.user_id == uid)
    ).scalar_one_or_none()
    if mem is None:
        mem = Membership(
            org_id=principal.org_id,
            user_id=uid,
            role=role,
            can_export=bool(payload.get("canExport", False)),
            can_remote_assist=bool(payload.get("canRemoteAssist", False)),
        )
        db.add(mem)
    else:
        mem.role = role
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
_FRONTEND_DIST = Path(os.environ.get("OPENSOLID_FRONTEND_DIST", str(_REPO_ROOT / "frontend" / "dist")))
if _FRONTEND_DIST.exists():
    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        target = (_FRONTEND_DIST / full_path).resolve()
        if full_path and str(target).startswith(str(_FRONTEND_DIST.resolve())) and target.exists() and target.is_file():
            return FileResponse(target)
        return FileResponse(_FRONTEND_DIST / "index.html")
