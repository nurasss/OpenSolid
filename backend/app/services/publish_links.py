"""Publication gate for assembly links (SLD-PUBLISH-LINKS). Reads only, never repairs or suggests a target.

The rule and the reason codes follow scripts/check_links.py: the target must exist in the organization that owns
the assembly. In addition the target must be a part, because only a part has a body for BOM and section.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ProblemError
from app.core.security import Principal
from app.db.models import Artifact, Revision

MAX_REPORTED = 20
_IDS_PER_QUERY = 500


def ensure_assembly_links_publishable(db: Session, principal: Principal, artifact: Artifact) -> None:
    """Refuse to publish an assembly unless every occurrence of its current revision resolves.

    Hidden occurrences count too: they stay in the BOM. Call it after the permission check and before
    anything is written. It reads columns, not ORM objects, so rows cached in the session are not trusted.
    """
    if artifact.kind != "assembly":
        return
    issues = _find_issues(db, artifact)
    if not issues:
        return
    raise ProblemError(
        409,
        "ASSEMBLY_LINKS_BROKEN",
        "Assembly has broken part links",
        f"Revision {artifact.current_rev} of '{artifact.artifact_id}' cannot be published: "
        f"{len(issues)} link problem(s) found. Nothing was changed.",
        "Create a new assembly revision with links to existing part revisions, then submit it for review again.",
        trace_id=principal.trace_id,
        diagnostics={"rev": artifact.current_rev, "issueCount": len(issues), "issues": issues[:MAX_REPORTED]},
    )


def _find_issues(db: Session, artifact: Artifact) -> list[dict[str, Any]]:
    try:
        row = db.execute(
            select(Revision.snapshot).where(
                Revision.org_id == artifact.org_id,
                Revision.artifact_id == artifact.artifact_id,
                Revision.rev == artifact.current_rev,
            )
        ).one_or_none()
    except ValueError:  # the stored text is not JSON
        return [{"code": "SNAPSHOT_UNREADABLE"}]
    if row is None:
        return [{"code": "CURRENT_REVISION_MISSING"}]
    occs = row.snapshot.get("occurrences", []) if isinstance(row.snapshot, dict) else None
    if not isinstance(occs, list):
        return [{"code": "SNAPSHOT_UNREADABLE"}]

    links = [_parse_link(occ) for occ in occs]
    kinds, revs = _load_targets(db, artifact.org_id, {link[0] for link in links if link})
    issues = []
    for occ, link in zip(occs, links, strict=True):
        if link is None:
            code = "LINK_INVALID"
        elif link[0] not in kinds:  # absent, or owned by another organization: the caller must not learn which
            code = "PART_NOT_FOUND"
        elif kinds[link[0]] != "part":
            code = "TARGET_NOT_A_PART"
        elif link not in revs:
            code = "PART_REVISION_NOT_FOUND"
        else:
            continue
        # Only values stored in this assembly are echoed, nothing about the target
        fields = occ if isinstance(occ, dict) else {}
        issues.append({"code": code, **{k: _printable(fields.get(k)) for k in ("occurrenceId", "partId", "partRev")}})
    return issues


def _parse_link(occ: Any) -> tuple[str, int] | None:
    part, rev = (occ.get("partId"), occ.get("partRev")) if isinstance(occ, dict) else (None, None)
    if not isinstance(part, str) or not part or "\x00" in part or isinstance(rev, bool):
        return None
    try:
        part.encode()  # a lone surrogate cannot be sent to the database
        number = int(rev)  # type: ignore[arg-type]  # BOM reads "2" as 2 too
    except (TypeError, ValueError, OverflowError):
        return None
    return None if isinstance(rev, float) and rev != number else (part, number)


def _load_targets(db: Session, org_id: str, part_ids: Iterable[str]) -> tuple[dict[str, str], set[tuple[str, int]]]:
    """Kinds and existing revisions of the targets owned by `org_id`."""
    kinds: dict[str, str] = {}
    revs: set[tuple[str, int]] = set()
    ids = sorted(part_ids)
    for i in range(0, len(ids), _IDS_PER_QUERY):
        for part_id, kind, rev in db.execute(
            select(Artifact.artifact_id, Artifact.kind, Revision.rev)
            .outerjoin(
                Revision, (Revision.artifact_id == Artifact.artifact_id) & (Revision.org_id == Artifact.org_id)
            )
            .where(Artifact.org_id == org_id, Artifact.artifact_id.in_(ids[i : i + _IDS_PER_QUERY]))
        ):
            kinds[part_id] = kind
            revs.add((part_id, rev))
    return kinds, revs


def _printable(value: Any) -> str | int | None:
    """Damaged values (NaN, lone surrogates, nested objects) must not break the JSON answer."""
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    return str(value).encode("utf-8", "backslashreplace").decode()[:64]
