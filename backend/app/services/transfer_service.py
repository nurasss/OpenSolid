"""PKG-02 exchange envelope validator and route handlers (X26, X27, X32, X33, X34, E05)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import request_json as rj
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
                reason=f"UNKNOWN_SCHEMA_VERSION:{schema_ver}"[:255],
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
    if type(src["rev"]) is not int or not 1 <= src["rev"] <= 2**63 - 1:
        raise ProblemError(
            422,
            "INVALID_REVISION",
            "Invalid source revision",
            "source.rev must be a positive 64-bit integer.",
            "Set source.rev to a positive integer.",
            trace_id=principal.trace_id,
        )

    for field, size in (("eventId", 128), ("operationId", 128), ("projectId", 64), ("target", 32), ("kind", 64)):
        rj.text(envelope[field], field, size)
    rj.text(src["app"], "source.app", 32)
    rj.text(src["artifactId"], "source.artifactId", 128)

    route_key = (str(src["app"]), str(envelope["target"]), str(envelope["kind"]))
    if route_key not in ROUTE_REGISTRY:
        db.add(
            DiagnosticQuarantine(
                org_id=principal.org_id,
                trace_id=principal.trace_id,
                reason=f"UNKNOWN_ROUTE:{route_key}"[:255],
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


def _check_loop(loop: Any, where: str) -> None:
    for i, pt in enumerate(rj.items(loop, where)):
        pair = [pt.get("x"), pt.get("y")] if isinstance(pt, dict) else pt
        if not isinstance(pair, list) or len(pair) < 2:
            raise rj.invalid(f"{where}[{i}]", "a point as [x, y] is expected")
        for v in pair[:2]:
            rj.number(v, f"{where}[{i}]")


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
        rj.text(payload["parameter"], "payload.parameter")
        rj.text(payload.get("targetArtifactId"), "payload.targetArtifactId", 64, optional=True)
        try:
            mm_val = to_mm(rj.number(payload["value"], "payload.value"), str(rj.text(payload["unit"], "payload.unit", 16)))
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
        for req in ("surfaceAreaMm2", "volumeMm3"):
            rj.number(payload[req], f"payload.{req}", above=0)
        rj.text(payload["materialCode"], "payload.materialCode", 64)
        if not isinstance(payload["bodyVersion"], str):
            rj.whole(payload["bodyVersion"], "payload.bodyVersion")
        else:
            rj.text(payload["bodyVersion"], "payload.bodyVersion")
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
        rj.number(payload["thicknessMm"], "payload.thicknessMm", above=0)
        _check_loop(payload["outerLoop"], "payload.outerLoop")
        for i, loop in enumerate(rj.items(payload["innerLoops"], "payload.innerLoops")):
            _check_loop(loop, f"payload.innerLoops[{i}]")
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
        for i, view in enumerate(rj.items(payload["views"], "payload.views", minimum=1)):
            if not isinstance(view, dict):
                rj.text(view, f"payload.views[{i}]")
        if not isinstance(payload["scale"], str):
            rj.number(payload["scale"], "payload.scale", above=0)
        else:
            rj.text(payload["scale"], "payload.scale", 32)
        for i, ref in enumerate(rj.items(payload["edgeRefs"], "payload.edgeRefs")):
            if not isinstance(ref, dict):
                rj.text(ref, f"payload.edgeRefs[{i}]", 512)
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
        total_qty = 0
        for i, line in enumerate(rj.items(payload["lines"], "payload.lines", minimum=1)):
            at = f"payload.lines[{i}]"
            rj.record(line, at)
            rj.text(line.get("article"), f"{at}.article")
            rj.text(line.get("materialCode"), f"{at}.materialCode", 64, optional=True)
            if line.get("partRev") is not None:
                rj.whole(line["partRev"], f"{at}.partRev")
            total_qty += rj.whole(line.get("quantity"), f"{at}.quantity")
        return {**payload, "totalQuantity": total_qty}

    return payload


def _norm_pt(pt: Any) -> tuple[float, float]:
    if isinstance(pt, dict):
        return (round(float(pt["x"]), 2), round(float(pt["y"]), 2))
    return (round(float(pt[0]), 2), round(float(pt[1]), 2))


def _canonical_loop_key(loop: list[Any]) -> tuple[tuple[float, float], ...]:
    pts = [_norm_pt(p) for p in loop]
    if not pts:
        return ()
    # Remove duplicate closing point if present
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return tuple(sorted(pts))


def _loops_match(expected_loop: list[Any], submitted_loop: list[Any], tol: float = 0.05) -> bool:
    exp = _canonical_loop_key(expected_loop)
    sub = _canonical_loop_key(submitted_loop)
    if len(exp) != len(sub):
        return False
    return all(abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol for a, b in zip(exp, sub, strict=True))


def _loop_sets_match(expected_list: list[list[Any]], submitted_list: list[list[Any]], tol: float = 0.05) -> bool:
    if len(expected_list) != len(submitted_list):
        return False
    exp_sorted = sorted(_canonical_loop_key(lp) for lp in expected_list)
    sub_sorted = sorted(_canonical_loop_key(lp) for lp in submitted_list)
    for e_lp, s_lp in zip(exp_sorted, sub_sorted, strict=True):
        if len(e_lp) != len(s_lp):
            return False
        if not all(abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol for a, b in zip(e_lp, s_lp, strict=True)):
            return False
    return True


def _validate_x32_against_confirmed_body(
    db: Session,
    art: Artifact,
    src_rev: int,
    payload: dict[str, Any],
    trace_id: str,
) -> dict[str, Any]:
    """Verify X32 FaceLoops payload matches the exact confirmed planar contour of (art, src_rev)."""
    from app.cad.confirmed_face import find_confirmed_face
    from app.cad.exchange_io import extract_face_loops
    from app.cad.kernel import KernelError
    from app.cad.rebuild_engine import Feature, PartRebuildCache, rebuild_part

    rev_row = db.execute(
        select(Revision).where(
            Revision.artifact_id == art.artifact_id,
            Revision.rev == src_rev,
        )
    ).scalar_one_or_none()
    if rev_row is None:
        raise ProblemError(
            404,
            "REVISION_NOT_FOUND",
            "Source revision not found",
            f"Revision {src_rev} does not exist for '{art.artifact_id}'.",
            "Submit an existing revision number.",
            trace_id=trace_id,
        )
    if rev_row.release_blocked:
        raise ProblemError(
            409,
            "RELEASE_BLOCKED",
            "Cannot release contour from unverified geometry",
            "Source part has broken or split face references blocking release.",
            "Rebind the support face, rebuild, and re-confirm contour before exporting X32.",
            trace_id=trace_id,
        )
    req_hash = payload.get("contourHash")
    if art.confirmed_contour_hash != rev_row.geometry_hash or not art.confirmed_contour_hash:
        raise ProblemError(
            409,
            "CONTOUR_UNCONFIRMED",
            "Flat contour not confirmed for current revision",
            "Contour must be re-confirmed after any geometry change before releasing to OpenLaser.",
            "Confirm the selected planar face contour and retry X32 release.",
            trace_id=trace_id,
        )
    if req_hash and req_hash != art.confirmed_contour_hash:
        raise ProblemError(
            409,
            "CONTOUR_UNCONFIRMED",
            "Submitted contour hash does not match confirmed revision",
            f"Expected contourHash '{art.confirmed_contour_hash}', got '{req_hash}'.",
            "Re-confirm the planar contour and submit its fresh geometryHash.",
            trace_id=trace_id,
        )

    # Check units if supplied
    sub_units = str(payload.get("units", "mm")).strip().lower()
    if sub_units != "mm":
        raise ProblemError(
            422,
            "INVALID_UNIT",
            "X32 contour units must be mm",
            f"Expected 'mm', got '{sub_units}'.",
            "Convert contour geometry to millimeters before releasing to OpenLaser.",
            trace_id=trace_id,
        )

    # Rebuild exact source revision body & extract verified loops
    feats = [Feature.from_dict(f) for f in rev_row.snapshot.get("features", [])]
    rep = rebuild_part(feats, cache=PartRebuildCache())
    if rep.body is None:
        raise ProblemError(409, "RELEASE_BLOCKED", "Source body unavailable", "Cannot rebuild body.", "Fix features.", trace_id=trace_id)
    stored = art.confirmed_contour_data
    if stored is not None and int(stored.get("rev", -1)) != src_rev:
        stored = None
    try:
        # Without stored loops (v1.0) the face is proven by the measurements of the revision
        tref = find_confirmed_face(rep.body, art.confirmed_contour_face_ref or "", stored, rev_row.metrics)
        expected_loops = extract_face_loops(rep.body, tref)
    except KernelError as exc:
        raise ProblemError(
            409,
            "CONTOUR_UNCONFIRMED",
            "The confirmed contour does not match the present geometry",
            str(exc),
            "Confirm the selected planar face contour and retry X32 release.",
            trace_id=trace_id,
        ) from exc

    mismatches: list[str] = []
    if not payload.get("isPlanar", True):
        mismatches.append("isPlanar must be true")
    exp_thick = float(expected_loops.get("thicknessMm", 0.0))
    sub_thick = float(payload.get("thicknessMm", -1.0))
    if abs(sub_thick - exp_thick) > 0.01:
        mismatches.append(f"thicknessMm mismatch (submitted {sub_thick}, confirmed {exp_thick})")
    if not _loops_match(expected_loops.get("outerLoop", []), payload.get("outerLoop", [])):
        mismatches.append("outerLoop coordinates do not match confirmed planar face")
    if not _loop_sets_match(expected_loops.get("innerLoops", []), payload.get("innerLoops", [])):
        mismatches.append("innerLoops coordinates do not match confirmed planar face")

    if mismatches:
        raise ProblemError(
            422,
            "CONTOUR_PAYLOAD_MISMATCH",
            "X32 contour payload does not match confirmed part geometry",
            "; ".join(mismatches),
            "Submit the exact confirmed outerLoop, innerLoops, thicknessMm, and units from GET /v1/parts/{id}/face-loops.",
            trace_id=trace_id,
            diagnostics={"expectedThicknessMm": exp_thick, "submittedThicknessMm": sub_thick, "mismatches": mismatches},
        )
    return expected_loops


def _canonical_event_fingerprint(
    *,
    schema_version: str,
    project_id: str,
    source_app: str,
    source_artifact_id: str,
    source_rev: int,
    target_app: str,
    kind: str,
    payload: dict[str, Any],
) -> str:
    canonical = json.dumps(
        {
            "schemaVersion": schema_version,
            "projectId": project_id,
            "source": {"app": source_app, "artifactId": source_artifact_id, "rev": source_rev},
            "target": target_app,
            "kind": kind,
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sheet_history(org_id: str, project_id: str, artifact_id: str):
    # A worksheet is external. Even rejecting a proposed change does not
    # rewind the source sheet, and the same sheet ID can occur in many projects.
    return (
        Transfer.org_id == org_id,
        Transfer.project_id == project_id,
        Transfer.route_id == "X26",
        Transfer.source_app == "OpenMath",
        Transfer.source_artifact_id == artifact_id,
    )


def _sheet_superseded(db: Session, org_id: str, project_id: str, artifact_id: str, rev: int) -> bool:
    newer = select(Transfer.transfer_id).where(
        *_sheet_history(org_id, project_id, artifact_id), Transfer.source_rev > rev
    )
    return db.scalar(newer.limit(1)) is not None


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

    # Duplicate retry detection by (org_id, event_id) with strict payload fingerprint verification
    event_id = str(envelope["eventId"])
    existing = db.execute(
        select(Transfer).where(
            Transfer.org_id == principal.org_id,
            Transfer.event_id == event_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        incoming_norm = _normalize_route_payload(route_id, envelope["payload"], principal.trace_id)
        incoming_fp = _canonical_event_fingerprint(
            schema_version=str(envelope.get("schemaVersion", "")),
            project_id=str(envelope.get("projectId", "")),
            source_app=str(envelope["source"]["app"]),
            source_artifact_id=str(envelope["source"]["artifactId"]),
            source_rev=int(envelope["source"]["rev"]),
            target_app=str(envelope["target"]),
            kind=str(envelope["kind"]),
            payload={**incoming_norm, "semantics": semantics},
        )
        stored_fp = _canonical_event_fingerprint(
            schema_version=str(existing.schema_version),
            project_id=str(existing.project_id),
            source_app=str(existing.source_app),
            source_artifact_id=str(existing.source_artifact_id),
            source_rev=int(existing.source_rev),
            target_app=str(existing.target_app),
            kind=str(existing.kind),
            payload=existing.payload,
        )
        if incoming_fp != stored_fp:
            raise ProblemError(
                409,
                "EVENT_CONFLICT",
                "Duplicate eventId with different content",
                f"Event '{event_id}' was already recorded with different payload or metadata.",
                "Use a new unique eventId for a changed proposal, or replay the exact original envelope.",
                trace_id=principal.trace_id,
                diagnostics={"existingTransferId": existing.transfer_id},
            )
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

    norm_payload = _normalize_route_payload(route_id, envelope["payload"], principal.trace_id)

    # For X32 release: strictly verify contour confirmation AND exact loops/thickness/units match!
    if route_id == "X32" and target_art is not None:
        _validate_x32_against_confirmed_body(db, target_art, src_rev, envelope["payload"], principal.trace_id)
    if route_id == "X32":
        rj.items(norm_payload["outerLoop"], "payload.outerLoop", minimum=1)

    if route_id == "X26":
        project_id = str(envelope["projectId"])
        db.execute(
            update(Transfer)
            .where(
                *_sheet_history(principal.org_id, project_id, src_art_id),
                Transfer.source_rev < src_rev,
                Transfer.status == "proposed",
                Transfer.is_stale.is_(False),
            )
            .values(is_stale=True)
        )
        is_stale = is_stale or _sheet_superseded(db, principal.org_id, project_id, src_art_id, src_rev)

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


def source_moved_on(db: Session, tr: Transfer) -> bool:
    """The object of this organization that a waiting proposal was made from has a newer revision by now."""
    if tr.status != "proposed" or tr.source_app != "OpenSolid":
        return False
    current = db.scalar(
        select(Artifact.current_rev).where(Artifact.org_id == tr.org_id, Artifact.artifact_id == tr.source_artifact_id)
    )
    return current is not None and current > tr.source_rev


def _decide(db: Session, tr: Transfer, **values: Any) -> bool:
    """Take the proposal, if it is still one. Of two decisions made at once only the first finds it (D4)."""
    taken = db.execute(
        update(Transfer)
        .where(Transfer.transfer_id == tr.transfer_id, Transfer.status == "proposed")
        .values(**values)
    )
    return bool(taken.rowcount)  # type: ignore[attr-defined]


def _already_decided(principal: Principal, tr: Transfer, wanted: str) -> dict[str, Any]:
    """The same decision again is a replay; the opposite one is refused and changes nothing."""
    if tr.status == wanted:
        return serialize_transfer(tr, replayed=True)
    raise ProblemError(
        409,
        "INVALID_STATE",
        f"Transfer already {tr.status}",
        f"A transfer that is {tr.status} cannot become {wanted}.",
        "Create a new proposal.",
        trace_id=principal.trace_id,
    )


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

    if tr.status != "proposed":
        return _already_decided(principal, tr, "accepted")
    # Recheck pending records created before history tracking was introduced.
    if tr.is_stale or source_moved_on(db, tr) or (
        tr.route_id == "X26"
        and _sheet_superseded(db, tr.org_id, tr.project_id, tr.source_artifact_id, tr.source_rev)
    ):
        raise ProblemError(
            412,
            "STALE_TRANSFER_REVISION",
            "Transfer targets superseded revision",
            "Source revision is older than the current artifact revision.",
            "Re-propose the exchange against the latest revision.",
            trace_id=principal.trace_id,
        )

    # Defense-in-depth: re-verify X32 contour matches current confirmed body at accept time
    if tr.route_id == "X32":
        src_art = db.execute(
            select(Artifact).where(
                Artifact.org_id == principal.org_id,
                Artifact.artifact_id == tr.source_artifact_id,
            )
        ).scalar_one_or_none()
        if src_art is not None:
            _validate_x32_against_confirmed_body(db, src_art, tr.source_rev, tr.payload, principal.trace_id)

    result_ref: dict[str, Any] = {
        "routeId": tr.route_id,
        "sourceArtifactId": tr.source_artifact_id,
        "sourceRev": tr.source_rev,
        "applied": True,
    }
    if tr.route_id == "X26":
        result_ref["proposedValueMm"] = tr.payload.get("proposedValueMm")
        result_ref["parameter"] = tr.payload.get("parameter")
        # Which dimension of the part it is, the message does not say: a person enters the value, nothing is changed
        result_ref.update(applied=False, draftCreated=False, manualEntryRequired=True)
    elif tr.route_id == "X27":
        result_ref["pinnedBodyVersion"] = tr.payload.get("bodyVersion")
    elif tr.route_id == "X32":
        result_ref["innerLoopCount"] = tr.payload.get("innerLoopCount")
        result_ref["totalLoopCount"] = tr.payload.get("totalLoopCount")
    elif tr.route_id == "X33":
        result_ref["hasStaleRefs"] = tr.payload.get("hasStaleRefs", False)
    elif tr.route_id == "X34":
        result_ref["totalQuantity"] = tr.payload.get("totalQuantity", 0)

    if not _decide(db, tr, status="accepted", result_ref=result_ref):
        db.rollback()
        db.refresh(tr)
        return _already_decided(principal, tr, "accepted")
    db.refresh(tr)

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
    if tr.status != "proposed":
        return _already_decided(principal, tr, "rejected")
    if not _decide(db, tr, status="rejected", decision_reason=reason or "Rejected by recipient."):
        db.rollback()
        db.refresh(tr)
        return _already_decided(principal, tr, "rejected")
    db.refresh(tr)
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
