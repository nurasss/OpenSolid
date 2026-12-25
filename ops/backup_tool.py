"""Backup and restore verification for the database and blobs (OPS-12).

Run through backup.sh / restore_verify.sh. The standard library is enough, except for a live
PostgreSQL restore (psycopg) and the assembly link report (sqlalchemy, scripts/check_links.py).
Archive layout, unchanged since v1.0: opensolid.db or opensolid.pgdump, blobs/<org>/<sha256>, MANIFEST.sha256.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SQLITE_NAME, PG_NAME, MANIFEST = "opensolid.db", "opensolid.pgdump", "MANIFEST.sha256"
REQUIRED = ("projects", "artifacts", "revisions")
# What each migration adds: (table, column or index). Keep in step with backend/alembic/versions.
SCHEMA_STEPS: tuple[tuple[str, frozenset[tuple[str, str]]], ...] = (
    ("0001_initial_schema", frozenset()),
    ("0002_v1_1_contour_data", frozenset({("artifacts", "confirmed_contour_data")})),
    (
        "0003_v1_2_schema_upgrade",
        frozenset({
            ("artifacts", "snapshot_version"),
            ("jobs", "max_attempts"),
            ("jobs", "worker_id"),
            ("jobs", "lease_until"),
        }),
    ),
    (
        "0004_conflict_context",
        frozenset({
            ("conflict_contexts", "conflict_id"),
            ("conflict_contexts", "ix_conflict_contexts_org_id"),
            ("conflict_contexts", "ix_conflict_contexts_author_id"),
        }),
    ),
)
HEX64 = re.compile(r"[0-9a-f]{64}")
CHUNK = 1 << 20

Files = dict[str, tuple[str, int]]  # path inside the archive -> (sha256, size)
AuditRow = tuple[str, str, str, str | None]  # org_id, action, outcome, meta as JSON text


class Damaged(Exception):
    """The backup is corrupt or incomplete (exit 1)."""


class WrongSchema(Damaged):
    """The copy is faithful, but the database itself is between two schema versions (exit 1)."""


class NotDone(Exception):
    """The operation could not be carried out, nothing is known about the backup (exit 2)."""


def note(message: str) -> None:
    print(f"Note: {message}")


def _damaged(title: str, items: Iterable[str]) -> None:
    items = sorted(items)
    if items:
        more = f" (+{len(items) - 10} more)" if len(items) > 10 else ""
        raise Damaged(f"{title}: {', '.join(items[:10])}{more}")


def _copy_hashed(src: IO[bytes], dst: IO[bytes] | None = None) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    while chunk := src.read(CHUNK):
        digest.update(chunk)
        size += len(chunk)
        if dst:
            dst.write(chunk)
    return digest.hexdigest(), size


def _hash_file(path: Path) -> tuple[str, int]:
    with path.open("rb") as f:
        return _copy_hashed(f)


# ---------------- Source selection ----------------
def pg_target(url: str) -> tuple[str, dict[str, str]] | None:
    """SQLAlchemy or libpq URL -> URL for libpq tools without the password, and the environment holding it."""
    m = re.fullmatch(r"postgres(?:ql)?(?:\+\w+)?://(.*)", url, re.S)
    if not m:
        return None
    rest, env = m[1], dict(os.environ)
    if cred := re.fullmatch(r"([^:/@?]*):([^@]*)@(.*)", rest, re.S):
        rest = f"{cred[1]}@{cred[3]}"
        env["PGPASSWORD"] = unquote(cred[2])
    return f"postgresql://{rest}", env


def sqlite_path(url: str) -> Path:
    m = re.fullmatch(r"sqlite(?:\+pysqlite)?:///([^?]+)(?:\?.*)?", url, re.S)
    if not m or m[1].startswith(("file:", ":memory:")):
        raise NotDone(f"Unsupported DATABASE_URL ({url.split(':', 1)[0]}): expected postgresql:// or sqlite:///path")
    return Path(m[1]).absolute()  # relative to the current directory, like in the application


# ---------------- Backup ----------------
def _seed_demo(data_dir: Path) -> None:
    code = (
        "from app.db.session import Base, SessionLocal, engine\n"
        "from app.services.seed_service import seed_demo_project\n"
        "Base.metadata.create_all(bind=engine)\n"
        "with SessionLocal() as db:\n    seed_demo_project(db)\n"
    )
    path = os.pathsep.join(p for p in (str(ROOT / "backend"), os.environ.get("PYTHONPATH", "")) if p)
    env = {**os.environ, "PYTHONPATH": path, "OPENSOLID_DATA_DIR": str(data_dir)}
    env.pop("DATABASE_URL", None)
    if subprocess.run([sys.executable, "-c", code], env=env, check=False).returncode:
        raise NotDone("Demo database was not created")


def _dump_sqlite(source: Path, target: Path) -> None:
    if not source.is_file():
        raise NotDone(f"SQLite database not found: {source}. Check DATABASE_URL and OPENSOLID_DATA_DIR")
    # mode=rw: a wrong path must fail, not create an empty database
    with (
        closing(sqlite3.connect(f"{source.as_uri()}?mode=rw", uri=True, timeout=30)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)


def _copy_blobs(source: Path, target: Path) -> None:
    target.mkdir()
    if not source.is_dir():
        note(f"no blob directory at {source}, the archive will contain no attachments")
        return

    def fail(exc: OSError) -> None:
        raise exc

    # followlinks: blobs/ or blobs/<org> may be a link to another disk
    for folder, _dirs, names in os.walk(source, followlinks=True, onerror=fail):
        out = target / Path(folder).relative_to(source)
        out.mkdir(exist_ok=True)
        for name in names:
            path = Path(folder, name)
            if name.startswith(".tmp_"):  # unfinished write of storage_service.atomic_write_bytes
                continue
            if not path.is_file():
                raise NotDone(f"Not a readable regular file in blobs: {path}")
            shutil.copy2(path, out / name)


def _write_manifest(stage: Path) -> Files:
    """Same format as `sha256sum`, including its escaping of unusual names."""
    files = {
        p.relative_to(stage).as_posix(): _hash_file(p)
        for p in sorted(stage.rglob("*"))
        if p.is_file()
    }
    with (stage / MANIFEST).open("wb") as f:
        for rel, (digest, _size) in files.items():
            raw = os.fsencode(rel)
            name = raw.replace(b"\\", b"\\\\").replace(b"\n", b"\\n").replace(b"\r", b"\\r")
            f.write((b"\\" if name != raw else b"") + digest.encode() + b"  ./" + name + b"\n")
    return files


def backup() -> int:
    url = os.environ.get("DATABASE_URL", "")
    data_dir = Path(os.environ.get("OPENSOLID_DATA_DIR") or ROOT / "data").absolute()
    out_dir = Path(os.environ.get("BACKUP_DIR") or ROOT / "ops" / "backups").absolute()
    with tempfile.TemporaryDirectory(prefix="opensolid-backup-") as tmp:
        stage = Path(tmp)
        # The database goes first: the application stores a blob before it commits the reference,
        # so blobs copied later cover every reference in the snapshot.
        if pg := pg_target(url):
            _need("pg_dump")
            _need("pg_restore")
            print(f"Source: PostgreSQL {pg[0].split('@')[-1].split('?')[0]}, blobs {data_dir / 'blobs'}")
            cmd = ["pg_dump", "-Fc", "-f", str(stage / PG_NAME), "-d", pg[0]]
            if subprocess.run(cmd, env=pg[1], check=False).returncode:
                raise NotDone("pg_dump failed")
        else:
            source = sqlite_path(url) if url else data_dir / SQLITE_NAME
            if not url and not source.exists() and os.environ.get("OPENSOLID_BACKUP_SEED_DEMO") == "1":
                note("OPENSOLID_BACKUP_SEED_DEMO=1: creating a demo database, this is not a backup of user data")
                _seed_demo(data_dir)
            print(f"Source: SQLite {source}, blobs {data_dir / 'blobs'}")
            _dump_sqlite(source, stage / SQLITE_NAME)
        _copy_blobs(data_dir / "blobs", stage / "blobs")
        files = _write_manifest(stage)
        problem = None
        try:
            check_content(stage, files)
        except Damaged as exc:
            problem = exc  # an incomplete copy is still better than none: keep it, but never call it good

        out_dir.mkdir(parents=True, exist_ok=True)
        while (archive := out_dir / f"opensolid-backup-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.tar.gz").exists():
            time.sleep(0.2)
        partial = archive.with_name(archive.name + ".partial")
        try:
            with partial.open("xb") as f:
                with tarfile.open(fileobj=f, mode="w:gz") as tar:
                    tar.add(stage, arcname=".")
                f.flush()
                os.fsync(f.fileno())
            sidecar = archive.with_name(archive.name + ".sha256")
            sidecar.write_text(f"{_hash_file(partial)[0]}  {archive.name}\n")
            partial.replace(archive)
        finally:
            partial.unlink(missing_ok=True)
    if problem:
        title = "Backup saved in full, but the DATABASE IS NOT READY" if isinstance(problem, WrongSchema) else "Backup INCOMPLETE"
        print(f"{title}, latest.tar.gz left unchanged: {archive}\n{problem}", file=sys.stderr)
        return 1
    link = out_dir / "latest.tar.gz"
    new_link = out_dir / f".latest.{os.getpid()}"
    new_link.symlink_to(archive.name)  # relative, so the directory can be moved
    new_link.replace(link)
    print(f"Backup created: {archive}")
    return 0


# ---------------- Archive integrity ----------------
def _check_sidecar(given: Path) -> bool:
    """Compare with <archive>.sha256. The path inside is ignored: older versions wrote an absolute one.

    This is the only protection of the PostgreSQL table of contents (schema): the format has no checksum for it.
    """
    sidecars = {Path(f"{p}.sha256") for p in (given, given.resolve())}
    found = [s for s in sidecars if s.is_file()]
    actual = _hash_file(given)[0]
    for sidecar in found:
        if sidecar.read_text(errors="replace").strip().lstrip("\\")[:64].lower() != actual:
            raise Damaged(f"Archive does not match {sidecar}")
    return bool(found)


def _extract(archive: Path, target: Path) -> Files:
    """Unpack regular files only, read the gzip stream to its end (CRC) and hash what was written."""
    files: Files = {}
    try:
        with gzip.open(archive) as gz:
            with tarfile.open(fileobj=gz, mode="r|") as tar:
                for member in tar:
                    rel = posixpath.normpath(member.name)
                    if rel.startswith("/") or rel.split("/")[0] == "..":
                        raise Damaged(f"Unsafe path in archive: {member.name}")
                    if member.isdir():
                        (target / rel).mkdir(parents=True, exist_ok=True)
                        continue
                    src = tar.extractfile(member) if member.isreg() else None
                    if src is None:
                        raise Damaged(f"Not a regular file in archive: {member.name}")
                    if rel in files:
                        raise Damaged(f"Duplicate file in archive: {member.name}")
                    (target / rel).parent.mkdir(parents=True, exist_ok=True)
                    with (target / rel).open("xb") as dst:
                        files[rel] = _copy_hashed(src, dst)
            while chunk := gz.read(CHUNK):
                if chunk.strip(b"\0"):
                    raise Damaged("Unreadable data after the last file of the archive")
    except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile) as exc:
        raise Damaged(f"Archive is truncated or corrupt: {exc}") from exc
    return files


def _check_manifest(root: Path, files: Files) -> None:
    if MANIFEST not in files:
        raise Damaged(f"{MANIFEST} is missing")
    listed: dict[str, str] = {}
    for line in (root / MANIFEST).read_bytes().splitlines():
        m = re.fullmatch(rb"(\\?)([0-9a-f]{64}) [ *](.+)", line)
        if not m:
            raise Damaged(f"{MANIFEST} has an unreadable line")
        name = m[3]
        if m[1]:
            name = re.sub(rb"\\(.)", lambda e: {b"n": b"\n", b"r": b"\r"}.get(e[1], e[1]), name)
        rel = posixpath.normpath(os.fsdecode(name))
        if rel in listed:
            raise Damaged(f"{MANIFEST} lists a file twice: {rel}")
        listed[rel] = m[2].decode()
    actual = {rel: digest for rel, (digest, _size) in files.items() if rel != MANIFEST}
    _damaged("Files listed in MANIFEST.sha256 are missing", listed.keys() - actual.keys())
    _damaged("Files not listed in MANIFEST.sha256", actual.keys() - listed.keys())
    _damaged("SHA-256 mismatch", (rel for rel in listed if listed[rel] != actual[rel]))


# ---------------- Content: blobs, database, links between them ----------------
def _check_blobs(files: Files) -> None:
    _damaged("Unexpected files", (r for r in files if r not in (SQLITE_NAME, PG_NAME, MANIFEST) and not r.startswith("blobs/")))
    wrong, unknown = [], 0
    for rel, (digest, _size) in files.items():
        if rel.startswith("blobs/"):
            name = posixpath.basename(rel)
            if not HEX64.fullmatch(name):
                unknown += 1
            elif name != digest:
                wrong.append(rel)
    _damaged("Attachment content does not match its SHA-256 name", wrong)
    if unknown:
        note(f"{unknown} file(s) in blobs are not named by SHA-256, only MANIFEST.sha256 covers them")


def _check_links(rows: Iterable[AuditRow], files: Files) -> str:
    """Every attachment recorded in the database must be in blobs/.

    Exports are the only blobs the application stores; audit_logs.meta holds their digest and size.
    """
    problems, linked = set(), set()
    for org, action, outcome, raw in rows:
        try:
            meta = json.loads(raw or "{}")
        except ValueError:
            raise Damaged(f"audit_logs.meta is not valid JSON ({action})") from None
        meta = meta if isinstance(meta, dict) else {}
        export = action.startswith("part.export.") and outcome == "ok"
        if not export and not {"sha256", "byteLength"} <= meta.keys():
            continue
        digest = str(meta.get("sha256")).lower()
        # Same directory rule as storage_service._org_blob_dir
        folder = "".join(c for c in org if c.isalnum() or c in "-_") or "org_default"
        rel = f"blobs/{folder}/{digest}"
        if not HEX64.fullmatch(digest):
            problems.add(f"{org}: {action} without a valid sha256")
        elif rel not in files:
            problems.add(f"{rel} is missing")
        elif files[rel][1] != meta.get("byteLength"):
            problems.add(f"{rel} has {files[rel][1]} bytes, the database says {meta.get('byteLength')}")
        linked.add(rel)
    _damaged("Database and attachments do not match", problems)
    total = {rel for rel in files if rel.startswith("blobs/")}
    if extra := len(total - linked):
        note(f"{extra} attachment(s) have no reference in the database, their absence would not be noticed")
    return f"attachments={len(total)}, linked={len(linked)}"


def _check_counts(counts: dict[str, int]) -> str:
    _damaged("Tables are missing", {*REQUIRED, "audit_logs"} - counts.keys())
    if not all(counts[t] for t in REQUIRED):
        raise Damaged("Empty restore: " + ", ".join(f"{t}={counts[t]}" for t in REQUIRED))
    return ", ".join(f"{t}={counts[t]}" for t in REQUIRED)


def _schema_problem(conn: sqlite3.Connection) -> str | None:
    """Old upgrades of SQLite were not atomic: an interrupted one left the new columns under the old version."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if leftover := sorted(t for t in tables if t.startswith("_alembic_tmp_")):
        return f"unfinished table copy {', '.join(leftover)}"
    every = frozenset().union(*(added for _step, added in SCHEMA_STEPS))
    present = {
        (table, name)
        for table in {t for t, _name in every}
        for pragma in ("table_info", "index_list")
        for _seq, name, *_rest in conn.execute(f"PRAGMA {pragma}({table})")
    } & every
    # The application creates missing tables (never columns) at start, so a complete new table is fine in any version
    startup = dict(SCHEMA_STEPS)["0004_conflict_context"]
    expected = {
        step: frozenset().union(*(added for _step, added in SCHEMA_STEPS[: i + 1]))
        for i, (step, _added) in enumerate(SCHEMA_STEPS)
    }

    versions = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")] if "alembic_version" in tables else []
    if not versions:  # created by the application without Alembic: any released schema, but not a mix
        if any(present in (columns, columns | startup) for columns in expected.values()):
            return None
        return "the database has no version and its columns match no release"
    if len(versions) > 1 or versions[0] not in expected:
        return f"version {', '.join(map(str, versions))} is unknown to this release"
    version = versions[0]
    if present in (expected[version], expected[version] | startup):
        return None
    parts = [
        f"{title} {', '.join(sorted(f'{t}.{n}' for t, n in items))}"
        for title, items in (
            ("already has", present - expected[version]), ("lacks", expected[version] - present)
        )
        if items
    ]
    return f"version is {version}, but the database {' and '.join(parts)}"


def _check_sqlite(path: Path, files: Files) -> None:
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
            result = [r[0] for r in conn.execute("PRAGMA integrity_check")]
            if result != ["ok"]:
                raise Damaged(f"SQLite integrity_check failed: {'; '.join(map(str, result[:5]))}")
            broken = conn.execute("PRAGMA foreign_key_check").fetchall()
            _damaged("SQLite foreign_key_check failed", {f"{r[0]} -> {r[2]}" for r in broken})
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            counts = {
                t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in (*REQUIRED, "audit_logs")
                if t in tables
            }
            summary = _check_counts(counts)
            links = _check_links(conn.execute("SELECT org_id, action, outcome, meta FROM audit_logs"), files)
            schema = _schema_problem(conn)
    except sqlite3.DatabaseError as exc:
        raise Damaged(f"SQLite database is damaged: {exc}") from exc
    print(f"SQLite content OK: integrity=ok, {summary}, {links}")
    if schema:
        # Last, so that the line above still tells the operator that the saved data itself is readable
        raise WrongSchema(f"Interrupted migration or wrong schema version: {schema}. See docs/OPERATIONS.md, interrupted migration")


def _need(tool: str) -> None:
    if not shutil.which(tool):
        raise NotDone(f"{tool} is required for PostgreSQL (postgresql-client, not older than the server)")


def _copy_field(raw: bytes) -> str | None:
    if raw == rb"\N":
        return None
    names = {b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}
    return re.sub(rb"\\(.)", lambda m: names.get(m[1], m[1]), raw, flags=re.S).decode("utf-8", "replace")


def _scan_pgdump(lines: Iterable[bytes], counts: dict[str, int]) -> Iterator[AuditRow]:
    """Read the SQL script produced by pg_restore: count rows of every table, yield audit_logs."""
    table, columns, utf8 = None, [], False
    for line in lines:
        utf8 = utf8 or line == b"SET client_encoding = 'UTF8';\n"
        if utf8:
            line.decode()  # damaged schema text is often not valid UTF-8
        if table is None:
            if m := re.fullmatch(rb"COPY (.+?) \((.*)\) FROM stdin;\n", line):
                table = m[1].decode()
                columns = [c.strip().strip(b'"') for c in m[2].split(b",")]
                counts[table] = 0
        elif line == b"\\.\n":
            table = None
        else:
            counts[table] += 1
            if table == "public.audit_logs":
                row = dict(zip(columns, line.rstrip(b"\n").split(b"\t"), strict=True))
                org, action, outcome, meta = (_copy_field(row[c]) for c in (b"org_id", b"action", b"outcome", b"meta"))
                yield org or "", action or "", outcome or "", meta


def _check_pgdump(path: Path, files: Files) -> dict[str, int]:
    """Decompress and read every row (each data block has a checksum). Unlike `pg_restore --list` this sees damage outside the table of contents."""
    _need("pg_restore")
    counts: dict[str, int] = {}
    with tempfile.TemporaryFile() as err:
        # --clean only adds DROP statements to the text, so that they are read too. Nothing is executed
        cmd = ["pg_restore", "--clean", "--if-exists", "-f", "-", str(path)]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err) as proc:
            assert proc.stdout
            try:
                rows = list(_scan_pgdump(proc.stdout, counts))
            except (ValueError, KeyError) as exc:
                proc.kill()
                raise Damaged(f"PostgreSQL archive has unreadable text or rows: {exc}") from exc
        err.seek(0)
        message = err.read().decode(errors="replace").strip()
    if proc.returncode:
        raise Damaged(f"pg_restore cannot read the PostgreSQL archive: {message}")
    summary = _check_counts({t.removeprefix("public."): n for t, n in counts.items()})
    print(f"PostgreSQL archive content OK (read in full, not restored): {summary}, {_check_links(rows, files)}")
    return counts


def check_content(root: Path, files: Files) -> dict[str, int]:
    """Checks that need no database server. Returns row counts of a PostgreSQL archive."""
    _check_blobs(files)
    present = [n for n in (SQLITE_NAME, PG_NAME) if n in files]
    if len(present) != 1:
        raise Damaged(f"Expected exactly one of {SQLITE_NAME}, {PG_NAME}, found {len(present)}")
    if present == [PG_NAME]:
        return _check_pgdump(root / PG_NAME, files)
    _check_sqlite(root / SQLITE_NAME, files)
    return {}


# ---------------- Restore into a database ----------------
def _restore_pg(dump: Path, url: str, counts: dict[str, int], files: Files) -> None:
    target = pg_target(url)
    if not target:
        raise NotDone("VERIFY_DATABASE_URL must be a postgresql:// URL")
    try:
        import psycopg
    except ImportError as exc:
        raise NotDone(f"psycopg is required for a live restore ({exc}). Use the project .venv or set PYTHON") from exc

    def connect() -> Any:
        return psycopg.connect(target[0], password=target[1].get("PGPASSWORD"), connect_timeout=10)

    try:
        with connect() as conn:
            used = conn.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
                " AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')"
            ).fetchone()[0]
    except psycopg.Error as exc:
        raise NotDone(f"VERIFY_DATABASE_URL is not available: {exc}") from exc
    if used:
        raise NotDone("VERIFY_DATABASE_URL is not empty. Nothing was changed. Create a new empty database for each check")

    cmd = ["pg_restore", "--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges"]
    if subprocess.run([*cmd, "-d", target[0], str(dump)], env=target[1], check=False).returncode:
        raise Damaged("pg_restore could not restore the archive (see its message above)")
    try:
        with connect() as conn:
            restored = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in counts}
            rows = conn.execute("SELECT org_id, action, outcome, meta::text FROM audit_logs").fetchall()
    except psycopg.Error as exc:
        raise Damaged(f"Restored database cannot be read: {exc}") from exc
    _damaged(
        "Restored row counts differ from the archive",
        (f"{t}: {restored[t]} instead of {n}" for t, n in counts.items() if restored[t] != n),
    )
    links = _check_links(rows, files)
    print(f"PostgreSQL live restore OK: tables={len(counts)}, rows={sum(restored.values())}, {links}")


def _report_assembly_links(url: str) -> None:
    """scripts/check_links.py: broken links come from the source data, so they are shown but do not fail the backup."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from check_links import check_links
    except ImportError as exc:
        note(f"assembly links not checked, scripts/check_links.py needs sqlalchemy ({exc})")
        return
    try:
        report = check_links(url)
    except Exception as exc:
        raise Damaged(f"scripts/check_links.py could not read the restored database: {type(exc).__name__}: {exc}") from exc
    current, old = len(report["currentIssues"]), len(report["historicalIssues"])
    print(f"Assembly links (check_links.py): {report['status']}, current={current}, historical={old}")
    if current:
        note("broken assembly links exist in the saved data itself. The copy is intact, but do not release from it")


def verify(args: list[str]) -> int:
    default = Path(os.environ.get("BACKUP_DIR") or ROOT / "ops" / "backups") / "latest.tar.gz"
    archive = Path(args[0]) if args else default
    if len(args) > 1 or not archive.is_file():
        raise NotDone(f"Backup archive not found: {' '.join(args) or archive}")
    verify_url = os.environ.get("VERIFY_DATABASE_URL", "")
    limits = []
    if not _check_sidecar(archive):
        limits.append(f"no {archive.name}.sha256 next to the archive, so a changed archive may go unnoticed")
    with tempfile.TemporaryDirectory(prefix="opensolid-restore-") as tmp:
        root = Path(tmp)
        files = _extract(archive, root)
        _check_manifest(root, files)
        counts = check_content(root, files)
        if SQLITE_NAME in files:
            if verify_url:
                note("VERIFY_DATABASE_URL is ignored, this is a SQLite backup")
            _report_assembly_links(f"sqlite:///{root / SQLITE_NAME}")
        elif verify_url:
            _restore_pg(root / PG_NAME, verify_url, counts, files)
            _report_assembly_links(re.sub(r"^postgres(ql)?(\+\w+)?:", "postgresql+psycopg:", verify_url))
        else:
            limits.append(
                "the PostgreSQL archive was read but NOT restored, constraints, indexes and restorability are unproven."
                " Set VERIFY_DATABASE_URL to a new empty database for a full check"
            )
    if limits:
        print(f"OPS-12 restore drill LIMITED for {archive}: {'; '.join(limits)}.")
        return 3
    print(f"OPS-12 restore drill PASSED for {archive}")
    return 0


def main(argv: list[str]) -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that temporary copies are removed
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace", line_buffering=True)  # type: ignore[union-attr]
    try:
        if argv[:1] == ["backup"] and len(argv) == 1:
            return backup()
        if argv[:1] == ["verify"]:
            return verify(argv[1:])
        raise NotDone("Usage: backup_tool.py backup | verify [archive]")
    except Damaged as exc:
        print(f"OPS-12 check FAILED: {exc}", file=sys.stderr)
        return 1
    except (NotDone, OSError, sqlite3.Error) as exc:
        print(f"OPS-12 NOT DONE: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
