"""Revision lifecycle (REV-01), impact review (REV-03), and 3-way conflict service (SYNC-13)."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import ColumnElement, CursorResult, Update, select, update
from sqlalchemy.orm import Session

from app.core.audit import log_audit
from app.core.errors import ProblemError
from app.core.security import Principal, require_permission
from app.db.models import Artifact, ConflictContext, ConflictRecord, OutboxEvent, Revision, Transfer
from app.services.publish_links import ensure_assembly_links_publishable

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
        # A face reference may arrive with evidence for mates: it describes the selection, not the part
        "parameters": {
            k: {n: x for n, x in v.items() if n != "evidence"} if isinstance(v, dict) else v
            for k, v in feat.get("parameters", {}).items()
        },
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
    """Enforce REV-01 lifecycle state machine with role guards and non-destructive signatures.

    Raises ConcurrentWriteError if the state it was decided on is gone. The caller owns the transaction and
    must roll it back on any error: a refused publication has already claimed the artifact row.
    """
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

    prev_status = artifact.status
    # From here on this request owns the artifact row: revision, status and content stay as they are until
    # the caller commits or rolls back, so the checks below and the decision refer to the same state.
    _claim_status_change(db, artifact, target_status)

    if target_status == "published":
        ensure_assembly_links_publishable(db, principal, artifact)

    rev_row = db.execute(
        select(Revision).where(
            Revision.artifact_id == artifact.artifact_id,
            Revision.rev == artifact.current_rev,
        ),
        execution_options={"populate_existing": True},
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
    *,
    expected_rev: int | None = None,
) -> dict[str, Any]:
    """Withdraw a published artifact while preserving link & withdrawal reason (REV-01).

    `expected_rev` is the revision the caller decided on; any other current revision is refused with 412.
    Raises ConcurrentWriteError (nothing written, caller rolls back) if the artifact got another revision,
    content, status or withdrawal reason meanwhile: the decision was not about that state.
    """
    require_permission(principal, "unpublish")
    # The write below only applies to the revision compared here, so it cannot change in between
    if expected_rev is not None and expected_rev != artifact.current_rev:
        raise ProblemError(
            412,
            "PRECONDITION_FAILED",
            "If-Match revision does not match current server revision",
            f"Expected rev {expected_rev}, but current server revision is {artifact.current_rev}. Nothing was written.",
            "Reload the latest revision, review it and repeat the withdrawal if it still applies.",
            trace_id=principal.trace_id,
            diagnostics={"expectedRev": expected_rev, "currentRev": artifact.current_rev},
        )
    if not reason.strip():
        raise ProblemError(
            422,
            "REASON_REQUIRED",
            "Withdrawal reason required",
            "Unpublishing requires a documented withdrawal reason.",
            "Provide a reason and retry.",
            trace_id=principal.trace_id,
        )
    # NOTE: Prior decision_signature on Revision is intentionally NOT erased!
    _write_flags_for_observed_snapshot(
        db,
        artifact,
        Artifact.status == artifact.status,
        Artifact.unpublished_reason == artifact.unpublished_reason,  # None compiles to IS NULL
        unpublished_reason=reason.strip(),
        is_stale=True,
        stale_reason=f"Unpublished: {reason.strip()}",
    )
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
    """REV-03: Apply impact review decision (accept_draft | defer | pin_previous).

    Raises ConcurrentWriteError (nothing written, caller rolls back) if the reviewed geometry was replaced:
    an old "accept" must not clear the stale flag that the new geometry has set.
    """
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
    stale_reason = None
    if decision == "defer":
        stale_reason = reason or "Impact update deferred by user."
    elif decision == "pin_previous":
        stale_reason = f"Pinned to previous revision: {reason}"
    _write_flags_for_observed_snapshot(
        db, artifact, is_stale=decision != "accept_draft", stale_reason=stale_reason
    )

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


def _updated_one(db: Session, stmt: Update) -> bool:
    """Run a compare-and-set UPDATE and tell whether this request won it."""
    res = db.execute(stmt.execution_options(synchronize_session=False))
    return isinstance(res, CursorResult) and res.rowcount == 1


def snapshot_version_of(artifact: Artifact) -> int:
    return int(getattr(artifact, "snapshot_version", 1) or 1)


class ConcurrentWriteError(Exception):
    """The artifact moved on between reading it and writing it. Caller must roll back."""


def claim_snapshot_write(db: Session, artifact: Artifact, *, new_revision: bool = False) -> tuple[int, int]:
    """Atomically move (current_rev, snapshot_version) forward from the values this request observed.

    Every write of a snapshot goes through here, so exactly one of several concurrent writers wins.
    Returns the new (rev, snapshot_version); raises ConcurrentWriteError for the losers.
    """
    rev, ver = artifact.current_rev, snapshot_version_of(artifact)
    new_rev = rev + 1 if new_revision else rev
    if not _updated_one(
        db,
        update(Artifact)
        .where(
            Artifact.artifact_id == artifact.artifact_id,
            Artifact.org_id == artifact.org_id,
            Artifact.current_rev == rev,
            Artifact.snapshot_version == ver,
        )
        .values(current_rev=new_rev, snapshot_version=ver + 1),
    ):
        raise ConcurrentWriteError(artifact.artifact_id)
    # Status and contour do not move the version. Without this the ORM would compare the caller's changes
    # with outdated values and skip some of them, e.g. leave a new revision `in_review`.
    db.refresh(artifact)
    return new_rev, ver + 1


def _claim_status_change(db: Session, artifact: Artifact, target_status: str) -> None:
    """Move the artifact to `target_status` only from the revision and status this request observed."""
    same_state = [
        Artifact.artifact_id == artifact.artifact_id,
        Artifact.org_id == artifact.org_id,
        Artifact.current_rev == artifact.current_rev,
        Artifact.status == artifact.status,
    ]
    if artifact.status != "draft":
        # A decision covers exact content: the document may have been returned, edited and submitted again.
        # A draft is submitted as it is at this moment, including an edit that has just been committed.
        same_state.append(Artifact.snapshot_version == snapshot_version_of(artifact))
    if not _updated_one(db, update(Artifact).where(*same_state).values(status=target_status)):
        raise ConcurrentWriteError(artifact.artifact_id)
    db.refresh(artifact)


def claim_contour_confirmation(
    db: Session, artifact: Artifact, *, geometry_hash: str, face_ref: str, data: dict[str, Any]
) -> None:
    """Confirm a contour only for the revision and snapshot version it was computed from.

    The snapshot itself does not change, so its version stays the same.
    Raises ConcurrentWriteError (nothing written, caller rolls back) if the geometry was replaced.
    """
    _write_flags_for_observed_snapshot(
        db,
        artifact,
        confirmed_contour_hash=geometry_hash,
        confirmed_contour_face_ref=face_ref,
        confirmed_contour_data=data,
        is_stale=False,
        stale_reason=None,
    )


def _write_flags_for_observed_snapshot(
    db: Session, artifact: Artifact, *also_unchanged: ColumnElement[bool], **values: Any
) -> None:
    """Write artifact fields only while the revision and snapshot version this request observed are current.

    `also_unchanged` adds conditions for a decision that depends on more than the geometry.
    """
    if not _updated_one(
        db,
        update(Artifact)
        .where(
            Artifact.artifact_id == artifact.artifact_id,
            Artifact.org_id == artifact.org_id,
            Artifact.current_rev == artifact.current_rev,
            Artifact.snapshot_version == snapshot_version_of(artifact),
            *also_unchanged,
        )
        .values(**values),
    ):
        raise ConcurrentWriteError(artifact.artifact_id)
    db.refresh(artifact)


def concurrent_write_problem(principal: Principal, artifact_id: str) -> ProblemError:
    return ProblemError(
        409,
        "CONCURRENT_WRITE",
        "Document was changed by another request",
        f"'{artifact_id}' was changed while this request was being processed. Nothing was written.",
        "Reload the latest state, review it and repeat the operation.",
        trace_id=principal.trace_id,
    )


def create_conflict(
    db: Session,
    org_id: str,
    artifact: Artifact,
    *,
    author_id: str,
    base_rev: int,
    base_snapshot_version: int | None,
    base_snapshot: dict[str, Any],
    local_snapshot: dict[str, Any],
    server_snapshot: dict[str, Any],
) -> ConflictRecord:
    """Record a rejected edit together with its author, project and the compared server version.

    Repeating the same rejected edit against the same server state returns the open record.
    """
    server_rev, server_ver = artifact.current_rev, snapshot_version_of(artifact)
    same = db.execute(
        select(ConflictRecord)
        .join(ConflictContext, ConflictContext.conflict_id == ConflictRecord.conflict_id)
        .where(
            ConflictRecord.org_id == org_id,
            ConflictRecord.artifact_id == artifact.artifact_id,
            ConflictRecord.status == "open",
            ConflictRecord.base_rev == base_rev,
            ConflictRecord.server_rev == server_rev,
            ConflictContext.author_id == author_id,
            ConflictContext.server_snapshot_version == server_ver,
        )
    ).scalars().all()
    for existing in same:
        if existing.local_snapshot == local_snapshot:
            return existing

    rec = ConflictRecord(
        conflict_id=f"cfl-{uuid.uuid4().hex[:10]}",
        org_id=org_id,
        artifact_id=artifact.artifact_id,
        base_rev=base_rev,
        server_rev=server_rev,
        base_snapshot=base_snapshot,
        local_snapshot=local_snapshot,
        server_snapshot=server_snapshot,
        status="open",
    )
    db.add(rec)
    db.flush()
    db.add(
        ConflictContext(
            conflict_id=rec.conflict_id,
            org_id=org_id,
            project_id=artifact.project_id,
            author_id=author_id,
            base_snapshot_version=base_snapshot_version,
            server_snapshot_version=server_ver,
        )
    )
    db.flush()
    return rec


def conflict_visible_to(principal: Principal, context: ConflictContext | None) -> bool:
    """A conflict holds an unpublished draft: it needs current draft access AND authorship.

    Records without a context (rc3 and earlier) have an unknown author, so only an
    organization administrator may open them.
    """
    if not principal.has_perm("read_draft"):
        return False
    if context is None:
        return principal.has_perm("admin_members")
    return context.org_id == principal.org_id and context.author_id == principal.user_id


def _comparison_is_current(
    conflict: ConflictRecord, context: ConflictContext | None, artifact: Artifact
) -> bool:
    return (
        context is not None
        and conflict.server_rev == artifact.current_rev
        and context.server_snapshot_version == snapshot_version_of(artifact)
    )


def serialize_conflict(
    conflict: ConflictRecord, context: ConflictContext | None, artifact: Artifact
) -> dict[str, Any]:
    return {
        "conflictId": conflict.conflict_id,
        "artifactId": conflict.artifact_id,
        "artifactTitle": artifact.title,
        "projectId": context.project_id if context else artifact.project_id,
        "authorId": context.author_id if context else None,
        "baseRev": conflict.base_rev,
        "baseSnapshotVersion": context.base_snapshot_version if context else None,
        "serverRev": conflict.server_rev,
        "serverSnapshotVersion": context.server_snapshot_version if context else None,
        "currentRev": artifact.current_rev,
        "currentSnapshotVersion": snapshot_version_of(artifact),
        "comparisonStale": conflict.status == "open" and not _comparison_is_current(conflict, context, artifact),
        "baseSnapshot": conflict.base_snapshot,
        "localSnapshot": conflict.local_snapshot,
        "serverSnapshot": conflict.server_snapshot,
        "status": conflict.status,
        "resolutionArtifactId": conflict.resolution_artifact_id,
        "resolutionNote": conflict.resolution_note,
    }


def list_visible_conflicts(db: Session, principal: Principal) -> list[dict[str, Any]]:
    if not principal.has_perm("read_draft"):
        return []
    rows = db.execute(
        select(ConflictRecord, ConflictContext, Artifact)
        .join(Artifact, Artifact.artifact_id == ConflictRecord.artifact_id)
        .outerjoin(ConflictContext, ConflictContext.conflict_id == ConflictRecord.conflict_id)
        .where(ConflictRecord.org_id == principal.org_id, Artifact.org_id == principal.org_id)
        .order_by(ConflictRecord.created_at, ConflictRecord.conflict_id)
    ).all()
    return [serialize_conflict(c, ctx, art) for c, ctx, art in rows if conflict_visible_to(principal, ctx)]


def _conflict_not_found_problem(principal: Principal, conflict_id: str) -> ProblemError:
    return ProblemError(
        404,
        "CONFLICT_NOT_FOUND",
        "Conflict not found",
        f"'{conflict_id}' not found.",
        "Check the conflict ID and the signed-in user.",
        trace_id=principal.trace_id,
    )


def load_conflict_for_edit(
    db: Session, principal: Principal, conflict_id: str
) -> tuple[ConflictRecord, ConflictContext | None, Artifact]:
    """Load a conflict the caller may act on. Someone else's conflict looks like a missing one."""
    require_permission(principal, "edit")
    row = db.execute(
        select(ConflictRecord, ConflictContext, Artifact)
        .join(Artifact, Artifact.artifact_id == ConflictRecord.artifact_id)
        .outerjoin(ConflictContext, ConflictContext.conflict_id == ConflictRecord.conflict_id)
        .where(
            ConflictRecord.org_id == principal.org_id,
            Artifact.org_id == principal.org_id,
            ConflictRecord.conflict_id == conflict_id,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None or not conflict_visible_to(principal, row[1]):
        raise _conflict_not_found_problem(principal, conflict_id)
    return row[0], row[1], row[2]


def _already_resolved_problem(principal: Principal, conflict: ConflictRecord) -> ProblemError:
    return ProblemError(
        409,
        "CONFLICT_ALREADY_RESOLVED",
        "Conflict already resolved",
        f"Conflict '{conflict.conflict_id}' is already in status '{conflict.status}'.",
        "Refresh conflict list and start a fresh comparison if further edits are needed.",
        trace_id=principal.trace_id,
        diagnostics={
            "conflictId": conflict.conflict_id,
            "status": conflict.status,
            "resolutionArtifactId": conflict.resolution_artifact_id,
        },
    )


def _claim_conflict(db: Session, conflict: ConflictRecord, new_status: str) -> bool:
    """Close an open conflict exactly once, even when several requests race for it."""
    if not _updated_one(
        db,
        update(ConflictRecord)
        .where(ConflictRecord.conflict_id == conflict.conflict_id, ConflictRecord.status == "open")
        .values(status=new_status),
    ):
        db.rollback()
        db.refresh(conflict)
        return False
    conflict.status = new_status
    return True


def refresh_conflict(
    db: Session,
    principal: Principal,
    conflict: ConflictRecord,
    artifact: Artifact,
) -> dict[str, Any]:
    """Compare the preserved local edit with the latest server state. Local and base stay untouched."""
    if conflict.status != "open":
        raise _already_resolved_problem(principal, conflict)
    rev_row = db.execute(
        select(Revision).where(
            Revision.artifact_id == artifact.artifact_id, Revision.rev == artifact.current_rev
        )
    ).scalar_one()
    if not _updated_one(
        db,
        update(ConflictRecord)
        .where(ConflictRecord.conflict_id == conflict.conflict_id, ConflictRecord.status == "open")
        .values(server_rev=artifact.current_rev, server_snapshot=rev_row.snapshot),
    ):
        db.rollback()
        db.refresh(conflict)
        raise _already_resolved_problem(principal, conflict)
    db.refresh(conflict)
    # The UPDATE above serializes parallel refreshes. Re-read the context: comparing with a copy loaded
    # earlier could skip its UPDATE and leave an older snapshot under a newer version label.
    context = db.get(ConflictContext, conflict.conflict_id, populate_existing=True)
    if context is not None and context.author_id != principal.user_id:
        db.rollback()  # another administrator adopted this rc3 record a moment ago
        raise _conflict_not_found_problem(principal, conflict.conflict_id)
    if context is None:
        # Record from rc3 or earlier (author unknown): the administrator who starts the comparison
        # adopts it, and the audit entry says so.
        context = ConflictContext(
            conflict_id=conflict.conflict_id,
            org_id=principal.org_id,
            project_id=artifact.project_id,
            author_id=principal.user_id,
            base_snapshot_version=None,
            server_snapshot_version=snapshot_version_of(artifact),
        )
        db.add(context)
        meta = {"conflictId": conflict.conflict_id, "adopted": True}
    else:
        context.server_snapshot_version = snapshot_version_of(artifact)
        meta = {"conflictId": conflict.conflict_id}
    log_audit(
        db,
        principal,
        action="conflict.refresh",
        target_type="artifact",
        target_id=artifact.artifact_id,
        prev_rev=artifact.current_rev,
        new_rev=artifact.current_rev,
        meta=meta,
    )
    db.flush()
    return serialize_conflict(conflict, context, artifact)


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

        try:
            rep = rebuild_part([Feature.from_dict(f) for f in raw_features])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProblemError(
                422,
                "INVALID_SNAPSHOT",
                "Invalid snapshot payload",
                f"Feature list cannot be read: {type(exc).__name__}: {exc}",
                "Submit a valid part or assembly snapshot.",
                trace_id=trace_id,
            ) from exc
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
    context: ConflictContext | None,
    src: Artifact,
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
        raise _already_resolved_problem(principal, conflict)

    if action == "save_copy":
        # R2-03: Compute & validate geometry metrics and hash BEFORE closing conflict or committing
        copy_metrics, copy_hash, copy_blocked = _compute_and_validate_snapshot_metrics(
            conflict.local_snapshot, trace_id=principal.trace_id
        )
        if not _claim_conflict(db, conflict, "resolved_copy"):
            raise _already_resolved_problem(principal, conflict)
        # Keep the generated ID within the 64-character key even for copies of copies
        new_id = f"{src.artifact_id[:50]}_copy_{uuid.uuid4().hex[:8]}"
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
        cur_snap_ver = snapshot_version_of(src)
        # The merge is only valid for the exact server state (revision AND snapshot version) that was compared
        if not _comparison_is_current(conflict, context, src):
            raise ProblemError(
                412,
                "CONFLICT_STALE",
                "Server state changed since it was compared",
                (
                    f"Conflict '{conflict.conflict_id}' was compared with server rev {conflict.server_rev}"
                    f"/snap={context.server_snapshot_version if context else 'unknown'}, "
                    f"but the server is now at rev {src.current_rev}/snap={cur_snap_ver}."
                ),
                "Refresh and perform a fresh comparison against the latest server revision before merging.",
                trace_id=principal.trace_id,
                diagnostics={
                    "conflictId": conflict.conflict_id,
                    "conflictServerRev": conflict.server_rev,
                    "conflictServerSnapshotVersion": context.server_snapshot_version if context else None,
                    "currentRev": src.current_rev,
                    "currentSnapshotVersion": cur_snap_ver,
                },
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
        if not _claim_conflict(db, conflict, "resolved_merge"):
            raise _already_resolved_problem(principal, conflict)
        # A concurrent writer makes this raise ConcurrentWriteError; the rollback reopens the conflict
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
    Raises ConcurrentWriteError (nothing written, caller rolls back) if another writer got there first.
    """
    prev_rev = art.current_rev
    final_metrics = dict(metrics) if metrics is not None else {}
    new_rev, _new_ver = claim_snapshot_write(db, art, new_revision=True)
    art.status = "draft"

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
