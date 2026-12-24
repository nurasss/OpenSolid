"""Incremental DAG feature rebuild engine with persistent ref validation (SLD-F03, SLD-N01).

Feature fields strictly follow TZ p. 5:
  featureId, kind, parentIds, sketchId, parameters, unit, resultBodyId, state
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal

from app.cad.kernel import (
    BodyResult,
    KernelError,
    build_cut_tool_shape,
    op_chamfer,
    op_cut,
    op_cut_batch,
    op_extrude,
    op_face_split,
    op_fillet,
    op_revolve,
    wrap_body_result,
)
from app.cad.topo_naming import TopoRef
from app.core.units import to_mm

FeatureKind = Literal["extrude", "cut", "revolve", "fillet", "chamfer", "face_split"]
FeatureState = Literal["VALID", "NEEDS_REBIND", "CONFLICT", "ERROR", "STALE", "SUPPRESSED"]


@dataclass
class Feature:
    feature_id: str
    kind: FeatureKind
    parent_ids: list[str] = field(default_factory=list)
    sketch_id: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    unit: str = "mm"
    result_body_id: str | None = None
    state: FeatureState = "VALID"
    diagnostics: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "featureId": self.feature_id,
            "kind": self.kind,
            "parentIds": list(self.parent_ids),
            "sketchId": self.sketch_id,
            "parameters": copy.deepcopy(self.parameters),
            "unit": self.unit,
            "resultBodyId": self.result_body_id,
            "state": self.state,
            "diagnostics": copy.deepcopy(self.diagnostics),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Feature:
        return cls(
            feature_id=str(data["featureId"]),
            kind=data["kind"],
            parent_ids=list(data.get("parentIds", [])),
            sketch_id=data.get("sketchId"),
            parameters=copy.deepcopy(data.get("parameters", {})),
            unit=str(data.get("unit", "mm")),
            result_body_id=data.get("resultBodyId"),
            state=data.get("state", "VALID"),
            diagnostics=copy.deepcopy(data.get("diagnostics")),
        )


@dataclass
class RebuildReport:
    ok: bool
    recomputed_feature_ids: list[str]
    cached_feature_ids: list[str]
    broken_feature_ids: list[str]
    release_blocked: bool
    body: BodyResult | None
    used_last_valid_body: bool
    diagnostics: list[dict[str, Any]]
    feature_states: dict[str, FeatureState]
    topological_order: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "recomputedFeatureIds": self.recomputed_feature_ids,
            "cachedFeatureIds": self.cached_feature_ids,
            "brokenFeatureIds": self.broken_feature_ids,
            "releaseBlocked": self.release_blocked,
            "usedLastValidBody": self.used_last_valid_body,
            "diagnostics": self.diagnostics,
            "featureStates": self.feature_states,
            "topologicalOrder": self.topological_order,
        }


def topological_sort_features(features: list[Feature]) -> list[Feature]:
    """Sort features in dependency DAG topological order; raises ValueError on cycles."""
    by_id = {f.feature_id: f for f in features}
    visited: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    order: list[Feature] = []

    def visit(fid: str) -> None:
        st = visited.get(fid, 0)
        if st == 2:
            return
        if st == 1:
            raise ValueError(f"Cyclic dependency detected involving feature '{fid}'.")
        visited[fid] = 1
        feat = by_id[fid]
        for pid in feat.parent_ids:
            if pid not in by_id:
                raise ValueError(
                    f"Feature '{fid}' references missing parent feature '{pid}' in the same branch."
                )
            visit(pid)
        visited[fid] = 2
        order.append(feat)

    for f in features:
        visit(f.feature_id)
    return order


def _feature_input_hash(
    feat: Feature,
    parent_hashes: list[str],
    sketch_payload: dict[str, Any] | None,
) -> str:
    canonical = json.dumps(
        {
            "featureId": feat.feature_id,
            "kind": feat.kind,
            "parentHashes": parent_hashes,
            "parameters": feat.parameters,
            "unit": feat.unit,
            "sketch": sketch_payload,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _param_mm(params: dict[str, Any], key: str, unit: str, default: float | None = None) -> float:
    if key not in params:
        if default is None:
            raise KernelError(f"Missing required parameter '{key}'.")
        return default
    raw = params[key]
    if isinstance(raw, dict) and "value" in raw:
        return to_mm(float(raw["value"]), str(raw.get("unit", unit)))
    return to_mm(float(raw), unit)


def _profile_to_mm(profile: dict[str, Any], unit: str) -> dict[str, Any]:
    out = copy.deepcopy(profile)
    kind = out.get("kind", "rect")
    if kind == "rect":
        for k in ("width", "height", "x", "y"):
            if k in out:
                out[k] = to_mm(float(out[k]), unit)
    elif kind == "circle":
        out["radius"] = to_mm(float(out["radius"]), unit)
        if "center" in out:
            out["center"] = [to_mm(float(out["center"][0]), unit), to_mm(float(out["center"][1]), unit)]
    elif kind == "polygon":
        out["vertices"] = [
            [to_mm(float(p[0]), unit), to_mm(float(p[1]), unit)] for p in out["vertices"]
        ]
    return out


class PartRebuildCache:
    """Per-part incremental cache mapping feature_id -> (input_hash, BodyResult)."""

    def __init__(self) -> None:
        self.entries: dict[str, tuple[str, BodyResult]] = {}
        self.last_valid_body: BodyResult | None = None

    def invalidate(self, feature_id: str | None = None) -> None:
        if feature_id is None:
            self.entries.clear()
        else:
            self.entries.pop(feature_id, None)


def _execute_feature(
    feat: Feature,
    base_body: BodyResult | None,
    sketch_payload: dict[str, Any] | None,
    compute_metrics: bool = True,
) -> tuple[BodyResult | None, dict[str, Any] | None]:
    """Execute one feature; returns (body, diagnostic_if_failed)."""
    p = feat.parameters
    unit = feat.unit
    body_id = f"body_{feat.feature_id}"

    # Check explicit topological reference validity BEFORE running geometry op (SLD-N01)
    target_ref_data = p.get("targetFaceRef") or p.get("supportFaceRef")
    if target_ref_data and base_body is not None:
        tref = TopoRef.from_dict(target_ref_data)
        res = base_body.registry.resolve(tref)
        if not res.ok:
            return None, {
                "featureId": feat.feature_id,
                "code": "AMBIGUOUS_REF" if res.status == "SPLIT" else "BROKEN_REF",
                "status": res.status,
                "targetRef": tref.to_dict(),
                "candidateRefs": [c.to_dict() for c in res.candidates],
                "cause": res.reason,
                "dataSafety": "Last valid solid body preserved; release is blocked.",
                "nextAction": (
                    "Explicitly select one of the split faces and rebind this feature."
                    if res.status == "SPLIT"
                    else "Select a valid replacement support face or delete the dependent feature."
                ),
            }

    edge_ref_list_raw = p.get("edgeRefs")
    edge_refs: list[TopoRef] | None = None
    if edge_ref_list_raw and base_body is not None:
        edge_refs = []
        for er in edge_ref_list_raw:
            tref = TopoRef.from_dict(er)
            res = base_body.registry.resolve(tref)
            if not res.ok:
                return None, {
                    "featureId": feat.feature_id,
                    "code": "AMBIGUOUS_REF" if res.status == "SPLIT" else "BROKEN_REF",
                    "status": res.status,
                    "targetRef": tref.to_dict(),
                    "candidateRefs": [c.to_dict() for c in res.candidates],
                    "cause": res.reason,
                    "dataSafety": "Last valid solid body preserved; release is blocked.",
                    "nextAction": "Rebind edge reference to an active edge on the body.",
                }
            edge_refs.append(tref)

    profile_raw = p.get("profile") or (sketch_payload.get("profile") if sketch_payload else None)

    try:
        if feat.kind == "extrude":
            if profile_raw is None:
                raise KernelError(f"Extrude '{feat.feature_id}' requires a profile.")
            prof = _profile_to_mm(profile_raw, unit)
            dist = _param_mm(p, "distance", unit, default=_param_mm(p, "height", unit, 10.0))
            origin = tuple(float(v) for v in p.get("planeOrigin", [0.0, 0.0, 0.0]))
            normal = tuple(float(v) for v in p.get("planeNormal", [0.0, 0.0, 1.0]))
            op_mode = str(p.get("operation", "add"))
            # Check explicit parameter support deletion simulation flag for E05/SLD-F03
            if p.get("simulateDeletedSupport"):
                return None, {
                    "featureId": feat.feature_id,
                    "code": "BROKEN_REF",
                    "status": "DELETED",
                    "cause": "Support face was deleted in newer revision.",
                    "dataSafety": "Last valid solid body preserved; release is blocked.",
                    "nextAction": "Rebind to a valid support face before releasing.",
                }
            body = op_extrude(
                body_id,
                feat.feature_id,
                prof,
                dist,
                plane_origin=origin,  # type: ignore[arg-type]
                plane_normal=normal,  # type: ignore[arg-type]
                base_body=base_body,
                operation=op_mode,
                compute_metrics=compute_metrics,
            )
            return body, None

        if feat.kind == "cut":
            if base_body is None:
                raise KernelError(f"Cut '{feat.feature_id}' requires a parent body.")
            if profile_raw is None:
                raise KernelError(f"Cut '{feat.feature_id}' requires a profile.")
            prof = _profile_to_mm(profile_raw, unit)
            through_all = bool(p.get("throughAll", True))
            depth = None if through_all else _param_mm(p, "depth", unit, 10.0)
            body = op_cut(
                body_id,
                feat.feature_id,
                base_body,
                prof,
                depth_mm=depth,
                through_all=through_all,
                compute_metrics=compute_metrics,
            )
            return body, None

        if feat.kind == "revolve":
            if profile_raw is None:
                raise KernelError(f"Revolve '{feat.feature_id}' requires a profile.")
            prof = _profile_to_mm(profile_raw, unit)
            angle_deg = float(p.get("angleDeg", 360.0))
            axis_origin = tuple(float(v) for v in p.get("axisOrigin", [0.0, 0.0, 0.0]))
            axis_dir = tuple(float(v) for v in p.get("axisDir", [0.0, 0.0, 1.0]))
            body = op_revolve(
                body_id,
                feat.feature_id,
                prof,
                axis_origin=axis_origin,  # type: ignore[arg-type]
                axis_dir=axis_dir,  # type: ignore[arg-type]
                angle_deg=angle_deg,
                base_body=base_body,
            )
            return body, None

        if feat.kind == "fillet":
            if base_body is None:
                raise KernelError(f"Fillet '{feat.feature_id}' requires a parent body.")
            radius = _param_mm(p, "radius", unit, 1.0)
            body = op_fillet(body_id, feat.feature_id, base_body, radius, edge_refs=edge_refs)
            return body, None

        if feat.kind == "chamfer":
            if base_body is None:
                raise KernelError(f"Chamfer '{feat.feature_id}' requires a parent body.")
            dist = _param_mm(p, "distance", unit, 1.0)
            face_ref = TopoRef.from_dict(target_ref_data) if target_ref_data else None
            body = op_chamfer(
                body_id,
                feat.feature_id,
                base_body,
                dist,
                face_ref=face_ref,
                edge_refs=edge_refs,
            )
            return body, None

        if feat.kind == "face_split":
            if base_body is None:
                raise KernelError(f"Face split '{feat.feature_id}' requires a parent body.")
            if not target_ref_data:
                raise KernelError(f"Face split '{feat.feature_id}' requires targetFaceRef.")
            tref = TopoRef.from_dict(target_ref_data)
            split_origin = p.get("splitOrigin")
            split_origin_t = (
                tuple(float(v) for v in split_origin) if split_origin is not None else None
            )
            split_normal = tuple(float(v) for v in p.get("splitNormal", [1.0, 0.0, 0.0]))
            body = op_face_split(
                body_id,
                feat.feature_id,
                base_body,
                tref,
                split_origin=split_origin_t,  # type: ignore[arg-type]
                split_normal=split_normal,  # type: ignore[arg-type]
            )
            return body, None

        raise KernelError(f"Unsupported feature kind: {feat.kind}")
    except KernelError as exc:
        return None, {
            "featureId": feat.feature_id,
            "code": "KERNEL_ERROR",
            "status": "ERROR",
            "cause": str(exc),
            "dataSafety": "Last valid solid body preserved; release is blocked.",
            "nextAction": "Adjust feature parameters or rebind references and rebuild.",
        }


def rebuild_part(
    features: list[Feature],
    cache: PartRebuildCache | None = None,
    sketches: dict[str, dict[str, Any]] | None = None,
) -> RebuildReport:
    """Incrementally rebuild a part feature DAG in topological order."""
    if cache is None:
        cache = PartRebuildCache()
    sketch_map = sketches or {}

    ordered = topological_sort_features(features)
    topo_ids = [f.feature_id for f in ordered]

    # Determine which nodes strictly require full face/edge/topo summaries & BRepCheck:
    # - The final active feature
    # - Any topo-sensitive feature (face_split/fillet/chamfer/explicit refs) AND all of its ancestors
    #   so full TopoRegistry history is preserved across intermediate booleans!
    needs_full_body: set[str] = set()
    active_ids = [f.feature_id for f in ordered if f.state != "SUPPRESSED"]
    if active_ids:
        needs_full_body.add(active_ids[-1])
    by_id_ord = {f.feature_id: f for f in ordered}
    topo_stack: list[str] = []
    for f in ordered:
        p = f.parameters
        if f.kind in ("face_split", "fillet", "chamfer") or p.get("targetFaceRef") or p.get("supportFaceRef") or p.get("edgeRefs"):
            topo_stack.append(f.feature_id)
            topo_stack.extend(f.parent_ids)
    while topo_stack:
        cur_id = topo_stack.pop()
        if cur_id in needs_full_body and cur_id != (active_ids[-1] if active_ids else None):
            continue
        needs_full_body.add(cur_id)
        cur_f = by_id_ord.get(cur_id)
        if cur_f is not None:
            for pid in cur_f.parent_ids:
                if pid not in needs_full_body:
                    topo_stack.append(pid)

    # Count external children per feature so cut batching NEVER swallows a branch parent!
    consumer_count: dict[str, int] = {}
    for f in ordered:
        if f.state != "SUPPRESSED":
            for pid in f.parent_ids:
                consumer_count[pid] = consumer_count.get(pid, 0) + 1

    recomputed: list[str] = []
    cached_ids: list[str] = []
    broken_ids: list[str] = []
    diagnostics: list[dict[str, Any]] = []
    states: dict[str, FeatureState] = {}

    bodies: dict[str, BodyResult] = {}
    hashes: dict[str, str] = {}
    dirty_ids: set[str] = set()
    broken_ancestors: set[str] = set()
    latest_valid_body: BodyResult | None = None

    i = 0
    n_ord = len(ordered)
    while i < n_ord:
        feat = ordered[i]
        fid = feat.feature_id
        if feat.state == "SUPPRESSED":
            states[fid] = "SUPPRESSED"
            if feat.parent_ids:
                bodies[fid] = bodies[feat.parent_ids[-1]]
                hashes[fid] = hashes[feat.parent_ids[-1]]
            i += 1
            continue

        # Propagate upstream broken state without silently dropping dependent errors
        if any(pid in broken_ancestors for pid in feat.parent_ids):
            broken_ancestors.add(fid)
            broken_ids.append(fid)
            feat.state = "NEEDS_REBIND"
            states[fid] = "NEEDS_REBIND"
            i += 1
            continue

        parent_hashes = [hashes.get(pid, "") for pid in feat.parent_ids]
        sk_payload = sketch_map.get(feat.sketch_id) if feat.sketch_id else None
        in_hash = _feature_input_hash(feat, parent_hashes, sk_payload)

        cached_entry = cache.entries.get(fid)
        parent_dirty = any(pid in dirty_ids for pid in feat.parent_ids)
        if not parent_dirty and cached_entry is not None and cached_entry[0] == in_hash:
            c_body = cached_entry[1]
            # NEVER return an intermediate deferred-metrics body as final!
            if fid in needs_full_body and not c_body.metrics_computed:
                c_body = wrap_body_result(
                    c_body.body_id,
                    c_body.shape,
                    fid,
                    prev_registry=c_body.registry,
                    compute_metrics=True,
                )
                cache.entries[fid] = (in_hash, c_body)
            bodies[fid] = c_body
            hashes[fid] = in_hash
            feat.result_body_id = c_body.body_id
            feat.state = "VALID"
            feat.diagnostics = None
            states[fid] = "VALID"
            cached_ids.append(fid)
            latest_valid_body = c_body
            i += 1
            continue

        # Check if we can batch a linear chain of >= 3 consecutive simple cuts with NO branch consumers
        def _is_batchable_cut(f: Feature, expected_parent: str | None) -> bool:
            if f.kind != "cut" or f.state == "SUPPRESSED":
                return False
            if expected_parent is not None and f.parent_ids != [expected_parent]:
                return False
            fp = f.parameters
            if fp.get("targetFaceRef") or fp.get("supportFaceRef") or fp.get("edgeRefs"):
                return False
            sk = sketch_map.get(f.sketch_id) if f.sketch_id else None
            prof = fp.get("profile") or (sk.get("profile") if sk else None)
            return prof is not None

        base_body = bodies.get(feat.parent_ids[-1]) if feat.parent_ids else None
        if (
            base_body is not None
            and _is_batchable_cut(feat, None)
            and fid not in needs_full_body
            and consumer_count.get(fid, 0) <= 1
        ):
            batch: list[Feature] = [feat]
            j = i + 1
            while j < n_ord:
                nxt = ordered[j]
                if not _is_batchable_cut(nxt, batch[-1].feature_id):
                    break
                batch.append(nxt)
                # Stop batch if this node needs full metrics OR has multiple children (branch point!)
                if nxt.feature_id in needs_full_body or consumer_count.get(nxt.feature_id, 0) > 1:
                    break
                j += 1
            if len(batch) >= 3:
                try:
                    tool_shapes = []
                    for bf in batch:
                        bp = bf.parameters
                        bsk = sketch_map.get(bf.sketch_id) if bf.sketch_id else None
                        bprof_raw = bp.get("profile") or (bsk.get("profile") if bsk else None)
                        assert bprof_raw is not None
                        bprof = _profile_to_mm(bprof_raw, bf.unit)
                        through_all = bool(bp.get("throughAll", True))
                        depth = None if through_all else _param_mm(bp, "depth", bf.unit, 10.0)
                        tool_shapes.append(build_cut_tool_shape(base_body.bbox, bprof, depth_mm=depth, through_all=through_all))
                    last_f = batch[-1]
                    final_body = op_cut_batch(
                        f"body_{last_f.feature_id}",
                        last_f.feature_id,
                        base_body,
                        tool_shapes,
                        compute_metrics=(last_f.feature_id in needs_full_body),
                    )
                    for bf in batch:
                        b_ph = [hashes.get(pid, "") for pid in bf.parent_ids]
                        b_sk = sketch_map.get(bf.sketch_id) if bf.sketch_id else None
                        b_hash = _feature_input_hash(bf, b_ph, b_sk)
                        hashes[bf.feature_id] = b_hash
                        dirty_ids.add(bf.feature_id)
                        bf.result_body_id = f"body_{bf.feature_id}"
                        bf.state = "VALID"
                        bf.diagnostics = None
                        states[bf.feature_id] = "VALID"
                        recomputed.append(bf.feature_id)
                        if bf is last_f:
                            bodies[bf.feature_id] = final_body
                            cache.entries[bf.feature_id] = (b_hash, final_body)
                            latest_valid_body = final_body
                        else:
                            cache.entries.pop(bf.feature_id, None)
                    i = i + len(batch)
                    continue
                except KernelError:
                    pass

        # Recompute this feature and mark ONLY its descendants dirty (not independent sibling branches!)
        dirty_ids.add(fid)
        body, diag = _execute_feature(
            feat,
            base_body,
            sk_payload,
            compute_metrics=(fid in needs_full_body),
        )
        recomputed.append(fid)
        if diag is not None or body is None:
            is_rebind = diag is not None and diag.get("code") in ("AMBIGUOUS_REF", "BROKEN_REF")
            feat.state = "NEEDS_REBIND" if is_rebind else "ERROR"
            feat.diagnostics = diag
            states[fid] = feat.state
            broken_ids.append(fid)
            broken_ancestors.add(fid)
            if diag is not None:
                diagnostics.append(diag)
            cache.entries.pop(fid, None)
            i += 1
            continue

        bodies[fid] = body
        hashes[fid] = in_hash
        cache.entries[fid] = (in_hash, body)
        feat.result_body_id = body.body_id
        feat.state = "VALID"
        feat.diagnostics = None
        states[fid] = "VALID"
        latest_valid_body = body
        i += 1

    if broken_ids:
        # Preserve the last known valid body from before failure (SLD-N01, behavior on failure)
        fallback = cache.last_valid_body or latest_valid_body
        return RebuildReport(
            ok=False,
            recomputed_feature_ids=recomputed,
            cached_feature_ids=cached_ids,
            broken_feature_ids=broken_ids,
            release_blocked=True,
            body=fallback,
            used_last_valid_body=fallback is not None,
            diagnostics=diagnostics,
            feature_states=states,
            topological_order=topo_ids,
        )

    if latest_valid_body is not None:
        cache.last_valid_body = latest_valid_body

    return RebuildReport(
        ok=True,
        recomputed_feature_ids=recomputed,
        cached_feature_ids=cached_ids,
        broken_feature_ids=[],
        release_blocked=False,
        body=latest_valid_body,
        used_last_valid_body=False,
        diagnostics=[],
        feature_states=states,
        topological_order=topo_ids,
    )


def rebind_feature_reference(
    features: list[Feature],
    feature_id: str,
    new_face_ref: dict[str, Any],
    cache: PartRebuildCache | None = None,
) -> RebuildReport:
    """Explicitly rebind a broken/split face reference on `feature_id` and rebuild."""
    found = None
    for f in features:
        if f.feature_id == feature_id:
            found = f
            break
    if found is None:
        raise ValueError(f"Feature '{feature_id}' not found.")
    if "targetFaceRef" in found.parameters:
        found.parameters["targetFaceRef"] = copy.deepcopy(new_face_ref)
    else:
        found.parameters["supportFaceRef"] = copy.deepcopy(new_face_ref)
    found.parameters.pop("simulateDeletedSupport", None)
    if cache is not None:
        cache.invalidate(feature_id)
    return rebuild_part(features, cache=cache)
