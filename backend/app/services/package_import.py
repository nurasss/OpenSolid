"""Opening a transferred project (FMT-03): always a new copy with new identifiers, in one transaction.

People named in a package do not become users and get no rights: their ids are kept with the prefix `pkg:`,
and a review or publication recorded there is not a decision of anybody here (no decision signature).
Links to other applications (releases) are not restored.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cad.mate_refs import MateRefError, _digest, check_evidence
from app.core.audit import log_audit
from app.core.security import Principal, ensure_org_and_user
from app.db.models import Artifact, Comment, Project, Revision
from app.services.package_format import read_package

FOREIGN = "pkg:"
_ID_KEYS = ("partId", "artifactId", "sourceArtifactId")


def foreign(person: str | None) -> str | None:
    if not person:
        return None
    return person[:64] if person.startswith(FOREIGN) else (FOREIGN + person)[:64]


class _Ids:
    def __init__(self, known: list[str], kinds: dict[str, str]) -> None:
        self.new = {old: f"{kinds[old]}_{uuid.uuid4().hex[:16]}" for old in known}
        self.missing: set[str] = set()

    def of(self, old: str) -> str:
        if old in self.new:
            return self.new[old]
        # A link that leads nowhere in the package must not come to life on a local object with the same id
        self.missing.add(old)
        return f"missing:{old}"[:64]

    def versioned(self, ref: str) -> str:
        """`artifactId@rev`"""
        old, at, rev = ref.rpartition("@")
        return f"{self.of(old)}@{rev}" if at else self.of(ref)

    def rewrite(self, value: Any) -> Any:
        if isinstance(value, list):
            return [self.rewrite(v) for v in value]
        if not isinstance(value, dict):
            return value
        out: dict[str, Any] = {}
        for key, v in value.items():
            if key == "evidence" and isinstance(v, dict):
                out[key] = self._evidence(value.get("canonical"), v)
            elif key in _ID_KEYS and isinstance(v, str) and v:
                out[key] = self.of(v)
            elif key == "derivedFrom" and isinstance(v, str) and v:
                out[key] = self.versioned(v)
            else:
                out[key] = self.rewrite(v)
        return out

    def _evidence(self, name: Any, evidence: dict[str, Any]) -> dict[str, Any]:
        """The evidence of a mated face names its part and is sealed: seal it again only if it was whole."""
        try:
            check_evidence(name, evidence)
        except MateRefError:
            return evidence
        rest = {k: v for k, v in evidence.items() if k != "check"}
        rest["partId"] = self.of(str(rest["partId"]))
        return {**rest, "check": _digest([name, rest])}


def _when(value: str | None) -> datetime:
    try:
        return datetime.fromisoformat(value) if value else datetime.now(UTC)
    except ValueError:
        return datetime.now(UTC)


def _free_name(db: Session, org_id: str, name: str) -> str:
    taken = set(db.execute(select(Project.name).where(Project.org_id == org_id)).scalars())
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        candidate = f"{name[:240]} ({n})"
    return candidate


def import_project_package(db: Session, principal: Principal, zip_path: Path) -> dict[str, Any]:
    """Write the package as a new project. The caller commits; on any error nothing may be committed."""
    package_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    manifest, documents, _ = read_package(zip_path)
    ensure_org_and_user(db, principal.org_id, principal.user_id)
    ids = _Ids(list(documents), {aid: doc["kind"] for aid, doc in documents.items()})

    project_id = f"proj_{uuid.uuid4().hex[:12]}"
    source_author = manifest.get("ownerId") or next(
        (doc["revisions"][0]["authorId"] for doc in documents.values()), ""
    )
    origin = f"Imported copy of project '{manifest['projectId']}' by '{source_author}', package SHA-256 {package_sha}."
    project = Project(
        project_id=project_id,
        org_id=principal.org_id,
        name=_free_name(db, principal.org_id, manifest["name"] or "Imported project"),
        default_unit=manifest.get("defaultUnit", "mm"),
        schema_version="1.1",
        owner_id=principal.user_id,
        description=f"{origin} {manifest.get('description') or ''}".strip(),
    )
    db.add(project)
    db.flush()

    revisions = 0
    for old, doc in documents.items():
        new = ids.new[old]
        db.add(
            Artifact(
                artifact_id=new,
                org_id=principal.org_id,
                project_id=project_id,
                kind=doc["kind"],
                title=doc["title"],
                article=doc.get("article") or "",
                material_code=doc.get("materialCode") or "STEEL_S235",
                current_rev=doc["currentRev"],
                status=doc["status"],
                is_stale=bool(doc.get("isStale", False)),
                stale_reason=doc.get("staleReason"),
                unpublished_reason=doc.get("unpublishedReason"),
                derived_from=ids.versioned(doc["derivedFrom"])[:128] if doc.get("derivedFrom") else None,
                owner_app=doc.get("ownerApp") or "OpenSolid",
            )
        )
        db.flush()
        for r in doc["revisions"]:
            revisions += 1
            db.add(
                Revision(
                    org_id=principal.org_id,
                    artifact_id=new,
                    rev=r["rev"],
                    status=r["status"],
                    snapshot=ids.rewrite(r["snapshot"]),
                    metrics=ids.rewrite(r.get("metrics") or {}),
                    geometry_hash=r.get("geometryHash"),
                    author_id=foreign(r["authorId"]) or FOREIGN,
                    reviewer_id=foreign(r.get("reviewerId")),
                    decision_reason=r.get("decisionReason"),
                    decision_signature=None,
                    release_blocked=bool(r.get("releaseBlocked", False)),
                    created_at=_when(r.get("createdAt")),
                )
            )
        for c in doc.get("comments", []):
            db.add(
                Comment(
                    comment_id=f"cmt_{uuid.uuid4().hex[:16]}",
                    org_id=principal.org_id,
                    artifact_id=new,
                    rev=c["rev"],
                    author_id=foreign(c["authorId"]) or FOREIGN,
                    body=c["body"],
                    created_at=_when(c.get("createdAt")),
                )
            )

    refs = sum(1 for att in manifest["attachments"] if str(att.get("path", "")).startswith("releases/"))
    result = {
        "projectId": project_id,
        "name": project.name,
        "sourceProjectId": manifest["projectId"],
        "sourceAuthorId": source_author,
        "packageSha256": package_sha,
        "artifacts": len(documents),
        "revisions": revisions,
        "missingLinks": len(ids.missing),
        "releasesNotRestored": refs,
        "artifactIds": ids.new,
    }
    log_audit(
        db,
        principal,
        "project.import_package",
        "project",
        project_id,
        meta={k: v for k, v in result.items() if k != "artifactIds"},
    )
    return result
