"""Faces of assembly mates: proven from stored evidence, or refused with a reason (SLD-F04, SLD-MATES-GUARD).

Mates saved by earlier releases hold a face name only. Such a name is accepted when the records of this database leave
one possible face for it. Which part revision it was selected on is not recorded: an occurrence could be moved to
another revision in place without a trace. So the name has to lead to the same face from every part revision that
existed when the assembly was saved, none of them edited in place since. A client that sends a bare name which was
never saved has no such record. A save proves when a name was stored, not when it was picked, so an edit in place of
such a revision refuses the name even if it happened before the first save (SLD-MATES-3). The same holds when the
action journal does not cover every write of the part.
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
from app.cad.mate_refs import MateRefError, PartFaces, alike, history_digest, possible_meanings
from app.cad.rebuild_engine import Feature, RebuildReport
from app.cad.topo_naming import TopoRef
from app.core.errors import ProblemError
from app.core.security import Principal
from app.db.models import Artifact, AuditLog, Revision
from app.services.revision_service import snapshot_version_of

# v1.0 and v1.1 logged a new revision with the first action, builds since 1.2.0-rc1 with the second one
_WRITTEN_BEFORE_12 = "artifact.revision.create"
_WRITTEN = (_WRITTEN_BEFORE_12, "artifact.revision.created", "artifact.create", "conflict.save_copy", "conflict.manual_merge")
_NEW_REVISION = (_WRITTEN_BEFORE_12, "artifact.revision.created")
_EDITED_IN_PLACE = ("part.rebuild", "part.rebind")
# These are measured along the normal of side A, the others do not depend on its sign
_SIGNED_KINDS = ("offset_plane", "limit_translation")
_MAX_CANDIDATES = 50
SELECT_AGAIN = (
    "Select the face again from the candidates or from GET /v1/artifacts/{partId}?rev={partRev}, put its complete "
    "topoRef into the mate and save the assembly."
)

LoadPart = Callable[[str, int], tuple[Artifact, Revision, RebuildReport]]


@dataclass(frozen=True)
class _Record:
    """A saved assembly revision that holds the bare name."""

    name: TopoRef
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

    def face(self, mate: dict[str, Any], side: str, name: TopoRef, part_id: str, rev: int) -> FaceSummary:
        """The proven face of a mate on this part revision. Raises MateRefError."""
        ref, target = mate[f"ref{side}"], self.faces(part_id, rev)
        evidence = ref.get("evidence") if "evidence" in ref else None
        if "evidence" in ref:
            found = target.find(name.canonical, ref["evidence"])
            if ref["evidence"]["history"] != target.history:
                self._check_source(name, ref["evidence"])
            if ref["evidence"]["v"] == 1:
                self._check_stamped(mate, side, name, part_id, target, found)
        else:
            found = self._from_records(self._records(mate["mateId"], side, part_id, name), name, part_id, target)
        if (
            found.normal_before and side == "A" and mate.get("kind") in _SIGNED_KINDS
            and not (evidence is not None and evidence["v"] > 1)
        ):
            raise MateRefError(
                "NORMAL_CHANGED",
                f"Earlier releases measured from face '{name.canonical}' into the body. The sign of the offset has to be checked.",
                [found],
            )
        return found

    def _check_stamped(
        self, mate: dict[str, Any], side: str, name: TopoRef, part_id: str, target: PartFaces, found: FaceSummary
    ) -> None:
        """2df61e5 stamped bare names while saving after looking at two part revisions only. Repeat it with all."""
        records = self._records(mate["mateId"], side, part_id, None)
        for bare in dict.fromkeys(r.name for r in records):
            try:
                same = self._from_records([r for r in records if r.name == bare], bare, part_id, target).topo_ref == found.topo_ref
            except MateRefError:
                same = False
            if not same:
                raise MateRefError(
                    "UNPROVEN_SAVE",
                    f"Face '{name.canonical}' was attached while an older assembly was saved, and its records do not confirm it.",
                )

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
    def _records(self, mate_id: str, side: str, part_id: str, name: TopoRef | None) -> list[_Record]:
        """Saved assembly revisions where this side of the mate is a bare name: the given one, or any."""
        out: list[_Record] = []
        holders = [self.assembly.artifact_id]
        if self.assembly.derived_from:  # a copy made while resolving a conflict
            holders.append(self.assembly.derived_from.rsplit("@", 1)[0])
        rows = self.db.execute(
            select(Revision).where(Revision.org_id == self.principal.org_id, Revision.artifact_id.in_(holders)).order_by(Revision.id)
        ).scalars()
        for row in rows:
            for mate in _mates(row.snapshot):
                ref = mate.get(f"ref{side}")
                occ = _occurrences(row.snapshot).get(mate.get(f"occ{side}"))
                if mate.get("mateId") != mate_id or not isinstance(ref, dict) or occ is None or occ.get("partId") != part_id:
                    continue
                try:
                    stored = _face_name(ref)
                except (ValueError, InvalidFaceRefError):
                    continue
                stamped = "evidence" in ref
                if stored is None or (name is not None and (stamped or stored != name)):
                    continue
                entry = self.db.execute(
                    select(AuditLog).where(
                        AuditLog.org_id == self.principal.org_id, AuditLog.target_id == row.artifact_id,
                        AuditLog.new_rev == row.rev, AuditLog.action.in_(_WRITTEN),
                    ).order_by(AuditLog.id).limit(1)
                ).scalar_one_or_none()
                if entry is None:
                    raise MateRefError("NO_EVIDENCE", f"There is no record of when face '{stored.canonical}' was selected.")
                if stamped:
                    # v1.0 and v1.1 wrote no evidence, so it was added to their revision in place
                    if entry.action == _WRITTEN_BEFORE_12 and _version(ref) == 1:
                        raise MateRefError(
                            "UNPROVEN_SAVE", f"Face '{stored.canonical}' was attached later to an assembly of an older release."
                        )
                    continue
                out.append(_Record(stored, entry.id, entry.action == _WRITTEN_BEFORE_12))
        return list(dict.fromkeys(out))

    def _part_log(self, part_id: str, after: int, actions: tuple[str, ...]) -> list[int]:
        return [r for r in self.db.execute(
            select(AuditLog.new_rev).where(
                AuditLog.org_id == self.principal.org_id, AuditLog.target_id == part_id, AuditLog.id > after,
                AuditLog.action.in_(actions), AuditLog.new_rev.is_not(None),
            )
        ).scalars() if r is not None]

    def _check_journal(self, part: Artifact, latest: int) -> None:
        """Every revision after the first and every write in place has to be in the journal (SLD-MATES-3).

        The first revision may be seeded or imported without an entry. A later write of it still raises the version.
        """
        rows = list(self.db.execute(
            select(AuditLog.action, AuditLog.new_rev).where(
                AuditLog.org_id == self.principal.org_id, AuditLog.target_id == part.artifact_id,
                AuditLog.action.in_((*_NEW_REVISION, *_EDITED_IN_PLACE)),
            )
        ))
        created = {rev for action, rev in rows if action in _NEW_REVISION}
        if set(range(2, latest + 1)) - created or len(rows) < snapshot_version_of(part) - 1:
            raise MateRefError(
                "NO_EVIDENCE",
                f"The action journal of part '{part.artifact_id}' is incomplete, so an edit after the face was picked cannot be ruled out.",
            )

    def _from_records(self, records: list[_Record], name: TopoRef, part_id: str, target: PartFaces) -> FaceSummary:
        if not records:
            raise MateRefError("NO_EVIDENCE", f"The mate names face '{name.canonical}' without evidence and was never saved like this.")
        part, _, _ = self._load(part_id, target.rev)
        found: dict[str, FaceSummary] = {}
        for record in records:
            latest = min(self._part_log(part_id, record.logged, _NEW_REVISION), default=part.current_rev + 1) - 1
            self._check_journal(part, latest)
            if any(r <= latest for r in self._part_log(part_id, 0, _EDITED_IN_PLACE)):
                raise MateRefError(
                    "CHANGED",
                    f"Part '{part_id}' was edited in place, and it is not recorded whether face '{name.canonical}' was picked before that.",
                )
            seen: set[str] = set()
            for source_rev in range(latest, 0, -1):
                history = self._history(part_id, source_rev)
                if history is None or (history in seen and record.before_12):
                    continue
                seen.add(history)
                source = self.faces(part_id, source_rev)
                meanings = self._named(record, part_id, source_rev, source, name)
                if meanings is None or len(meanings) > 1:
                    raise MateRefError(
                        "AMBIGUOUS", f"Earlier builds gave the name '{name.canonical}' to different faces of this part, so the name alone does not tell which one was picked.",
                        meanings if meanings and source is target else [],
                    )
                for face in meanings:
                    try:
                        now = target.find(face.topo_ref.canonical, source.evidence(face))
                    except MateRefError as exc:
                        raise MateRefError(
                            exc.reason, f"If it was selected on part revision {source_rev}: {exc}", exc.candidates
                        ) from exc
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

    def _history(self, part_id: str, rev: int) -> str | None:
        """None: the revision has no body, so nothing could be selected on it."""
        row = self._revision(part_id, rev)
        features = [Feature.from_dict(f) for f in (row.snapshot or {}).get("features", [])] if row is not None else []
        return history_digest(features) if features else None

    def _revision(self, part_id: str, rev: int) -> Revision | None:
        return self.db.execute(
            select(Revision).where(Revision.org_id == self.principal.org_id, Revision.artifact_id == part_id, Revision.rev == rev)
        ).scalar_one_or_none()

    def _named(self, record: _Record, part_id: str, rev: int, source: PartFaces, name: TopoRef) -> list[FaceSummary] | None:
        """Every face of this part revision that the user could have seen under the name. None: they cannot be listed."""
        if record.before_12:
            return possible_meanings(source, name, only_present_names=True)
        if name.feature_id not in {f.feature_id for f in source.features}:
            return []
        stored = self._stored_names(part_id, rev, source)
        if stored is None:
            raise MateRefError("AMBIGUOUS", f"Part '{part_id}' revision {rev} was stored with other faces than it has now.")
        if any(face.topo_ref.canonical != old for old, face in stored.items()) and self._saved_once(part_id, rev):
            # Only builds from 1.2.0-rc1 up to ccedacd named faces like this, and all of them give the same names to a
            # part that was saved in one piece. So a user saw the stored name or the present one.
            both = [stored.get(name.canonical), source.named(name.canonical)]
            return list({f.topo_ref.canonical: f for f in both if f}.values())
        meanings = possible_meanings(source, name, only_present_names=False)
        if meanings and len(meanings) == 1 and meanings[0].topo_ref != name and stored.get(name.canonical) is not meanings[0]:
            raise MateRefError("AMBIGUOUS", f"Nothing confirms which face was called '{name.canonical}'.")
        return meanings

    def _saved_once(self, part_id: str, rev: int) -> bool:
        """The revision is recorded from its beginning and was never edited in place."""
        actions = set(self.db.execute(
            select(AuditLog.action).where(
                AuditLog.org_id == self.principal.org_id, AuditLog.target_id == part_id, AuditLog.new_rev == rev,
                AuditLog.action.in_((*_WRITTEN, *_EDITED_IN_PLACE)),
            )
        ).scalars())
        return bool(actions & set(_WRITTEN)) and not actions & set(_EDITED_IN_PLACE)

    def _stored_names(self, part_id: str, rev: int, source: PartFaces) -> dict[str, FaceSummary] | None:
        """Name written with the revision -> the same face now. None if the measured faces are not the present ones."""
        row = self._revision(part_id, rev)
        left = list(source.body.face_summaries)
        out: dict[str, FaceSummary] = {}
        for stored in ((row.metrics or {}) if row else {}).get("faces", []):
            old = [*stored["centroid"], *stored["normal"], stored["areaMm2"]]
            match = [
                f for f in left
                if all(abs(float(a) - b) <= 0.02 for a, b in zip(old, (*f.centroid, *(f.normal_before or f.normal), f.area_mm2), strict=True))
                or all(abs(float(a) - b) <= 0.02 for a, b in zip(old, (*f.centroid, *f.normal, f.area_mm2), strict=True))
            ]
            if len(match) != 1 or stored["topoRef"]["canonical"] in out:
                return None
            left.remove(match[0])
            out[stored["topoRef"]["canonical"]] = match[0]
        return out if out and not left else None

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
                found = self.face(mate, side, name, occ["partId"], int(occ["partRev"]))
                self.faces(occ["partId"], int(occ["partRev"])).frame(found)
            except MateRefError as exc:
                out.append(self._issue(mate, side, name, occ, exc))
            except ProblemError as exc:  # the part or its revision does not exist
                if missing_part_is_error:
                    raise
                out.append(self._issue(mate, side, name, occ, MateRefError("PART_MISSING", exc.detail)))
        return out

    def _issue(self, mate: dict[str, Any], side: str, name: TopoRef, occ: dict[str, Any], exc: MateRefError) -> dict[str, Any]:
        part_id, rev = occ["partId"], int(occ["partRev"])
        here = self._faces.get((part_id, rev))
        likely = [f for f in exc.candidates if here and here.named(f.topo_ref.canonical) is f]
        if here and not likely:
            likely = alike(here, name, mate[f"ref{side}"].get("evidence"))
        return {
            "mateId": mate["mateId"], "side": side, "occurrenceId": occ["occurrenceId"], "partId": part_id, "partRev": rev,
            "faceRef": name.canonical, "reason": exc.reason, "detail": str(exc),
            "candidates": [{**f.to_dict(), "topoRef": here.ref(f)} for f in likely[:_MAX_CANDIDATES] if here],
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
                    face = self.face(mate, side, name, part_id, rev)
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
                face = self.face(mate, side, name, part_id, rev)
                mate[f"ref{side}"] = self.faces(part_id, rev).ref(face)
            except (MateRefError, ProblemError, KeyError, TypeError, ValueError):
                continue
        return out


def _version(ref: dict[str, Any]) -> Any:
    evidence = ref.get("evidence")
    return evidence.get("v") if isinstance(evidence, dict) else None


def _mates(snapshot: Any) -> list[dict[str, Any]]:
    mates = snapshot.get("mates") if isinstance(snapshot, dict) else None
    return [m for m in mates if isinstance(m, dict)] if isinstance(mates, list) else []


def _occurrences(snapshot: Any) -> dict[Any, dict[str, Any]]:
    occs = snapshot.get("occurrences") if isinstance(snapshot, dict) else None
    return {o["occurrenceId"]: o for o in occs if isinstance(o, dict) and "occurrenceId" in o} if isinstance(occs, list) else {}


def has_face_mates(snapshot: dict[str, Any]) -> bool:
    return any("featureId" in (m.get(k) or {}) for m in _mates(snapshot) for k in ("refA", "refB") if isinstance(m.get(k) or {}, dict))
