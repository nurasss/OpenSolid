"""Reading a PKG-01 package: limits and full validation, before anything is written (PKG-01, FMT-03).

The limits are on what is actually unpacked. The ratio only refuses what no document can reach: a repetitive
but honest document of a real project packs 20 to 60 times, DEFLATE can pack a bomb about 1000 times.
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
import zlib
from pathlib import Path
from typing import Any

from app.cad.sandbox_parser import MAX_FILE_BYTES

SCHEMA_VERSIONS = ("1.0", "1.1")
MAX_ENTRIES = 5000
MAX_ENTRY_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_RATIO = 200.0
# A small entry cannot do harm whatever its ratio is
RATIO_FREE_BYTES = 1024 * 1024

KINDS = ("part", "assembly", "sketch", "bom")
STATES = ("draft", "in_review", "approved", "published", "archived")
UNITS = ("mm", "cm", "m", "in")


class PackageError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def _need(ok: object, detail: str, code: str = "INVALID_MANIFEST") -> None:
    if not ok:
        raise PackageError(code, detail)


def _text(obj: dict[str, Any], key: str, limit: int, where: str, *, optional: bool = False) -> None:
    value = obj.get(key)
    if value is None and optional:
        return
    _need(isinstance(value, str) and len(value) <= limit and "\x00" not in value, f"{where}: '{key}' must be text up to {limit} characters.")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**31


def _check_archive(zf: zipfile.ZipFile, size: int) -> set[str]:
    """What the directory of the archive declares. Nothing is unpacked yet; zipfile never unpacks more."""
    limit = "PACKAGE_LIMIT_OR_PATH"
    _need(size <= MAX_FILE_BYTES, f"Archive exceeds maximum size limit ({MAX_FILE_BYTES} bytes).", limit)
    infos = zf.infolist()
    _need(len(infos) <= MAX_ENTRIES, f"Archive has more than {MAX_ENTRIES} entries.", limit)
    total, seen = 0, set()
    for info in infos:
        name = info.filename
        norm = os.path.normpath(name).replace("\\", "/")
        _need(not (norm.startswith(("/", "..")) or "/../" in f"/{norm}/"), f"Path traversal blocked in archive entry: '{name}'.", limit)
        _need(norm not in seen, f"Duplicate entry in archive: '{name}'.", limit)
        seen.add(norm)
        total += info.file_size
        _need(info.file_size <= MAX_ENTRY_BYTES, f"Entry '{name}' unpacks to more than {MAX_ENTRY_BYTES} bytes.", limit)
        _need(total <= MAX_TOTAL_BYTES, f"Archive unpacks to more than {MAX_TOTAL_BYTES} bytes.", limit)
        _need(
            info.file_size <= RATIO_FREE_BYTES or info.file_size <= MAX_RATIO * info.compress_size,
            f"Archive entry '{name}' exceeds decompression ratio limit ({MAX_RATIO:.0f}x).",
            limit,
        )
    return seen


def _json(zf: zipfile.ZipFile, name: str, code: str) -> dict[str, Any]:
    try:
        value = json.loads(zf.read(name).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise PackageError(code, f"Invalid {name}: {exc}") from None
    _need(isinstance(value, dict), f"Invalid {name}: not an object.", code)
    return value


def _check_document(doc: dict[str, Any], entry: dict[str, Any]) -> None:
    where = f"Document of '{entry['artifactId']}'"
    _need(doc.get("artifactId") == entry["artifactId"], f"{where} names another object.")
    _need(doc.get("kind") in KINDS, f"{where}: unknown kind.")
    _need(doc.get("status") in STATES, f"{where}: unknown status.")
    _text(doc, "title", 255, where)
    for key, size in (("article", 128), ("materialCode", 64), ("ownerApp", 32), ("derivedFrom", 128)):
        _text(doc, key, size, where, optional=True)
    for key in ("staleReason", "unpublishedReason"):
        _text(doc, key, 4096, where, optional=True)
    revisions = doc.get("revisions")
    _need(isinstance(revisions, list) and revisions, f"{where} has no revisions.")
    numbers = set()
    for r in revisions:  # type: ignore[union-attr]
        _need(isinstance(r, dict) and _whole(r.get("rev")) and r["rev"] not in numbers, f"{where}: bad revision number.")
        numbers.add(r["rev"])
        _need(r.get("status") in STATES, f"{where}: unknown revision status.")
        _need(isinstance(r.get("snapshot"), dict) and isinstance(r.get("metrics") or {}, dict), f"{where}: bad revision {r['rev']}.")
        _text(r, "authorId", 64, where)
        for key, size in (("reviewerId", 64), ("geometryHash", 64), ("decisionReason", 4096), ("createdAt", 64)):
            _text(r, key, size, where, optional=True)
    _need(doc.get("currentRev") in numbers, f"{where}: the current revision is not in the package.")
    comments = doc.get("comments", [])
    _need(isinstance(comments, list), f"{where}: bad comments.")
    for c in comments:
        _need(isinstance(c, dict) and _whole(c.get("rev")), f"{where}: bad comment.")
        _text(c, "authorId", 64, where)
        _text(c, "body", 65536, where)


def _check(zf: zipfile.ZipFile, size: int) -> tuple[dict[str, Any], dict[str, dict[str, Any]], int]:
    entries = _check_archive(zf, size)
    _need("project.json" in entries, "project.json not found in package.", "MISSING_MANIFEST")
    manifest = _json(zf, "project.json", "CORRUPT_MANIFEST")
    for key in ("schemaVersion", "projectId", "artifacts", "owners", "dependencies", "attachments"):
        _need(key in manifest, f"Missing field '{key}'.")
    _need(
        manifest["schemaVersion"] in SCHEMA_VERSIONS,
        f"Package format '{str(manifest['schemaVersion'])[:16]}' is not supported; this version reads {', '.join(SCHEMA_VERSIONS)}.",
        "UNSUPPORTED_VERSION",
    )
    _text(manifest, "projectId", 64, "project.json")
    _text(manifest, "name", 255, "project.json")
    _text(manifest, "description", 4096, "project.json", optional=True)
    _text(manifest, "ownerId", 64, "project.json", optional=True)
    _need(manifest.get("defaultUnit", "mm") in UNITS, "project.json: unsupported unit.")
    for key in ("artifacts", "attachments", "dependencies"):
        _need(isinstance(manifest[key], list) and all(isinstance(x, dict) for x in manifest[key]), f"project.json: '{key}' must be a list of objects.")

    for e in entries:
        _need(
            not (e.startswith(".cache/") or "outbox" in e.lower() or e.endswith((".key", ".pem"))),
            f"Disallowed file '{e}'.",
            "FORBIDDEN_PACKAGE_ENTRY",
        )

    checked: set[str] = set()
    for att in manifest["attachments"]:
        rel = str(att.get("path", "")).replace("\\", "/")
        norm = os.path.normpath(rel).replace("\\", "/")
        _need(not norm.startswith(("/", "..")) and norm == rel, f"Unsafe path '{rel}'.", "INVALID_ATTACHMENT_PATH")
        _need(norm not in checked, f"Duplicate path '{norm}'.", "DUPLICATE_ATTACHMENT")
        checked.add(norm)
        _need(norm in entries, f"Referenced file missing: '{norm}'.", "MISSING_ATTACHMENT")
        data = zf.read(norm)
        _need(len(data) == att.get("byteLength"), f"Byte length mismatch for '{norm}'.", "SIZE_MISMATCH")
        _need(hashlib.sha256(data).hexdigest() == att.get("sha256"), f"SHA-256 mismatch for '{norm}'.", "CHECKSUM_MISMATCH")

    documents: dict[str, dict[str, Any]] = {}
    for art in manifest["artifacts"]:
        _text(art, "artifactId", 64, "project.json")
        aid, path = art.get("artifactId"), art.get("documentPath")
        _need(aid and aid not in documents, "project.json: an object is listed twice or has no id.")
        _need(isinstance(path, str) and path in checked, f"Document of '{aid}' is not among the checked files.", "MISSING_ATTACHMENT")
        doc = _json(zf, str(path), "CORRUPT_DOCUMENT")
        _check_document(doc, art)
        documents[str(aid)] = doc

    for dep in manifest["dependencies"]:
        _need(dep.get("from") in documents, f"Dependency source '{dep.get('from')}' missing from artifacts list.", "UNREACHABLE_REF")
    return manifest, documents, len(entries)


def read_package(zip_path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]], int]:
    """Manifest, documents by artifact id and number of entries. Raises PackageError, never anything else
    for a damaged or hostile file."""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            return _check(zf, zip_path.stat().st_size)
    except PackageError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, OSError, ValueError) as exc:
        # RuntimeError: an encrypted entry; NotImplementedError: an unknown compression method
        raise PackageError("CORRUPT_PACKAGE", f"The file is damaged or is not a ZIP package: {type(exc).__name__}.") from None
