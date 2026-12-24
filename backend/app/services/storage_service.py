"""Portable local storage, atomic saves, and PKG-01 validation (CORE-01, PKG-01, OPS-11)."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cad.sandbox_parser import SandboxError, validate_zip_limits
from app.core.errors import ProblemError
from app.db.models import Artifact, Project, Revision, Transfer

_REPO_ROOT = Path(__file__).resolve().parents[3]
MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024  # 50 MB


def get_data_root() -> Path:
    return Path(os.environ.get("OPENSOLID_DATA_DIR", str(_REPO_ROOT / "data")))


def _org_blob_dir(org_id: str, base_dir: Path | None = None) -> Path:
    root = base_dir or get_data_root()
    safe_org = "".join(c for c in org_id if c.isalnum() or c in ("-", "_")) or "org_default"
    d = root / "blobs" / safe_org
    d.mkdir(parents=True, exist_ok=True)
    return d


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_bytes(target_path: Path, data: bytes, expected_sha256: str | None = None) -> str:
    """Write bytes to temp file, verify SHA-256, fsync, then atomically replace (OPS-11)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    digest = sha256_bytes(data)
    if expected_sha256 and digest != expected_sha256:
        raise ValueError(f"Checksum mismatch before commit: {digest} != {expected_sha256}")
    tmp_fd, tmp_name = tempfile.mkstemp(dir=str(target_path.parent), prefix=".tmp_")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # Verify written temp file
        written_digest = sha256_bytes(tmp_path.read_bytes())
        if written_digest != digest:
            raise OSError("Temporary file verification checksum mismatch.")
        os.replace(str(tmp_path), str(target_path))
    except OSError as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        if exc.errno == errno.ENOSPC:
            raise ProblemError(
                507,
                "DISK_FULL",
                "Insufficient storage space",
                "Disk is full; last intact revision has been preserved untouched.",
                "Export the project package to an external destination with free space.",
            ) from exc
        raise
    return digest


def atomic_write_json(target_path: Path, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return atomic_write_bytes(target_path, raw)


def store_blob(org_id: str, data: bytes, base_dir: Path | None = None) -> dict[str, Any]:
    digest = sha256_bytes(data)
    bpath = _org_blob_dir(org_id, base_dir) / digest
    if not bpath.exists():
        atomic_write_bytes(bpath, data, expected_sha256=digest)
    return {"sha256": digest, "byteLength": len(data), "path": str(bpath)}


def read_blob(org_id: str, digest: str, base_dir: Path | None = None) -> bytes:
    if not digest or not all(c in "0123456789abcdef" for c in digest.lower()):
        raise ProblemError(
            422,
            "INVALID_DIGEST",
            "Invalid blob digest",
            "Blob identifier must be a lowercase hex SHA-256 hash.",
            "Supply a valid SHA-256 digest.",
        )
    bpath = _org_blob_dir(org_id, base_dir) / digest.lower()
    if not bpath.exists():
        raise ProblemError(
            404,
            "BLOB_NOT_FOUND",
            "Blob not found",
            "Requested content object does not exist in this organization's store.",
            "Verify the digest and organization scope.",
        )
    return bpath.read_bytes()


def export_project_package(
    db: Session,
    org_id: str,
    project_id: str,
    out_zip_path: Path,
    extra_blobs: dict[str, tuple[str, bytes]] | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Export portable CORE-01 / PKG-01 project zip (no tokens, local paths, caches, or outbox)."""
    project = db.execute(
        select(Project).where(Project.org_id == org_id, Project.project_id == project_id)
    ).scalar_one_or_none()
    if project is None:
        raise ProblemError(
            404,
            "PROJECT_NOT_FOUND",
            "Project not found",
            f"Project '{project_id}' not found in organization.",
            "Verify projectId and retry.",
        )

    artifacts = db.execute(
        select(Artifact).where(Artifact.org_id == org_id, Artifact.project_id == project_id)
    ).scalars().all()
    releases = db.execute(
        select(Transfer).where(
            Transfer.org_id == org_id,
            Transfer.project_id == project_id,
            Transfer.status == "accepted",
        )
    ).scalars().all()

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "pkg"
        (stage / "documents").mkdir(parents=True)
        (stage / "blobs").mkdir(parents=True)
        (stage / "releases").mkdir(parents=True)
        (stage / "refs").mkdir(parents=True)

        attachments: list[dict[str, Any]] = []
        artifact_list: list[dict[str, Any]] = []
        dependencies: list[dict[str, str]] = []

        for art in artifacts:
            revs = db.execute(
                select(Revision)
                .where(Revision.artifact_id == art.artifact_id)
                .order_by(Revision.rev.asc())
            ).scalars().all()
            doc_obj = {
                "artifactId": art.artifact_id,
                "kind": art.kind,
                "title": art.title,
                "article": art.article,
                "materialCode": art.material_code,
                "currentRev": art.current_rev,
                "status": art.status,
                "derivedFrom": art.derived_from,
                "ownerApp": art.owner_app,
                "revisions": [
                    {
                        "rev": r.rev,
                        "status": r.status,
                        "snapshot": r.snapshot,
                        "metrics": r.metrics,
                        "geometryHash": r.geometry_hash,
                        "authorId": r.author_id,
                        "reviewerId": r.reviewer_id,
                        "decisionReason": r.decision_reason,
                        "releaseBlocked": r.release_blocked,
                    }
                    for r in revs
                ],
            }
            doc_rel = f"documents/{art.artifact_id}.json"
            doc_bytes = json.dumps(doc_obj, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
            atomic_write_bytes(stage / doc_rel, doc_bytes)
            attachments.append({
                "path": doc_rel,
                "byteLength": len(doc_bytes),
                "contentType": "application/json",
                "sha256": sha256_bytes(doc_bytes),
                "required": True,
            })
            artifact_list.append({
                "artifactId": art.artifact_id,
                "kind": art.kind,
                "owner": art.owner_app,
                "currentRev": art.current_rev,
                "documentPath": doc_rel,
            })
            if art.derived_from:
                dependencies.append({"from": art.artifact_id, "to": art.derived_from})

        # Portable refs manifest
        refs_obj = {
            "projectId": project.project_id,
            "externalLinks": [
                {"source": t.source_artifact_id, "rev": t.source_rev, "routeId": t.route_id}
                for t in releases
            ],
        }
        refs_rel = "refs/links.json"
        refs_bytes = json.dumps(refs_obj, indent=2, sort_keys=True).encode("utf-8")
        atomic_write_bytes(stage / refs_rel, refs_bytes)
        attachments.append({
            "path": refs_rel,
            "byteLength": len(refs_bytes),
            "contentType": "application/json",
            "sha256": sha256_bytes(refs_bytes),
            "required": True,
        })

        for rel in releases:
            rel_path = f"releases/{rel.transfer_id}.json"
            rel_bytes = json.dumps(
                {
                    "transferId": rel.transfer_id,
                    "routeId": rel.route_id,
                    "sourceApp": rel.source_app,
                    "sourceArtifactId": rel.source_artifact_id,
                    "sourceRev": rel.source_rev,
                    "targetApp": rel.target_app,
                    "kind": rel.kind,
                    "status": rel.status,
                    "resultRef": rel.result_ref,
                },
                indent=2,
                sort_keys=True,
            ).encode("utf-8")
            atomic_write_bytes(stage / rel_path, rel_bytes)
            attachments.append({
                "path": rel_path,
                "byteLength": len(rel_bytes),
                "contentType": "application/json",
                "sha256": sha256_bytes(rel_bytes),
                "required": False,
            })

        # Extra content-addressed blobs (STEP, STL, DXF)
        for _label, (ctype, blob_data) in (extra_blobs or {}).items():
            digest = sha256_bytes(blob_data)
            blob_rel = f"blobs/{digest}"
            atomic_write_bytes(stage / blob_rel, blob_data, expected_sha256=digest)
            attachments.append({
                "path": blob_rel,
                "byteLength": len(blob_data),
                "contentType": ctype,
                "sha256": digest,
                "required": True,
            })

        # Exclude personal tokens, local paths, caches, outbox queues explicitly!
        manifest: dict[str, Any] = {
            "schemaVersion": "1.0",
            "projectId": project.project_id,
            "name": project.name,
            "defaultUnit": project.default_unit,
            "artifacts": artifact_list,
            "owners": sorted({a["owner"] for a in artifact_list} | {"OpenSolid"}),
            "dependencies": dependencies,
            "attachments": attachments,
        }
        atomic_write_json(stage / "project.json", manifest)

        # Create zip atomically (write temp zip then replace)
        out_zip_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_zip = out_zip_path.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_p in sorted(stage.rglob("*")):
                if file_p.is_file():
                    arc = file_p.relative_to(stage).as_posix()
                    zf.write(file_p, arcname=arc)
        os.replace(str(tmp_zip), str(out_zip_path))

    _ = base_dir
    return {"manifest": manifest, "zipPath": str(out_zip_path), "byteLength": out_zip_path.stat().st_size}


def validate_project_package(zip_path: Path) -> dict[str, Any]:
    """Strictly validate a PKG-01 package BEFORE modifying any working project state."""
    try:
        zip_meta = validate_zip_limits(zip_path)
    except SandboxError as exc:
        return {"ok": False, "code": "PACKAGE_LIMIT_OR_PATH", "detail": str(exc)}

    entries = set(zip_meta["entries"])
    if "project.json" not in entries:
        return {"ok": False, "code": "MISSING_MANIFEST", "detail": "project.json not found in package."}

    with zipfile.ZipFile(zip_path, "r") as zf:
        try:
            manifest = json.loads(zf.read("project.json").decode("utf-8"))
        except Exception as exc:
            return {"ok": False, "code": "CORRUPT_MANIFEST", "detail": f"Invalid project.json: {exc}"}

        for required_key in ("schemaVersion", "projectId", "artifacts", "owners", "dependencies", "attachments"):
            if required_key not in manifest:
                return {"ok": False, "code": "INVALID_MANIFEST", "detail": f"Missing field '{required_key}'."}

        # Ensure forbidden runtime/secret entries are absent
        for e in entries:
            if e.startswith(".cache/") or "outbox" in e.lower() or e.endswith(".key") or e.endswith(".pem"):
                return {"ok": False, "code": "FORBIDDEN_PACKAGE_ENTRY", "detail": f"Disallowed file '{e}'."}

        seen_paths: set[str] = set()
        artifact_ids = {a["artifactId"] for a in manifest["artifacts"]}
        for att in manifest["attachments"]:
            rel = str(att.get("path", "")).replace("\\", "/")
            norm = os.path.normpath(rel).replace("\\", "/")
            if norm.startswith("/") or norm.startswith("..") or norm != rel:
                return {"ok": False, "code": "INVALID_ATTACHMENT_PATH", "detail": f"Unsafe path '{rel}'."}
            if norm in seen_paths:
                return {"ok": False, "code": "DUPLICATE_ATTACHMENT", "detail": f"Duplicate path '{norm}'."}
            seen_paths.add(norm)
            if norm not in entries:
                return {"ok": False, "code": "MISSING_ATTACHMENT", "detail": f"Referenced file missing: '{norm}'."}
            data = zf.read(norm)
            if len(data) != int(att.get("byteLength", -1)):
                return {
                    "ok": False,
                    "code": "SIZE_MISMATCH",
                    "detail": f"Byte length mismatch for '{norm}': {len(data)} != {att.get('byteLength')}.",
                }
            actual_sha = sha256_bytes(data)
            if actual_sha != att.get("sha256"):
                return {
                    "ok": False,
                    "code": "CHECKSUM_MISMATCH",
                    "detail": f"SHA-256 mismatch for '{norm}': {actual_sha} != {att.get('sha256')}.",
                }

        # Check mandatory dependency reachability
        for dep in manifest["dependencies"]:
            if dep.get("from") not in artifact_ids:
                return {
                    "ok": False,
                    "code": "UNREACHABLE_REF",
                    "detail": f"Dependency source '{dep.get('from')}' missing from artifacts list.",
                }

    return {"ok": True, "manifest": manifest, "entryCount": len(entries)}


def write_autosave_snapshot(workspace_dir: Path, project_id: str, doc_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Atomic autosave (OPS-11) preserving previous valid copy if write fails."""
    target = workspace_dir / "documents" / f"{doc_id}.json"
    digest = atomic_write_json(target, {"projectId": project_id, "artifactId": doc_id, "snapshot": snapshot})
    return {"path": str(target), "sha256": digest}


def copy_workspace_clean(src_dir: Path, dst_dir: Path) -> None:
    """Copy portable workspace files excluding caches/tokens/outbox."""
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True)
    for item in src_dir.rglob("*"):
        rel = item.relative_to(src_dir)
        if ".cache" in rel.parts or "outbox" in rel.name.lower():
            continue
        target = dst_dir / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
