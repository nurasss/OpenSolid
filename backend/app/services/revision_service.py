"""Revision lifecycle (REV-01), impact review (REV-03), and 3-way conflict service (SYNC-13)."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import log_audit
from app.core.errors import ProblemError
from app.core.security import Principal, require_permission
from app.db.models import Artifact, ConflictRecord, OutboxEvent, Revision, Transfer

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"in_review"},
    "in_review": {"approved", "draft"},  # reject returns to draft with mandatory reason
    "approved": {"published", "draft"},
    "published": {"archived", "published"},  # unpublish handled via dedicated endpoint
    "archived": set(),
}


IMMUTABLE_STATUSES: frozenset[str] = frozenset({"in_review", "approved", "published", "archived"})


def _normalize_feature_for_hash(feat: dict[str, Any]) -> dict[str, Any]:
    return {
        "featureId": feat.get("featureId"),
        "kind": feat.get("kind"),
        "parentIds": feat.get("parentIds", []),
        "sketchId": feat.get("sketchId"),
        "parameters": feat.get("parameters", {}),
        "unit": feat.get("unit", "mm"),
    }


def compute_geometry_hash(
    metrics: dict[str, Any],
    snapshot: dict[str, Any] | None = None,
    face_loops: dict[str, Any] | None = None,
    rev: int | None = None,
) -> str:
    """Compute a strict geometric + topological hash for contour confirmation (SLD-S03, X32).

    Includes volume, surface area, face count, closedness, per-face centroids/normals/areas/loops,
    feature parameters (e.g. hole coordinates!), and optional exact loop coordinates / thickness / units.
    """
    faces_norm = sorted(
        (
            {
                "ref": f.get("topoRef", {}).get("canonical", "") if isinstance(f.get("topoRef"), dict) else str(f.get("topoRef", "")),
                "isPlanar": bool(f.get("isPlanar", False)),
                "loopCount": int(f.get("loopCount", 0)),
                "areaMm2": round(float(f.get("areaMm2", 0.0)), 3),
                "normal": [round(float(x), 4) for x in f.get("normal", [0, 0, 0])],
                "centroid": [round(float(x), 3) for x in f.get("centroid", [0, 0, 0])],
            }
            for f in metrics.get("faces", [])
        ),
        key=lambda item: item["ref"],
    )
    payload: dict[str, Any] = {
        "volumeMm3": round(float(metrics.get("volumeMm3", 0.0)), 3),
        "surfaceAreaMm2": round(float(metrics.get("surfaceAreaMm2", 0.0)), 3),
        "faceCount": metrics.get("faceCount", 0),
        "isClosed": metrics.get("isClosed", False),
        "faces": faces_norm,
    }
    if snapshot is not None and snapshot.get("features") is not None:
        payload["features"] = [_normalize_feature_for_hash(f) for f in snapshot.get("features", [])]
    if face_loops is not None:
        payload["faceLoops"] = {
            "rev": rev,
            "faceRef": face_loops.get("faceRef"),
            "thicknessMm": round(float(face_loops.get("thicknessMm", 0.0)), 3),
            "units": face_loops.get("units", "mm"),
            "outerLoop": face_loops.get("outerLoop", []),
            "innerLoops": face_loops.get("innerLoops", []),
        }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


def transition_revision_status(
    db: Session,
    principal: Principal,
    artifact: Artifact,
    target_status: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Enforce REV-01 lifecycle state machine with role guards and non-destructive signatures."""
    if target_status == "in_review":
        require_permission(principal, "submit_review")
    elif target_status == "approved":
        require_permission(principal, "review")
    elif target_status == "draft" and artifact.status == "in_review":
        require_permission(principal, "review")
        if not (reason and reason.strip()):
            raise ProblemError(
                422,
                "REASON_REQUIRED",
                "Rejection reason required",
                "Rejecting a revision back to draft requires a documented reason.",
                "Provide a non-empty reason and retry.",
                trace_id=principal.trace_id,
            )
    elif target_status in ("published", "archived"):
        require_permission(principal, "publish")
    else:
        require_permission(principal, "edit")

    allowed = ALLOWED_TRANSITIONS.get(artifact.status, set())
    if target_status not in allowed:
        raise ProblemError(
            409,
            "INVALID_TRANSITION",
            "Invalid lifecycle transition",
            f"Cannot transition artifact from '{artifact.status}' to '{target_status}'.",
            f"Allowed next states: {', '.join(sorted(allowed)) or 'none'}.",
            trace_id=principal.trace_id,
        )

    rev_row = db.execute(
        select(Revision).where(
            Revision.artifact_id == artifact.artifact_id,
            Revision.rev == artifact.current_rev,
        )
    ).scalar_one_or_none()

    if target_status == "published" and rev_row is not None and rev_row.release_blocked:
        raise ProblemError(
            409,
            "RELEASE_BLOCKED",
            "Release blocked by unresolved geometry/ref diagnostics",
            "Cannot publish a revision that has broken or ambiguous topological references.",
            "Rebind affected features, rebuild cleanly, and re-submit for review.",
            trace_id=principal.trace_id,
        )

    prev_status = artifact.status
    artifact.status = target_status
    if rev_row is not None:
        rev_row.status = target_status
        if target_status == "approved":
            rev_row.reviewer_id = principal.user_id
            sig_src = f"{artifact.artifact_id}:{rev_row.rev}:{principal.user_id}:{rev_row.geometry_hash}"
            rev_row.decision_signature = hashlib.sha256(sig_src.encode()).hexdigest()[:32]
            rev_row.decision_reason = reason or "Approved"
        elif target_status == "draft" and prev_status == "in_review":
            rev_row.reviewer_id = principal.user_id
            rev_row.decision_reason = reason
        elif target_status == "published":
            rev_row.decision_reason = reason or rev_row.decision_reason or "Published"

    db.flush()
    log_audit(
        db,
        principal,
        action=f"artifact.status.{target_status}",
        target_type="artifact",
        target_id=artifact.artifact_id,
        prev_rev=artifact.current_rev,
        new_rev=artifact.current_rev,
        meta={"from": prev_status, "to": target_status, "reason": reason or ""},
    )
    return {
        "artifactId": artifact.artifact_id,
        "rev": artifact.current_rev,
        "status": artifact.status,
        "previousStatus": prev_status,
        "isStale": artifact.is_stale,
        "decisionSignature": rev_row.decision_signature if rev_row else None,
        "decisionReason": rev_row.decision_reason if rev_row else None,
    }


def unpublish_artifact(
    db: Session,
    principal: Principal,
    artifact: Artifact,
    reason: str,
) -> dict[str, Any]:
    """Withdraw a published artifact while preserving link & withdrawal reason (REV-01)."""
    require_permission(principal, "unpublish")
    if not reason.strip():
        raise ProblemError(
            422,
            "REASON_REQUIRED",
            "Withdrawal reason required",
            "Unpublishing requires a documented withdrawal reason.",
            "Provide a reason and retry.",
            trace_id=principal.trace_id,
        )
    artifact.unpublished_reason = reason.strip()
    artifact.is_stale = True
    artifact.stale_reason = f"Unpublished: {reason.strip()}"
    # NOTE: Prior decision_signature on Revision is intentionally NOT erased!
    db.flush()
    log_audit(
        db,
        principal,
        action="artifact.unpublish",
        target_type="artifact",
        target_id=artifact.artifact_id,
        prev_rev=artifact.current_rev,
        new_rev=artifact.current_rev,
        meta={"reason": reason.strip()},
    )
    return {
        "artifactId": artifact.artifact_id,
        "rev": artifact.current_rev,
        "status": artifact.status,
        "isStale": artifact.is_stale,
        "unpublishedReason": artifact.unpublished_reason,
    }


def build_impact_preview(
    db: Session,
    org_id: str,
    artifact_id: str,
    base_rev: int,
    new_rev: int,
) -> dict[str, Any]:
    """REV-03: Compare old/new revisions and compute dependency-ordered impact diff."""
    r_old = db.execute(
        select(Revision).where(
            Revision.org_id == org_id, Revision.artifact_id == artifact_id, Revision.rev == base_rev
        )
    ).scalar_one_or_none()
    r_new = db.execute(
        select(Revision).where(
            Revision.org_id == org_id, Revision.artifact_id == artifact_id, Revision.rev == new_rev
        )
    ).scalar_one_or_none()
    if r_old is None or r_new is None:
        raise ProblemError(
            404,
            "REVISION_NOT_FOUND",
            "Revision not found",
            f"Could not compare rev {base_rev} and rev {new_rev} for '{artifact_id}'.",
            "Specify existing revision numbers.",
        )

    old_feats = {f["featureId"]: f for f in r_old.snapshot.get("features", [])}
    new_feats = {f["featureId"]: f for f in r_new.snapshot.get("features", [])}
    changes: list[dict[str, Any]] = []
    for fid in sorted(set(old_feats.keys()) | set(new_feats.keys())):
        of = old_feats.get(fid)
        nf = new_feats.get(fid)
        if of != nf:
            changes.append({
                "featureId": fid,
                "changeType": "added" if of is None else ("removed" if nf is None else "modified"),
                "oldValue": of.get("parameters") if of else None,
                "newValue": nf.get("parameters") if nf else None,
                "reason": "Parameter or topology updated between revisions.",
                "consequence": "Downstream geometry, views (X33), and DXF contours (X32) require re-verification.",
            })

    old_vol = float(r_old.metrics.get("volumeMm3", 0.0))
    new_vol = float(r_new.metrics.get("volumeMm3", 0.0))

    # Find linked transfers referencing this artifact
    linked_transfers = db.execute(
        select(Transfer).where(
            Transfer.org_id == org_id, Transfer.source_artifact_id == artifact_id
        )
    ).scalars().all()

    return {
        "artifactId": artifact_id,
        "baseRev": base_rev,
        "newRev": new_rev,
        "oldVolumeMm3": round(old_vol, 3),
        "newVolumeMm3": round(new_vol, 3),
        "volumeDeltaMm3": round(new_vol - old_vol, 3),
        "changes": changes,
        "affectedOutputs": [
            {"routeId": t.route_id, "targetApp": t.target_app, "transferId": t.transfer_id, "status": "NEEDS_REVIEW"}
            for t in linked_transfers
        ],
        "allowedDecisions": ["accept_draft", "defer", "pin_previous"],
    }


def apply_impact_decision(
    db: Session,
    principal: Principal,
    artifact: Artifact,
    decision: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """REV-03: Apply impact review decision (accept_draft | defer | pin_previous)."""
    require_permission(principal, "edit")
    if decision not in ("accept_draft", "defer", "pin_previous"):
        raise ProblemError(
            422,
            "INVALID_DECISION",
            "Invalid impact decision",
            f"Decision '{decision}' is not supported.",
            "Choose accept_draft, defer, or pin_previous.",
            trace_id=principal.trace_id,
        )
    if decision == "pin_previous" and not (reason and reason.strip()):
        raise ProblemError(
            422,
            "REASON_REQUIRED",
            "Pin reason required",
            "Pinning to a previous revision requires an explicit reason.",
            "Provide a reason explaining why the previous revision is retained.",
            trace_id=principal.trace_id,
        )
    if decision == "accept_draft":
        artifact.is_stale = False
        artifact.stale_reason = None
    elif decision == "defer":
        artifact.is_stale = True
        artifact.stale_reason = reason or "Impact update deferred by user."
    elif decision == "pin_previous":
        artifact.is_stale = True
        artifact.stale_reason = f"Pinned to previous revision: {reason}"

    log_audit(
        db,
        principal,
        action=f"impact.{decision}",
        target_type="artifact",
        target_id=artifact.artifact_id,
        prev_rev=artifact.current_rev,
        new_rev=artifact.current_rev,
        meta={"reason": reason or ""},
    )
    db.flush()
    return {
        "artifactId": artifact.artifact_id,
        "decision": decision,
        "isStale": artifact.is_stale,
        "staleReason": artifact.stale_reason,
    }


def create_conflict(
    db: Session,
    org_id: str,
    artifact_id: str,
    base_rev: int,
    server_rev: int,
    base_snapshot: dict[str, Any],
    local_snapshot: dict[str, Any],
    server_snapshot: dict[str, Any],
) -> ConflictRecord:
    rec = ConflictRecord(
        conflict_id=f"cfl-{uuid.uuid4().hex[:10]}",
        org_id=org_id,
        artifact_id=artifact_id,
        base_rev=base_rev,
        server_rev=server_rev,
        base_snapshot=base_snapshot,
        local_snapshot=local_snapshot,
        server_snapshot=server_snapshot,
        status="open",
    )
    db.add(rec)
    db.flush()
    return rec


def _compute_and_validate_snapshot_metrics(
    snapshot: dict[str, Any],
    trace_id: str | None = None,
) -> tuple[dict[str, Any], str, bool]:
    """Compute and validate real OCCT metrics and geometry_hash for part snapshots before persist."""
    if not isinstance(snapshot, dict):
        raise ProblemError(
            422,
            "INVALID_SNAPSHOT",
            "Invalid snapshot payload",
            "Snapshot must be a JSON object.",
            "Submit a valid part or assembly snapshot.",
            trace_id=trace_id,
        )
    raw_features = snapshot.get("features")
    if isinstance(raw_features, list) and len(raw_features) > 0:
        from app.cad.rebuild_engine import Feature, rebuild_part

        feats = [Feature.from_dict(f) for f in raw_features]
        rep = rebuild_part(feats)
        if not rep.ok or rep.body is None or not rep.body.metrics_computed:
            raise ProblemError(
                422,
                "GEOMETRY_INVALID",
                "Geometry rebuild failed during conflict resolution",
                "Cannot finalize copy or merge because the resulting geometry is invalid or incomplete.",
                "Fix the conflicting feature parameters and retry.",
                trace_id=trace_id,
            )
        metrics = rep.body.to_metrics_dict()
        ghash = compute_geometry_hash(metrics, snapshot=snapshot)
        return metrics, ghash, bool(rep.release_blocked)

    # Assembly or empty draft snapshot: compute deterministic hash without failing on absent features
    metrics = {}
    ghash = hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:32]
    return metrics, ghash, False


def resolve_conflict(
    db: Session,
    principal: Principal,
    conflict: ConflictRecord,
    action: str,
    merged_snapshot: dict[str, Any] | None = None,
    note: str = "",
    *,
    if_match_rev: int | None = None,
    expected_snapshot_version: int | None = None,
) -> dict[str, Any]:
    """SYNC-13: Resolve 3-way conflict via save_copy or manual_merge. LWW is STRICTLY FORBIDDEN."""
    require_permission(principal, "edit")
    if action.lower() in ("lww", "last_write_wins", "overwrite", "force_local", "force_server"):
        raise ProblemError(
            422,
            "LWW_FORBIDDEN",
            "Last-write-wins resolution forbidden",
            "Model, BOM, and contour conflicts cannot be resolved automatically via last-write-wins.",
            "Choose 'save_copy' to fork a new artifact or 'manual_merge' with an explicit merged snapshot.",
            trace_id=principal.trace_id,
        )

    if conflict.status != "open":
        raise ProblemError(
            409,
            "CONFLICT_ALREADY_RESOLVED",
            "Conflict already resolved",
            f"Conflict '{conflict.conflict_id}' is already in status '{conflict.status}'.",
            "Refresh conflict list and start a fresh comparison if further edits are needed.",
            trace_id=principal.trace_id,
        )

    src = db.execute(
        select(Artifact).where(Artifact.org_id == principal.org_id, Artifact.artifact_id == conflict.artifact_id)
    ).scalar_one_or_none()
    if src is None:
        raise ProblemError(404, "ARTIFACT_NOT_FOUND", "Artifact not found", "Source artifact missing.", "Check ID.")

    if action == "save_copy":
        # R2-03: Compute & validate geometry metrics and hash BEFORE closing conflict or committing
        copy_metrics, copy_hash, copy_blocked = _compute_and_validate_snapshot_metrics(
            conflict.local_snapshot, trace_id=principal.trace_id
        )
        new_id = f"{src.artifact_id}_copy_{uuid.uuid4().hex[:6]}"
        copy_art = Artifact(
            artifact_id=new_id,
            org_id=principal.org_id,
            project_id=src.project_id,
            kind=src.kind,
            title=f"{src.title} (Copy)",
            article=src.article,
            material_code=src.material_code,
            current_rev=1,
            status="draft",
            derived_from=f"{src.artifact_id}@{conflict.base_rev}",
            owner_app=src.owner_app,
            snapshot_version=1,
        )
        db.add(copy_art)
        db.add(
            Revision(
                org_id=principal.org_id,
                artifact_id=new_id,
                rev=1,
                status="draft",
                snapshot=conflict.local_snapshot,
                metrics=copy_metrics,
                geometry_hash=copy_hash,
                author_id=principal.user_id,
                release_blocked=copy_blocked,
            )
        )
        conflict.status = "resolved_copy"
        conflict.resolution_artifact_id = new_id
        conflict.resolution_note = note or "Saved local draft as a separate copy."
        log_audit(
            db,
            principal,
            action="conflict.save_copy",
            target_type="artifact",
            target_id=new_id,
            new_rev=1,
            meta={"conflictId": conflict.conflict_id, "derivedFrom": copy_art.derived_from, "geometryHash": copy_hash},
        )
        db.flush()
        return {
            "conflictId": conflict.conflict_id,
            "status": conflict.status,
            "newArtifactId": new_id,
            "derivedFrom": copy_art.derived_from,
            "metrics": copy_metrics,
            "geometryHash": copy_hash,
        }

    if action == "manual_merge":
        if merged_snapshot is None:
            raise ProblemError(
                422,
                "MERGED_SNAPSHOT_REQUIRED",
                "Merged snapshot required",
                "Manual merge requires an explicit merged snapshot.",
                "Submit the resolved mergedSnapshot JSON.",
                trace_id=principal.trace_id,
            )
        cur_snap_ver = int(getattr(src, "snapshot_version", 1) or 1)
        # R2-02: Verify server revision AND precondition headers match conflict snapshot before merging
        if src.current_rev != conflict.server_rev:
            raise ProblemError(
                412,
                "CONFLICT_STALE",
                "Server revision changed since conflict was recorded",
                (
                    f"Conflict '{conflict.conflict_id}' was opened against server rev {conflict.server_rev}, "
                    f"but current server revision is {src.current_rev}."
                ),
                "Refresh and perform a fresh comparison against the latest server revision before merging.",
                trace_id=principal.trace_id,
                diagnostics={"conflictServerRev": conflict.server_rev, "currentRev": src.current_rev, "currentSnapshotVersion": cur_snap_ver},
            )
        if if_match_rev is not None and if_match_rev != src.current_rev:
            raise ProblemError(
                412,
                "PRECONDITION_FAILED",
                "If-Match revision does not match current server revision",
                f"Expected rev {if_match_rev}, but current server revision is {src.current_rev}.",
                "Reload the latest revision and re-run manual merge.",
                trace_id=principal.trace_id,
                diagnostics={"expectedRev": if_match_rev, "currentRev": src.current_rev},
            )
        if expected_snapshot_version is not None and expected_snapshot_version != cur_snap_ver:
            raise ProblemError(
                412,
                "PRECONDITION_FAILED",
                "Snapshot version does not match current server snapshot",
                f"Expected snapshotVersion {expected_snapshot_version}, but current is {cur_snap_ver}.",
                "Reload the latest snapshot and re-run manual merge.",
                trace_id=principal.trace_id,
                diagnostics={"expectedSnapshotVersion": expected_snapshot_version, "currentSnapshotVersion": cur_snap_ver},
            )

        # R2-02: Compute & validate merged geometry BEFORE committing revision via single authoritative path
        merge_metrics, merge_hash, merge_blocked = _compute_and_validate_snapshot_metrics(
            merged_snapshot, trace_id=principal.trace_id
        )
        rev_res = commit_revision_transaction(
            db,
            principal,
            src,
            merged_snapshot,
            metrics=merge_metrics,
            release_blocked=merge_blocked,
            geometry_hash=merge_hash,
            idempotency_key=f"merge-{conflict.conflict_id}",
        )
        conflict.status = "resolved_merge"
        conflict.resolution_artifact_id = src.artifact_id
        conflict.resolution_note = note or "Explicit manual merge committed."
        log_audit(
            db,
            principal,
            action="conflict.manual_merge",
            target_type="artifact",
            target_id=src.artifact_id,
            prev_rev=conflict.server_rev,
            new_rev=rev_res["rev"],
            meta={"conflictId": conflict.conflict_id, "geometryHash": merge_hash},
        )
        db.flush()
        return {
            "conflictId": conflict.conflict_id,
            "status": conflict.status,
            "artifactId": src.artifact_id,
            "rev": rev_res["rev"],
            "snapshotVersion": rev_res["snapshotVersion"],
            "metrics": merge_metrics,
            "geometryHash": merge_hash,
        }

    raise ProblemError(
        422,
        "INVALID_ACTION",
        "Invalid conflict resolution action",
        f"Action '{action}' is not valid.",
        "Use 'save_copy' or 'manual_merge'.",
        trace_id=principal.trace_id,
    )


def commit_revision_transaction(
    db: Session,
    principal: Principal,
    art: Artifact,
    snapshot: dict[str, Any],
    *,
    metrics: dict[str, Any] | None = None,
    release_blocked: bool = False,
    geometry_hash: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Single authoritative transaction creating a new revision (sync API & async worker).

    Caller is responsible for auth/permission check, expected_rev check, and db.commit().
    """
    prev_rev = art.current_rev
    new_rev = prev_rev + 1
    final_metrics = dict(metrics) if metrics is not None else {}

    art.current_rev = new_rev
    art.status = "draft"
    art.snapshot_version = int(getattr(art, "snapshot_version", 1) or 1) + 1

    # New revision ALWAYS invalidates prior contour confirmation (SLD-S03 / X32 / VER-01)
    if art.confirmed_contour_hash and geometry_hash != art.confirmed_contour_hash:
        art.is_stale = True
        art.stale_reason = (
            "Geometry changed in new revision; planar contour must be re-confirmed before OpenLaser release."
        )
        art.confirmed_contour_hash = None
        art.confirmed_contour_face_ref = None
        art.confirmed_contour_data = None
    elif art.confirmed_contour_hash:
        art.confirmed_contour_hash = None
        art.confirmed_contour_face_ref = None
        art.confirmed_contour_data = None
        art.is_stale = True
        art.stale_reason = "New revision created; re-confirm planar contour before OpenLaser release."

    rev_obj = Revision(
        org_id=principal.org_id,
        artifact_id=art.artifact_id,
        rev=new_rev,
        status="draft",
        snapshot=snapshot,
        metrics=final_metrics,
        geometry_hash=geometry_hash,
        author_id=principal.user_id,
        release_blocked=release_blocked,
    )
    db.add(rev_obj)
    db.add(
        OutboxEvent(
            event_id=f"obx-{uuid.uuid4().hex[:10]}",
            org_id=principal.org_id,
            topic="artifact.revision.created",
            operation_key=idempotency_key or f"auto-{uuid.uuid4().hex[:8]}",
            payload={"artifactId": art.artifact_id, "rev": new_rev, "geometryHash": geometry_hash},
            status="pending",
        )
    )
    log_audit(
        db,
        principal,
        action="artifact.revision.created",
        target_type="artifact",
        target_id=art.artifact_id,
        prev_rev=prev_rev,
        new_rev=new_rev,
        meta={"geometryHash": geometry_hash, "releaseBlocked": release_blocked},
    )
    db.flush()
    return {
        "artifactId": art.artifact_id,
        "rev": new_rev,
        "previousRev": prev_rev,
        "snapshotVersion": art.snapshot_version,
        "status": "draft",
        "metrics": final_metrics,
        "geometryHash": geometry_hash,
        "releaseBlocked": release_blocked,
    }
