"""Persistent topological naming registry with strict split/deletion detection (SLD-F03, SLD-N01).

CRITICAL INVARIANT (SLD-N01):
When a topological face or edge is split into multiple entities (len(modified) > 1),
this registry NEVER selects a replacement by centroid proximity. It marks the ref
as `SPLIT` with explicit `candidates` and requires an explicit user rebind.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

EntityType = Literal["face", "edge"]
RefStatus = Literal["ACTIVE", "SPLIT", "DELETED", "MISSING"]


@dataclass(frozen=True)
class TopoRef:
    feature_id: str
    local_key: str
    entity_type: EntityType = "face"

    @property
    def canonical(self) -> str:
        return f"{self.feature_id}:{self.entity_type}:{self.local_key}"

    def to_dict(self) -> dict[str, str]:
        return {
            "featureId": self.feature_id,
            "localKey": self.local_key,
            "entityType": self.entity_type,
            "canonical": self.canonical,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TopoRef:
        return cls(
            feature_id=str(data["featureId"]),
            local_key=str(data["localKey"]),
            entity_type=data.get("entityType", "face"),
        )


@dataclass
class RefRecord:
    ref: TopoRef
    status: RefStatus
    shape_index: int | None = None
    candidates: list[TopoRef] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref.to_dict(),
            "status": self.status,
            "shapeIndex": self.shape_index,
            "candidates": [c.to_dict() for c in self.candidates],
            "reason": self.reason,
        }


@dataclass
class ResolveResult:
    ok: bool
    status: RefStatus
    ref: TopoRef
    shape: Any | None = None
    shape_index: int | None = None
    candidates: list[TopoRef] = field(default_factory=list)
    reason: str = ""


class TopoRegistry:
    """Tracks persistent TopoRef -> OCCT shape mappings across rebuild operations."""

    def __init__(self) -> None:
        self._records: dict[str, RefRecord] = {}
        self._shapes: dict[str, Any] = {}
        # Earlier releases gave these names to more than one face; the others now have the names listed here
        self.once_shared: dict[str, list[TopoRef]] = {}

    def register(self, ref: TopoRef, shape: Any, shape_index: int | None = None) -> None:
        key = ref.canonical
        self._records[key] = RefRecord(
            ref=ref,
            status="ACTIVE",
            shape_index=shape_index,
            candidates=[],
            reason="",
        )
        self._shapes[key] = shape

    def mark_split(self, old_ref: TopoRef, new_refs: list[TopoRef], reason: str = "") -> None:
        """Mark an existing reference as ambiguously SPLIT without picking a winner."""
        key = old_ref.canonical
        self._records[key] = RefRecord(
            ref=old_ref,
            status="SPLIT",
            shape_index=None,
            candidates=list(new_refs),
            reason=reason
            or (
                f"Face/edge '{old_ref.canonical}' was split into {len(new_refs)} entities. "
                "Automatic selection by centroid proximity is disabled; explicit rebind required."
            ),
        )
        self._shapes.pop(key, None)

    def mark_deleted(self, old_ref: TopoRef, reason: str = "") -> None:
        key = old_ref.canonical
        self._records[key] = RefRecord(
            ref=old_ref,
            status="DELETED",
            shape_index=None,
            candidates=[],
            reason=reason
            or f"Referenced entity '{old_ref.canonical}' was deleted during rebuild.",
        )
        self._shapes.pop(key, None)

    def resolve(self, ref: TopoRef) -> ResolveResult:
        rec = self._records.get(ref.canonical)
        if rec is None:
            return ResolveResult(
                ok=False,
                status="MISSING",
                ref=ref,
                reason=f"Reference '{ref.canonical}' does not exist in current topology.",
            )
        if rec.status == "ACTIVE":
            return ResolveResult(
                ok=True,
                status="ACTIVE",
                ref=rec.ref,
                shape=self._shapes.get(ref.canonical),
                shape_index=rec.shape_index,
            )
        return ResolveResult(
            ok=False,
            status=rec.status,
            ref=rec.ref,
            candidates=list(rec.candidates),
            reason=rec.reason,
        )

    def active_refs(self, entity_type: EntityType | None = None) -> list[TopoRef]:
        return [
            r.ref
            for r in self._records.values()
            if r.status == "ACTIVE"
            and (entity_type is None or r.ref.entity_type == entity_type)
        ]

    def all_records(self) -> list[RefRecord]:
        return sorted(self._records.values(), key=lambda r: r.ref.canonical)

    def get_shape(self, canonical_or_ref: str | TopoRef) -> Any | None:
        key = (
            canonical_or_ref.canonical
            if isinstance(canonical_or_ref, TopoRef)
            else canonical_or_ref
        )
        return self._shapes.get(key)

    def to_summary(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self.all_records()]
