"""Faces of assembly mates: proven from stored evidence, or refused with a reason (SLD-F04, SLD-MATES-GUARD).

Mates saved by earlier releases hold a face name only. Such a name is accepted when the records of this database leave
one possible face for it: who wrote the assembly revision, which part revision it was selected on, and that the part
has not been edited in place since. A client that sends a bare name which was never saved has no such record.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cad.assembly_solver import MATE_KINDS, NAMED_AXES, Mate
from app.cad.confirmed_face import InvalidFaceRefError, face_ref_from_json
from app.cad.kernel import FaceSummary
from app.cad.mate_refs import MateRefError, PartFaces, possible_meanings
from app.cad.rebuild_engine import Feature, RebuildReport
from app.cad.topo_naming import TopoRef
from app.core.errors import ProblemError
from app.core.security import Principal
from app.db.models import Artifact, AuditLog, Revision

# v1.0 and v1.1 logged a new revision with the first action, builds since 1.2.0-rc1 with the second one
_WRITTEN_BEFORE_12 = "artifact.revision.create"
_WRITTEN = (_WRITTEN_BEFORE_12, "artifact.revision.created", "artifact.create", "conflict.save_copy", "conflict.manual_merge")
_NEW_REVISION = (_WRITTEN_BEFORE_12, "artifact.revision.created")
_EDITED_IN_PLACE = ("part.rebuild", "part.rebind")
SELECT_AGAIN = (
    "Select the face again from the candidates or from GET /v1/artifacts/{partId}?rev={partRev}, put its complete "
    "topoRef into the mate and save the assembly."
)

LoadPart = Callable[[str, int], tuple[Artifact, Revision, RebuildReport]]


@dataclass(frozen=True)
class _Record:
    """A saved assembly revision that holds the bare name."""

    part_rev: int
    logged: int  # position in the audit log; whatever happened later has a larger one
    before_12: bool


def invalid_mate(principal: Principal, detail: str) -> ProblemError:
    return ProblemError(
        422, "INVALID_MATE", "Assembly data cannot be used", detail,
        "Correct the occurrences and mates of the request.", trace_id=principal.trace_id,
    )


def _is_vector(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple)) and len(value) == 3
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in value)
    )


def _face_name(ref: Any) -> TopoRef | None:
    """The name of a face reference. None: an explicit point with a direction, or an axis of the part box."""
    if not isinstance(ref, dict):
        raise ValueError("a reference is an object")
    if "point" in ref and ("normal" in ref or "axis" in ref):
        direction = ref.get("normal") or ref.get("axis") or ()
        if not _is_vector(ref["point"]) or not _is_vector(direction) or not any(direction):
            raise ValueError("a point and a direction have three finite numbers each, the direction is not zero")
        return None
    if ref.get("localKey") in NAMED_AXES and "featureId" in ref:
        return None
    name = face_ref_from_json(ref)
    if name.entity_type != "face":
        raise ValueError("a mate refers to a face, a point with a direction, or a named axis")
    return name


class MateResolver:
    def __init__(self, db: Session, principal: Principal, assembly: Artifact, load_part: LoadPart) -> None:
        self.db, self.principal, self.assembly, self._load = db, principal, assembly, load_part
        self._faces: dict[tuple[str, int], PartFaces] = {}

    # ---------------- Reading ----------------
    def faces(self, part_id: str, rev: int) -> PartFaces:
        key = (part_id, rev)
        if key not in self._faces:
            _art, row, report = self._load(part_id, rev)
            if report.body is None or not report.ok:
                # The body of a failed rebuild is an earlier one: its faces are not the faces of this revision
                raise MateRefError("PART_BROKEN", f"Part '{part_id}' revision {rev} has broken features.")
            features = [Feature.from_dict(f) for f in row.snapshot.get("features", [])]
            self._faces[key] = PartFaces(part_id, rev, features, report.body)
        return self._faces[key]

    def face(self, ref: dict[str, Any], name: TopoRef, mate_id: str, side: str, part_id: str, rev: int) -> FaceSummary:
        """The proven face of a mate on this part revision. Raises MateRefError."""
        target = self.faces(part_id, rev)
        if "evidence" in ref:
            evidence = ref["evidence"]
            found = target.find(name.canonical, evidence)
            if evidence["history"] != target.history:
                self._check_source(name, evidence)
            return found
        return self._from_records(name, mate_id, side, part_id, rev, target)

    def _check_source(self, name: TopoRef, evidence: dict[str, Any]) -> None:
        """What the client says about an earlier revision has to be true while that revision can still be read."""
        row = self.db.execute(
            select(Revision).where(Revision.artifact_id == evidence["partId"], Revision.rev == int(evidence["rev"]))
        ).scalar_one_or_none()
        if row is None:
            raise MateRefError("INVALID", f"Face '{name.canonical}' was selected on a revision that does not exist.")
        source = self.faces(evidence["partId"], row.rev)
        if source.history != evidence["history"]:
            return  # a draft that was edited in place since: only the evidence remembers it
        true = source.evidence(source.find(name.canonical, evidence))
        if any(true[k] != evidence[k] for k in ("madeBy", "feature", "twins")):
            raise MateRefError("INVALID", f"The evidence of face '{name.canonical}' does not match its revision.")

    # ---------------- Bare names of earlier releases ----------------
    def _records(self, name: TopoRef, mate_id: str, side: str, part_id: str) -> Iterator[_Record]:
        holders = [self.assembly.artifact_id]
        if self.assembly.derived_from:  # a copy made while resolving a conflict
            holders.append(self.assembly.derived_from.rsplit("@", 1)[0])
        rows = self.db.execute(
            select(Revision).where(Revision.org_id == self.principal.org_id, Revision.artifact_id.in_(holders)).order_by(Revision.id)
        ).scalars()
        for row in rows:
            for mate in _mates(row.snapshot):
                ref = mate.get(f"ref{side}")
                if mate.get("mateId") != mate_id or not isinstance(ref, dict) or "evidence" in ref:
                    continue
                try:
                    if _face_name(ref) != name:
                        continue
                except (ValueError, InvalidFaceRefError):
                    continue
                occ = _occurrences(row.snapshot).get(mate.get(f"occ{side}"))
                if occ is None or occ.get("partId") != part_id:
                    continue
                entry = self.db.execute(
                    select(AuditLog).where(
                        AuditLog.org_id == self.principal.org_id, AuditLog.target_id == row.artifact_id,
                        AuditLog.new_rev == row.rev, AuditLog.action.in_(_WRITTEN),
                    ).order_by(AuditLog.id).limit(1)
                ).scalar_one_or_none()
                if entry is None:
                    raise MateRefError("NO_EVIDENCE", f"There is no record of when face '{name.canonical}' was selected.")
                copied = entry.action == "conflict.save_copy"  # the draft is older than its copy, by an unknown time
                yield _Record(int(occ["partRev"]), 0 if copied else entry.id, entry.action == _WRITTEN_BEFORE_12)

    def _part_log(self, part_id: str, after: int, actions: tuple[str, ...]) -> list[int]:
        return [r for r in self.db.execute(
            select(AuditLog.new_rev).where(
                AuditLog.org_id == self.principal.org_id, AuditLog.target_id == part_id, AuditLog.id > after,
                AuditLog.action.in_(actions), AuditLog.new_rev.is_not(None),
            )
        ).scalars() if r is not None]

    def _from_records(
        self, name: TopoRef, mate_id: str, side: str, part_id: str, rev: int, target: PartFaces
    ) -> FaceSummary:
        records = list(dict.fromkeys(self._records(name, mate_id, side, part_id)))
        if not records:
            raise MateRefError("NO_EVIDENCE", f"The mate names face '{name.canonical}' without evidence and was never saved like this.")
        part, _, _ = self._load(part_id, rev)
        found: dict[str, FaceSummary] = {}
        for record in records:
            # The face was picked on the pinned revision or, as v1.0 did, on the latest one of that time
            latest = min(self._part_log(part_id, record.logged, _NEW_REVISION), default=part.current_rev + 1) - 1
            sources = {r for r in (latest, record.part_rev) if 1 <= r <= latest}
            if sources & set(self._part_log(part_id, record.logged, _EDITED_IN_PLACE)):
                raise MateRefError("CHANGED", f"Part '{part_id}' was edited in place after face '{name.canonical}' was selected.")
            for source_rev in sorted(sources):
                source = self.faces(part_id, source_rev)
                meanings = possible_meanings(source, name, only_present_names=record.before_12)
                if meanings is None or len(meanings) > 1:
                    raise MateRefError(
                        "AMBIGUOUS", f"Earlier builds gave the name '{name.canonical}' to different faces of this part.",
                        meanings if meanings and source is target else [],
                    )
                for face in meanings:
                    if not record.before_12 and not self._same_body(part_id, source_rev, source):
                        raise MateRefError("AMBIGUOUS", f"Part '{part_id}' revision {source_rev} was stored with other faces than it has now.")
                    if face.topo_ref != name and not self._was_measured(part_id, source_rev, name, face):
                        raise MateRefError("AMBIGUOUS", f"Nothing confirms which face was called '{name.canonical}'.")
                    now = target.find(face.topo_ref.canonical, source.evidence(face))
                    found[now.topo_ref.canonical] = now
        if len(found) == 1:
            return next(iter(found.values()))
        if found:
            raise MateRefError("AMBIGUOUS", f"Face '{name.canonical}' means different faces in the revisions it may come from.", list(found.values()))
        state = target.body.registry.resolve(name)
        raise MateRefError(
            state.status if state.status in ("SPLIT", "DELETED") else "MISSING",
            state.reason or f"There is no face '{name.canonical}' in this part.",
            [f for f in (target.named(c.canonical) for c in state.candidates) if f],
        )

    def _same_body(self, part_id: str, rev: int, source: PartFaces) -> bool:
        """The build that wrote the revision measured the same faces, whatever it called them."""
        _, row, _ = self._load(part_id, rev)

        def measures(items: list[dict[str, Any]]) -> list[list[float]]:
            return sorted([round(float(v), 2) + 0.0 for v in (*f["centroid"], *f["normal"], f["areaMm2"])] for f in items)

        stored = measures((row.metrics or {}).get("faces", []))
        now = measures([f.to_dict() for f in source.body.face_summaries])
        return len(stored) == len(now) and all(
            abs(a - b) <= 0.02 for old, new in zip(stored, now, strict=True) for a, b in zip(old, new, strict=True)
        )

    def _was_measured(self, part_id: str, rev: int, name: TopoRef, face: FaceSummary) -> bool:
        """The build that used the other name has stored its own measurements under it."""
        _, row, _ = self._load(part_id, rev)
        for stored in (row.metrics or {}).get("faces", []):
            ref = stored.get("topoRef")
            if isinstance(ref, dict) and ref.get("canonical") == name.canonical:
                now = face.to_dict()
                return all(
                    abs(float(a) - float(b)) <= 0.01
                    for a, b in zip(
                        [*stored["centroid"], *stored["normal"], stored["areaMm2"]],
                        [*now["centroid"], *now["normal"], now["areaMm2"]], strict=True,
                    )
                )
        return False

    # ---------------- Whole assembly ----------------
    def _sides(self, snapshot: dict[str, Any]) -> Iterator[tuple[dict[str, Any], str, TopoRef, dict[str, Any]]]:
        """Every readable face reference: mate, side, name, occurrence."""
        occs = _occurrences(snapshot)
        for mate in _mates(snapshot):
            for side in ("A", "B"):
                occ = occs.get(mate.get(f"occ{side}"))
                try:
                    name = _face_name(mate.get(f"ref{side}"))
                except (ValueError, InvalidFaceRefError):
                    continue
                if name is not None and occ is not None and isinstance(mate.get("mateId"), str):
                    yield mate, side, name, occ

    def issues(
        self, snapshot: dict[str, Any], occurrence_id: str | None = None, *, missing_part_is_error: bool = False
    ) -> list[dict[str, Any]]:
        """References that cannot be proven, one entry per side of a mate. Nothing is written."""
        out = []
        for mate, side, name, occ in self._sides(snapshot):
            if occurrence_id is not None and occ["occurrenceId"] != occurrence_id:
                continue
            try:
                found = self.face(mate[f"ref{side}"], name, mate["mateId"], side, occ["partId"], int(occ["partRev"]))
                self.faces(occ["partId"], int(occ["partRev"])).frame(found)
            except MateRefError as exc:
                out.append(self._issue(mate["mateId"], side, name, occ, exc))
            except ProblemError as exc:  # the part or its revision does not exist
                if missing_part_is_error:
                    raise
                out.append(self._issue(mate["mateId"], side, name, occ, MateRefError("PART_MISSING", exc.detail)))
        return out

    def _issue(self, mate_id: str, side: str, name: TopoRef, occ: dict[str, Any], exc: MateRefError) -> dict[str, Any]:
        part_id, rev = occ["partId"], int(occ["partRev"])
        here = self._faces.get((part_id, rev))
        return {
            "mateId": mate_id, "side": side, "occurrenceId": occ["occurrenceId"], "partId": part_id, "partRev": rev,
            "faceRef": name.canonical, "reason": exc.reason, "detail": str(exc),
            "candidates": [{**f.to_dict(), "topoRef": here.ref(f)} for f in exc.candidates if here and here.named(f.topo_ref.canonical) is f],
        }

    def refuse(self, issues: list[dict[str, Any]]) -> ProblemError:
        text = " ".join(f"Mate '{i['mateId']}', side {i['side']}: {i['detail']}" for i in issues[:3])
        return ProblemError(
            409, "MATE_REF_UNCONFIRMED", "The face of a mate is not certain", text, SELECT_AGAIN,
            trace_id=self.principal.trace_id, diagnostics={"issues": issues},
        )

    def solver_mates(self, snapshot: dict[str, Any]) -> list[Mate]:
        """Mates with every face replaced by its point and direction. Raises 422 for unusable data, 409 for unproven faces."""
        occs, mates = _occurrences(snapshot), snapshot["mates"]
        for mate in mates:
            try:
                if not isinstance(mate, dict) or not isinstance(mate.get("mateId"), str) or mate.get("kind") not in MATE_KINDS:
                    raise ValueError("a mate has a text mateId and a supported kind")
                for side in ("A", "B"):
                    if mate.get(f"occ{side}") not in occs:
                        raise ValueError(f"occurrence '{mate.get(f'occ{side}')}' is not in the request")
                    _face_name(mate.get(f"ref{side}"))
                numbers = mate.get("parameters") or {}
                if not isinstance(numbers, dict) or not all(math.isfinite(float(v)) for v in numbers.values()):
                    raise ValueError("parameters are finite numbers")
            except (InvalidFaceRefError, OverflowError, TypeError, ValueError) as exc:
                raise invalid_mate(self.principal, f"Mate '{mate.get('mateId') if isinstance(mate, dict) else mate}': {exc}.") from exc
        if issues := self.issues(snapshot, missing_part_is_error=True):
            raise self.refuse(issues)
        out = []
        for mate in mates:
            refs = {}
            for side in ("A", "B"):
                ref, occ = mate[f"ref{side}"], occs[mate[f"occ{side}"]]
                if (name := _face_name(ref)) is not None:
                    part_id, rev = occ["partId"], int(occ["partRev"])
                    face = self.face(ref, name, mate["mateId"], side, part_id, rev)
                    point, direction = self.faces(part_id, rev).frame(face)
                    ref = {"point": list(point), "normal": list(direction)}
                refs[side] = ref
            out.append(Mate(mate["mateId"], mate["kind"], mate["occA"], refs["A"], mate["occB"], refs["B"], mate.get("parameters") or {}))
        return out

    def with_evidence(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """The snapshot to save: a bare name that the records prove gets its evidence, any other one stays bare.

        Without this the new assembly revision would lose the proof, because its own record is a new one.
        """
        out = copy.deepcopy(snapshot)
        for mate, side, name, occ in self._sides(out):
            if "evidence" in mate[f"ref{side}"]:
                continue
            try:
                part_id, rev = occ["partId"], int(occ["partRev"])
                face = self.face(mate[f"ref{side}"], name, mate["mateId"], side, part_id, rev)
                mate[f"ref{side}"] = self.faces(part_id, rev).ref(face)
            except (MateRefError, ProblemError, KeyError, TypeError, ValueError):
                continue
        return out


def _mates(snapshot: Any) -> list[dict[str, Any]]:
    mates = snapshot.get("mates") if isinstance(snapshot, dict) else None
    return [m for m in mates if isinstance(m, dict)] if isinstance(mates, list) else []


def _occurrences(snapshot: Any) -> dict[Any, dict[str, Any]]:
    occs = snapshot.get("occurrences") if isinstance(snapshot, dict) else None
    return {o["occurrenceId"]: o for o in occs if isinstance(o, dict) and "occurrenceId" in o} if isinstance(occs, list) else {}


def has_face_mates(snapshot: dict[str, Any]) -> bool:
    return any("featureId" in (m.get(k) or {}) for m in _mates(snapshot) for k in ("refA", "refB") if isinstance(m.get(k) or {}, dict))
