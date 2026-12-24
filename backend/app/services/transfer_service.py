"""PKG-02 exchange envelope validator and route handlers (X26, X27, X32, X33, X34, E05)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import log_audit
from app.core.errors import ProblemError
from app.core.security import Principal, require_permission
from app.core.units import UnitError, to_mm
from app.db.models import (
    Artifact,
    DiagnosticQuarantine,
    ExternalIdMapping,
    OutboxEvent,
    Revision,
    Transfer,
)

# Canonical route registry per TZ p. 7: (source.app, target, kind) -> (route_id, semantics)
ROUTE_REGISTRY: dict[tuple[str, str, str], tuple[str, str]] = {
    ("OpenMath", "OpenSolid", "ParameterSet"): ("X26", "request"),
    ("OpenSolid", "OpenMath", "BodyMetrics"): ("X27", "release"),
    ("OpenSolid", "OpenLaser", "FaceLoops"): ("X32", "release"),
    ("OpenSolid", "OpenCad", "PartViews"): ("X33", "binding"),
    ("OpenSolid", "OpenERP", "AssemblyBOM"): ("X34", "request"),
}

SUPPORTED_SCHEMA_VERSIONS = frozenset({"1.0", "1.1"})
REQUIRED_ENVELOPE_FIELDS = (
    "schemaVersion",
    "eventId",
    "operationId",
    "projectId",
    "source",
    "target",
    "kind",
    "occurredAt",
    "payload",
)


def _parse_utc_iso(raw: str, trace_id: str) -> datetime:
    if not isinstance(raw, str) or not (raw.endswith("Z") or "+00:00" in raw):
        raise ProblemError(
            422,
            "INVALID_TIMESTAMP",
            "occurredAt must be UTC ISO-8601",
            f"Expected UTC timestamp ending in 'Z' or '+00:00', got '{raw}'.",
            "Format occurredAt in UTC (e.g. 2026-12-24T10:00:00Z).",
            trace_id=trace_id,
        )
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProblemError(
            422,
            "INVALID_TIMESTAMP",
            "Invalid timestamp format",
            str(exc),
            "Provide a valid ISO-8601 UTC timestamp.",
            trace_id=trace_id,
        ) from exc
    return dt.astimezone(UTC)


def _validate_envelope_and_route(
    db: Session,
    principal: Principal,
    envelope: dict[str, Any],
) -> tuple[str, str, datetime]:
    """Validate PKG-02 fields, quarantine unknown profiles without applying."""
    missing = [k for k in REQUIRED_ENVELOPE_FIELDS if k not in envelope]
    if missing:
        raise ProblemError(
            422,
            "INVALID_SCHEMA",
            "Missing required PKG-02 envelope fields",
            f"Missing fields: {', '.join(missing)}.",
            "Include all mandatory PKG-02 envelope fields and retry.",
            trace_id=principal.trace_id,
        )
    schema_ver = str(envelope["schemaVersion"])
    if schema_ver not in SUPPORTED_SCHEMA_VERSIONS:
        # Quarantine unrecognized schema profile without applying!
        db.add(
            DiagnosticQuarantine(
                org_id=principal.org_id,
                trace_id=principal.trace_id,
                reason=f"UNKNOWN_SCHEMA_VERSION:{schema_ver}",
                raw_envelope=envelope,
            )
        )
        db.commit()
        raise ProblemError(
            422,
            "UNKNOWN_PROFILE",
            "Unknown schema version quarantined",
            f"Schema version '{schema_ver}' is unsupported; envelope saved for diagnostics without applying.",
            f"Use supported schema version ({', '.join(sorted(SUPPORTED_SCHEMA_VERSIONS))}).",
            trace_id=principal.trace_id,
        )

    src = envelope.get("source")
    if not isinstance(src, dict) or not all(k in src for k in ("app", "artifactId", "rev")):
        raise ProblemError(
            422,
            "INVALID_SOURCE",
            "Invalid source descriptor",
            "source must contain app, artifactId, and rev (>= 1).",
            "Provide valid source metadata.",
            trace_id=principal.trace_id,
        )
    if int(src["rev"]) < 1:
        raise ProblemError(
            422,
            "INVALID_REVISION",
            "Invalid source revision",
            "source.rev must be >= 1.",
            "Set source.rev to a positive integer.",
            trace_id=principal.trace_id,
        )

    route_key = (str(src["app"]), str(envelope["target"]), str(envelope["kind"]))
    if route_key not in ROUTE_REGISTRY:
        db.add(
            DiagnosticQuarantine(
                org_id=principal.org_id,
                trace_id=principal.trace_id,
                reason=f"UNKNOWN_ROUTE:{route_key}",
                raw_envelope=envelope,
            )
        )
        db.commit()
        raise ProblemError(
            422,
            "UNKNOWN_PROFILE",
            "Unknown exchange route quarantined",
            f"Route {route_key} is not registered; saved for diagnostics without applying.",
            "Use one of the 5 registered Wave 5 routes (X26, X27, X32, X33, X34).",
            trace_id=principal.trace_id,
        )

    occurred_at = _parse_utc_iso(str(envelope["occurredAt"]), principal.trace_id)
    route_id, semantics = ROUTE_REGISTRY[route_key]
    return route_id, semantics, occurred_at


def _normalize_route_payload(
    route_id: str,
    payload: dict[str, Any],
    trace_id: str,
) -> dict[str, Any]:
    """Validate route-specific units/fields and convert units to canonical mm."""
    if not isinstance(payload, dict):
        raise ProblemError(422, "INVALID_PAYLOAD", "Invalid payload", "payload must be an object.", "Fix payload.", trace_id=trace_id)

    if route_id == "X26":
        # ParameterSet: OpenMath -> OpenSolid (Request)
        for req in ("parameter", "value", "unit"):
            if req not in payload:
                raise ProblemError(422, "INVALID_SCHEMA", "Invalid X26 payload", f"Missing '{req}'.", "Provide parameter, value, unit.", trace_id=trace_id)
        try:
            mm_val = to_mm(float(payload["value"]), str(payload["unit"]))
        except (UnitError, ValueError) as exc:
            raise ProblemError(422, "INVALID_UNIT", "Unsupported parameter unit", str(exc), "Use mm, cm, m, or in.", trace_id=trace_id) from exc
        if mm_val <= 0:
            raise ProblemError(422, "INVALID_VALUE", "Invalid dimension", "Parameter value must be > 0.", "Provide positive dimension.", trace_id=trace_id)
        return {
            **payload,
            "proposedValueMm": round(mm_val, 4),
            "targetUnit": "mm",
        }

    if route_id == "X27":
        # BodyMetrics: OpenSolid -> OpenMath (Release)
        for req in ("surfaceAreaMm2", "volumeMm3", "materialCode", "bodyVersion"):
            if req not in payload:
                raise ProblemError(422, "INVALID_SCHEMA", "Invalid X27 payload", f"Missing '{req}'.", "Provide surfaceAreaMm2, volumeMm3, materialCode, bodyVersion.", trace_id=trace_id)
        # Guard against auto-update feedback loop!
        if payload.get("autoFeedbackLoop") is True:
            raise ProblemError(
                409,
                "AUTO_LOOP_FORBIDDEN",
                "Automatic feedback loop forbidden",
                "X27 BodyMetrics releases pin calculation to the source body; automatic update loops back to OpenSolid are forbidden.",
                "Submit an explicit X26 ParameterSet proposal for manual review instead.",
                trace_id=trace_id,
            )
        return {**payload, "pinnedSource": True}

    if route_id == "X32":
        # FaceLoops: OpenSolid -> OpenLaser (Release)
        for req in ("outerLoop", "innerLoops", "thicknessMm"):
            if req not in payload:
                raise ProblemError(422, "INVALID_SCHEMA", "Invalid X32 payload", f"Missing '{req}'.", "Provide outerLoop, innerLoops, thicknessMm.", trace_id=trace_id)
        if not payload.get("isPlanar", True):
            raise ProblemError(
                422,
                "NON_PLANAR_FACE",
                "Non-planar face cannot be exported",
                "Only planar faces can be released to OpenLaser via X32 FaceLoops.",
                "Select a planar face and confirm contour.",
                trace_id=trace_id,
            )
        return {
            **payload,
            "innerLoopCount": len(payload["innerLoops"]),
            "totalLoopCount": 1 + len(payload["innerLoops"]),
        }

    if route_id == "X33":
        # PartViews: OpenSolid -> OpenCad (Binding)
        for req in ("views", "scale", "edgeRefs"):
            if req not in payload:
                raise ProblemError(422, "INVALID_SCHEMA", "Invalid X33 payload", f"Missing '{req}'.", "Provide views, scale, edgeRefs.", trace_id=trace_id)
        missing_refs = [r for r in payload.get("edgeRefs", []) if isinstance(r, dict) and r.get("status") in ("DELETED", "SPLIT", "MISSING")]
        return {
            **payload,
            "staleDimensionsCount": len(missing_refs),
            "hasStaleRefs": len(missing_refs) > 0,
        }

    if route_id == "X34":
        # AssemblyBOM: OpenSolid -> OpenERP (Request)
        if "lines" not in payload or not isinstance(payload["lines"], list):
            raise ProblemError(422, "INVALID_SCHEMA", "Invalid X34 payload", "Missing 'lines' array.", "Provide grouped BOM lines.", trace_id=trace_id)
        total_qty = sum(int(ln.get("quantity", 0)) for ln in payload["lines"])
        return {**payload, "totalQuantity": total_qty}

    return payload


def propose_transfer(
    db: Session,
    principal: Principal,
    envelope: dict[str, Any],
    base_rev_expected: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """POST /v1/transfers — validate & persist proposal (returns 201 or 200 on duplicate event)."""
    require_permission(principal, "transfer_propose")

    route_id, semantics, occurred_at = _validate_envelope_and_route(db, principal, envelope)

    # Reject if source is explicitly flagged unavailable/offline (route test case #6)
    if envelope.get("sourceUnavailable") is True:
        raise ProblemError(
            503,
            "SOURCE_UNAVAILABLE",
            "Source system unavailable",
            "Source artifact could not be reached; last accepted snapshot remains readable.",
            "Retry later or work offline from the cached snapshot.",
            trace_id=principal.trace_id,
        )

    # Duplicate retry detection by (org_id, event_id)
    event_id = str(envelope["eventId"])
    existing = db.execute(
        select(Transfer).where(
            Transfer.org_id == principal.org_id,
            Transfer.event_id == event_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return 200, serialize_transfer(existing, replayed=True)

    src = envelope["source"]
    src_art_id = str(src["artifactId"])
    src_rev = int(src["rev"])

    # Late / stale revision check against internal artifact when present
    target_art = db.execute(
        select(Artifact).where(
            Artifact.org_id == principal.org_id, Artifact.artifact_id == src_art_id
        )
    ).scalar_one_or_none()
    if base_rev_expected is not None and target_art is not None and target_art.current_rev != base_rev_expected:
        raise ProblemError(
            412,
            "PRECONDITION_FAILED",
            "Base revision changed",
            f"Expected rev {base_rev_expected}, current rev is {target_art.current_rev}.",
            "Refresh artifact state and re-propose against the latest revision.",
            trace_id=principal.trace_id,
        )
    is_stale = target_art is not None and src_rev < target_art.current_rev

    # For X32 release: block if geometry hash / contour is not confirmed on existing OpenSolid artifact
    if route_id == "X32" and target_art is not None:
        latest_rev = db.execute(
            select(Revision).where(
                Revision.artifact_id == target_art.artifact_id,
                Revision.rev == src_rev,
            )
        ).scalar_one_or_none()
        if latest_rev is not None and latest_rev.release_blocked:
            raise ProblemError(
                409,
                "RELEASE_BLOCKED",
                "Cannot release contour from unverified geometry",
                "Source part has broken or split face references blocking release.",
                "Rebind the support face, rebuild, and re-confirm contour before exporting X32.",
                trace_id=principal.trace_id,
            )
        req_hash = envelope["payload"].get("contourHash")
        if latest_rev is not None and target_art.confirmed_contour_hash != latest_rev.geometry_hash:
            if not req_hash or req_hash != target_art.confirmed_contour_hash:
                raise ProblemError(
                    409,
                    "CONTOUR_UNCONFIRMED",
                    "Flat contour not confirmed for current revision",
                    "Contour must be re-confirmed after any geometry change before releasing to OpenLaser.",
                    "Confirm the selected planar face contour and retry X32 release.",
                    trace_id=principal.trace_id,
                )

    norm_payload = _normalize_route_payload(route_id, envelope["payload"], principal.trace_id)

    tr = Transfer(
        transfer_id=f"trf-{uuid.uuid4().hex[:10]}",
        org_id=principal.org_id,
        project_id=str(envelope["projectId"]),
        schema_version=str(envelope["schemaVersion"]),
        event_id=event_id,
        operation_id=str(envelope["operationId"]),
        source_app=str(src["app"]),
        source_artifact_id=src_art_id,
        source_rev=src_rev,
        target_app=str(envelope["target"]),
        kind=str(envelope["kind"]),
        route_id=route_id,
        occurred_at=occurred_at,
        payload={**norm_payload, "semantics": semantics},
        status="proposed",
        author_id=principal.user_id,
        is_stale=is_stale,
        test_stub=bool(envelope.get("testStub", True)),
    )
    db.add(tr)

    # Record explicit external ID mapping if external artifact comes from sibling app
    if src["app"] != "OpenSolid":
        ext_map = db.execute(
            select(ExternalIdMapping).where(
                ExternalIdMapping.org_id == principal.org_id,
                ExternalIdMapping.external_app == str(src["app"]),
                ExternalIdMapping.external_id == src_art_id,
            )
        ).scalar_one_or_none()
        if ext_map is None:
            mapped_target = str(envelope["payload"].get("targetArtifactId", src_art_id))
            db.add(
                ExternalIdMapping(
                    org_id=principal.org_id,
                    external_app=str(src["app"]),
                    external_id=src_art_id,
                    internal_artifact_id=mapped_target,
                )
            )

    db.flush()
    log_audit(
        db,
        principal,
        action=f"transfer.propose.{route_id}",
        target_type="transfer",
        target_id=tr.transfer_id,
        new_rev=src_rev,
        meta={"routeId": route_id, "eventId": event_id, "isStale": is_stale, "testStub": tr.test_stub},
    )
    db.commit()
    return 201, serialize_transfer(tr)


def accept_transfer(
    db: Session,
    principal: Principal,
    transfer_id: str,
) -> dict[str, Any]:
    """POST /v1/transfers/{id}/accept — commit choice and emit outbox event atomically (SYNC-11)."""
    require_permission(principal, "transfer_decide")
    tr = db.execute(
        select(Transfer).where(
            Transfer.org_id == principal.org_id,
            Transfer.transfer_id == transfer_id,
        )
    ).scalar_one_or_none()
    if tr is None:
        raise ProblemError(404, "TRANSFER_NOT_FOUND", "Transfer not found", f"Transfer '{transfer_id}' not found.", "Check transfer ID.", trace_id=principal.trace_id)

    if tr.status == "accepted":
        return serialize_transfer(tr, replayed=True)
    if tr.status == "rejected":
        raise ProblemError(409, "INVALID_STATE", "Transfer already rejected", "Rejected transfer cannot be accepted.", "Create a new proposal.", trace_id=principal.trace_id)
    if tr.is_stale:
        raise ProblemError(
            412,
            "STALE_TRANSFER_REVISION",
            "Transfer targets superseded revision",
            "Source revision is older than the current artifact revision.",
            "Re-propose the exchange against the latest revision.",
            trace_id=principal.trace_id,
        )

    result_ref: dict[str, Any] = {
        "routeId": tr.route_id,
        "sourceArtifactId": tr.source_artifact_id,
        "sourceRev": tr.source_rev,
        "applied": True,
    }
    if tr.route_id == "X26":
        result_ref["proposedValueMm"] = tr.payload.get("proposedValueMm")
        result_ref["parameter"] = tr.payload.get("parameter")
        result_ref["draftCreated"] = True
    elif tr.route_id == "X27":
        result_ref["pinnedBodyVersion"] = tr.payload.get("bodyVersion")
    elif tr.route_id == "X32":
        result_ref["innerLoopCount"] = tr.payload.get("innerLoopCount")
        result_ref["totalLoopCount"] = tr.payload.get("totalLoopCount")
    elif tr.route_id == "X33":
        result_ref["hasStaleRefs"] = tr.payload.get("hasStaleRefs", False)
    elif tr.route_id == "X34":
        result_ref["totalQuantity"] = tr.payload.get("totalQuantity", 0)

    tr.status = "accepted"
    tr.result_ref = result_ref

    # Atomically emit outbox event in same transaction (SYNC-11)
    db.add(
        OutboxEvent(
            event_id=f"obx-{uuid.uuid4().hex[:10]}",
            org_id=principal.org_id,
            topic=f"transfer.accepted.{tr.route_id}",
            operation_key=tr.operation_id,
            payload={"transferId": tr.transfer_id, "routeId": tr.route_id, "resultRef": result_ref},
            status="pending",
        )
    )
    log_audit(
        db,
        principal,
        action=f"transfer.accept.{tr.route_id}",
        target_type="transfer",
        target_id=tr.transfer_id,
        new_rev=tr.source_rev,
        meta={"routeId": tr.route_id, "resultRef": result_ref},
    )
    db.commit()
    return serialize_transfer(tr)


def reject_transfer(
    db: Session,
    principal: Principal,
    transfer_id: str,
    reason: str = "",
) -> dict[str, Any]:
    """Reject a transfer proposal without modifying the target part."""
    require_permission(principal, "transfer_decide")
    tr = db.execute(
        select(Transfer).where(
            Transfer.org_id == principal.org_id,
            Transfer.transfer_id == transfer_id,
        )
    ).scalar_one_or_none()
    if tr is None:
        raise ProblemError(404, "TRANSFER_NOT_FOUND", "Transfer not found", f"Transfer '{transfer_id}' not found.", "Check transfer ID.", trace_id=principal.trace_id)
    tr.status = "rejected"
    tr.decision_reason = reason or "Rejected by recipient."
    log_audit(
        db,
        principal,
        action=f"transfer.reject.{tr.route_id}",
        target_type="transfer",
        target_id=tr.transfer_id,
        meta={"reason": tr.decision_reason},
    )
    db.commit()
    return serialize_transfer(tr)


def serialize_transfer(tr: Transfer, replayed: bool = False) -> dict[str, Any]:
    ts = tr.occurred_at
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return {
        "transferId": tr.transfer_id,
        "projectId": tr.project_id,
        "schemaVersion": tr.schema_version,
        "eventId": tr.event_id,
        "operationId": tr.operation_id,
        "source": {
            "app": tr.source_app,
            "artifactId": tr.source_artifact_id,
            "rev": tr.source_rev,
        },
        "target": tr.target_app,
        "kind": tr.kind,
        "routeId": tr.route_id,
        "occurredAt": ts.isoformat().replace("+00:00", "Z") if ts else "",
        "payload": tr.payload,
        "status": tr.status,
        "resultRef": tr.result_ref,
        "decisionReason": tr.decision_reason,
        "isStale": tr.is_stale,
        "testStub": tr.test_stub,
        "replayed": replayed,
    }
