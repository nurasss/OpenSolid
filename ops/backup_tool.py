"""Backup and restore verification for the database and blobs (OPS-12).

Run through backup.sh / restore_verify.sh. The standard library is enough, except for a live
PostgreSQL restore (psycopg) and the assembly link report (sqlalchemy, scripts/check_links.py).
Archive layout, unchanged since v1.0: opensolid.db or opensolid.pgdump, blobs/<org>/<sha256>, MANIFEST.sha256.

latest.tar.gz always names the last copy that was proven from the finished archive itself. One process at a time works
in a backup directory, from before the snapshot until latest.tar.gz is switched, so the order of publication is the
order of snapshots and no clock or file name takes part in it.
Messages never repeat what a server or a client program said: their texts quote stored rows and statements.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import posixpath
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops"))
from pg_data_check import PgData, read_structure  # noqa: E402
from pg_script import Copy, Reader, Statement, Table, Unreadable, one_line, read_script, shown_table  # noqa: E402
from schema_check import PgSchema, Schema, additions, read_sqlite, schema_problem  # noqa: E402

SQLITE_NAME, PG_NAME, MANIFEST = "opensolid.db", "opensolid.pgdump", "MANIFEST.sha256"
REQUIRED = ("projects", "artifacts", "revisions")
AUDIT_COLUMNS = ("org_id", "action", "outcome", "meta")
HEX64 = re.compile(r"[0-9a-f]{64}")
CHUNK = 1 << 20
# Windows has no symbolic links without extra rights and no file locks on a directory: see _exclusive and _switch_latest
WINDOWS = os.name == "nt"
LOCK_FILE = ".backup.lock"
LOCK_TIMEOUT = 600  # seconds
TRIAL_LOCK = 0x4F50533132  # advisory lock of a trial database, "OPS12"

# PostgreSQL error codes that speak about the archive: data and integrity errors, syntax and definitions. All the
# others (rights, cancellation, resources, connection, missing extension, RAISE...) may come from the trial server.
# 22021 and 22P05 appear when the trial database has another encoding.
ARCHIVE_ERROR = re.compile(r"22(?!021|P05)...|23...|42(?!501|704|P0[3-7]|710|712|723|602|622|939)...")
# What pg_restore says about a file it cannot read. Its messages are its own here: LC_ALL=C and no server.
DUMP_DAMAGED = re.compile(
    r"could not (?:un|de)compress|unexpected end of file|could not read from input file|valid archive|too short"
    r"|corrupt|unrecognized|unexpected (?:block|section|data)|invalid|out of range|could not find"
)
# Only a hint for the operator, exit codes do not depend on it
HINTS = (
    (r"server version mismatch|unsupported version", "the client programs are older than the server or the archive"),
    (r"password|authentication|pg_hba", "the server refused the login"),
    (r"No space left on device", "no space left on the device"),
    (r"out of memory", "out of memory"),
    (r"permission denied", "insufficient rights"),
    (r"does not exist", "the database or an object in it does not exist"),
    (r"connection|connect to|translate host", "no connection to the server"),
)
# Fixed texts of the SQLite library. Its other messages may quote statements or stored text
SQLITE_TEXTS = {
    "attempt to write a readonly database", "database disk image is malformed", "database is locked",
    "database or disk is full", "disk I/O error", "file is not a database", "interrupted", "out of memory",
    "unable to open database file",
}
SQLITE_DAMAGED = {None, 1, 11, 20, 26}  # Python cannot decode a text, ERROR, CORRUPT, MISMATCH, NOTADB

Files = dict[str, tuple[str, int]]  # path inside the archive -> (sha256, size)
AuditRow = tuple[str, str, str, str | None]  # org_id, action, outcome, meta as JSON text
Counts = dict[Table, int]  # rows of every table of a PostgreSQL archive


class Damaged(Exception):
    """The backup is corrupt or incomplete (exit 1)."""

    title = "Backup DAMAGED or INCOMPLETE"


class NotReady(Damaged):
    """The copy is faithful, but the database itself has a wrong structure or cannot take new rows (exit 1)."""

    title = "Backup saved in full, but the DATABASE IS NOT READY"


class NotRestorable(Damaged):
    """The copy is faithful, but PostgreSQL refuses to restore it (exit 1)."""

    title = "Backup saved, but it CANNOT BE RESTORED"


class NotDone(Exception):
    """The operation could not be carried out, nothing is known about the backup (exit 2, for a saved copy 3)."""


class Unconfirmed(NotDone):
    """The check was started, but its failure does not prove that the archive is bad (exit 3)."""


def note(message: str) -> None:
    print(f"Note: {one_line(message)}")


def _damaged(title: str, items: Iterable[str], error: type[Damaged] = Damaged) -> None:
    items = sorted(items)
    if items:
        more = f" (+{len(items) - 10} more)" if len(items) > 10 else ""
        raise error(one_line(f"{title}: {', '.join(items[:10])}{more}"))


def _hint(message: str) -> str:
    return next((text for pattern, text in HINTS if re.search(pattern, message)), "the reason is in the PostgreSQL server log")


def _explain(exc: BaseException) -> str:
    """Text for the operator without stored data, statements and connection strings."""
    if isinstance(exc, Damaged | NotDone | Unreadable):
        return str(exc)
    if isinstance(exc, sqlite3.Error):
        return str(exc) if str(exc) in SQLITE_TEXTS else getattr(exc, "sqlite_errorname", None) or "SQLite cannot read a stored value"
    if isinstance(exc, OSError) and exc.strerror:
        return f"{exc.strerror}{f': {exc.filename}' if isinstance(exc.filename, str) else ''}"
    if state := getattr(exc, "sqlstate", None):
        return f"PostgreSQL error {state}"
    if type(exc).__module__.startswith("psycopg"):
        return _hint(str(exc))
    where = exc.__traceback__
    while where and where.tb_next:
        where = where.tb_next
    place = f" at {Path(where.tb_frame.f_code.co_filename).name}:{where.tb_lineno}" if where else ""
    return f"internal error {type(exc).__name__}{place}"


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
    rest, env = m[1], {**os.environ, "LC_ALL": "C"}
    if cred := re.fullmatch(r"([^:/@?]*):([^@]*)@(.*)", rest, re.S):
        rest = f"{cred[1]}@{cred[3]}"
        env["PGPASSWORD"] = unquote(cred[2])
    address, _, query = rest.partition("?")
    if address.count("@") > 1:
        raise NotDone("a PostgreSQL URL is ambiguous: write @ inside the user name or password as %40")
    options = query.split("&") if query else []
    for option in options:
        if option.startswith("password="):
            env["PGPASSWORD"] = unquote(option.removeprefix("password="))
    query = "&".join(o for o in options if not o.startswith("password="))
    return f"postgresql://{address}{f'?{query}' if query else ''}", env


def sqlite_path(url: str) -> Path:
    m = re.fullmatch(r"sqlite(?:\+pysqlite)?:///([^?]+)(?:\?.*)?", url, re.S)
    if not m or m[1].startswith(("file:", ":memory:")):
        scheme = re.match(r"[a-z][a-z0-9+]*(?=:)", url)
        raise NotDone(f"Unsupported DATABASE_URL ({scheme[0] if scheme else 'no scheme'}): expected postgresql:// or sqlite:///path")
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


def _dump_pg(target: tuple[str, dict[str, str]], path: Path) -> None:
    res = subprocess.run(["pg_dump", "-Fc", "-f", str(path), "-d", target[0]], env=target[1], stderr=subprocess.PIPE, check=False)
    if res.returncode:
        message = res.stderr.decode(errors="replace")
        table = re.search(r'^pg_dump: error: Dumping the contents of table ("[^"\n]+") failed', message, re.M)
        raise NotDone(f"pg_dump failed (exit code {res.returncode}){f' on table {table[1]}' if table else ''}: {_hint(message)}")


def _dump_sqlite(source: Path, target: Path) -> None:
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


@contextmanager
def _exclusive(folder: Path, timeout: int) -> Iterator[int]:
    """The only working process in this directory. Yields an open descriptor of the directory.

    The kernel locks the directory itself, not its name: another path to it meets the same lock, there is no lock file
    to delete by mistake, and the lock disappears with the process, however it ends. Child programs do not inherit it.
    """
    if WINDOWS:  # a byte of a file kept in the directory; deleting the file while it is held is refused by Windows
        import msvcrt

        fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOINHERIT)
    else:
        try:
            import fcntl
        except ImportError as exc:
            raise NotDone("backups need file locks of Linux, macOS or Windows") from exc
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        deadline, told = time.monotonic() + timeout, False
        while True:
            try:
                if WINDOWS:
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    except PermissionError:
                        raise BlockingIOError from None
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise NotDone(
                        f"another backup into {folder} is still running, waited {timeout} s (BACKUP_LOCK_TIMEOUT)"
                    ) from None
            except OSError as exc:
                raise NotDone(f"{folder} cannot be locked ({exc.strerror}). BACKUP_DIR must be on a local file system") from exc
            if not told:
                note(f"another backup into {folder} is running, waiting up to {timeout} s")
                told = True
            time.sleep(0.2)
        _same_folder(folder, fd)
        yield fd
    finally:
        os.close(fd)


def _same_folder(folder: Path, fd: int) -> None:
    locked = folder / LOCK_FILE if WINDOWS else folder
    if not locked.exists() or not os.path.samestat(locked.stat(), os.fstat(fd)):
        raise NotDone(f"{folder} was replaced by another directory during the backup")


class _Hashing:
    """Hash of what is meant to be written. Reading the file back later shows whether the disk has the same."""

    def __init__(self, raw: IO[bytes]) -> None:
        self.raw, self.digest = raw, hashlib.sha256()

    def write(self, data: bytes) -> int:
        self.digest.update(data)
        return self.raw.write(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.raw, name)


def _save_archive(stage: Path, folder: Path, fd: int, stamp: str) -> Path:
    """Write the archive with its .sha256, both synchronised to disk, under a name that nobody has. Not checked yet."""
    token = secrets.token_hex(8)  # a number of a process can repeat
    partial, sidecar = (folder / f"opensolid-backup-{stamp}{kind}.{token}.partial" for kind in ("", ".sha256"))
    try:
        with partial.open("xb") as f:
            out = _Hashing(f)
            with tarfile.open(fileobj=out, mode="w:gz") as tar:  # type: ignore[call-overload]
                tar.add(stage, arcname=".")
            f.flush()
            os.fsync(f.fileno())
            if hasattr(os, "posix_fadvise"):  # so that the check reads the disk and not the memory
                with suppress(OSError):
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        for number in range(1, 1000):
            archive = folder / f"opensolid-backup-{stamp}{f'_{number}' if number > 1 else ''}.tar.gz"
            named = archive.with_name(archive.name + ".sha256")
            if os.path.lexists(archive) or os.path.lexists(named):
                continue
            sidecar.write_text(f"{out.digest.hexdigest()}  {archive.name}\n")
            with sidecar.open("rb+") as f:  # Windows synchronises only a file opened for writing
                os.fsync(f.fileno())
            _same_folder(folder, fd)
            # A hard link, unlike a rename, never replaces an existing file
            try:
                os.link(sidecar, named)
            except FileExistsError:
                continue
            try:
                os.link(partial, archive)
            except BaseException as exc:
                if not (archive.exists() and archive.samefile(partial)):  # a signal may arrive just after the link
                    named.unlink()
                if isinstance(exc, FileExistsError):
                    continue
                raise
            _sync_folder(fd)
            return archive
        raise NotDone(f"no free name for the archive in {folder}")
    finally:
        partial.unlink(missing_ok=True)
        sidecar.unlink(missing_ok=True)


def _sync_folder(fd: int) -> None:
    if not WINDOWS:  # NTFS records names in its own journal and offers no way to force them out
        os.fsync(fd)


def _link_target(link: Path) -> str | None:
    """Name of the archive that latest.tar.gz stands for, None without it, "" for a file that is nobody's."""
    if not WINDOWS or link.is_symlink():
        return os.readlink(link) if link.is_symlink() else None
    if not link.exists():
        return None
    return next((a.name for a in sorted(link.parent.glob("opensolid-backup-*.tar.gz")) if a.samefile(link)), "")


def _switch_latest(folder: Path, fd: int, archive: Path, before: str | None) -> None:
    link = folder / "latest.tar.gz"
    _same_folder(folder, fd)
    if link.exists() and not link.is_symlink() and not (WINDOWS and _link_target(link)):
        raise NotDone(f"{link} is a file and not a link, it was not replaced. Give it another name")
    if _link_target(link) != before:
        raise NotDone("latest.tar.gz was changed by another program during this backup and may name a newer copy")
    new = folder / f".latest.{secrets.token_hex(8)}"
    try:
        if WINDOWS:  # a second name of the same file, which needs no rights and moves with the directory
            os.link(archive, new)
        else:
            new.symlink_to(archive.name)  # relative, so the directory can be moved
        new.replace(link)
    finally:
        new.unlink(missing_ok=True)
    _sync_folder(fd)


def _lock_timeout() -> int:
    raw = os.environ.get("BACKUP_LOCK_TIMEOUT") or str(LOCK_TIMEOUT)
    if not re.fullmatch(r"[0-9]{1,6}", raw):
        raise NotDone("BACKUP_LOCK_TIMEOUT must be a whole number of seconds, 0 = do not wait")
    return int(raw)


def backup() -> int:
    url = os.environ.get("DATABASE_URL", "")
    data_dir = Path(os.environ.get("OPENSOLID_DATA_DIR") or ROOT / "data").absolute()
    out_dir = Path(os.environ.get("BACKUP_DIR") or ROOT / "ops" / "backups").absolute()
    timeout = _lock_timeout()
    pg = pg_target(url)
    source = data_dir / SQLITE_NAME if pg or not url else sqlite_path(url)
    seed = not url and not source.exists() and os.environ.get("OPENSOLID_BACKUP_SEED_DEMO") == "1"
    if pg:
        _need("pg_dump")
        _need("pg_restore")
    elif not seed and not source.is_file():
        raise NotDone(f"SQLite database not found: {source}. Check DATABASE_URL and OPENSOLID_DATA_DIR")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir = out_dir.resolve()
    with _exclusive(out_dir, timeout) as fd:
        return _backup_alone(pg, source, seed, data_dir, out_dir, fd)


def _backup_alone(pg: tuple[str, dict[str, str]] | None, source: Path, seed: bool, data_dir: Path, out_dir: Path, fd: int) -> int:
    trial_url = os.environ.get("BACKUP_TRIAL_DATABASE_URL", "")
    before = _link_target(out_dir / "latest.tar.gz")
    if left := [p.name for p in out_dir.iterdir() if p.name.endswith(".partial") or p.name.startswith(".latest.")]:
        note(f"{len(left)} unfinished file(s) of an interrupted backup can be deleted: {', '.join(sorted(left)[:5])}")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())  # of the snapshot; only a name, never compared
    with tempfile.TemporaryDirectory(prefix="opensolid-backup-") as tmp:
        stage, root = Path(tmp, "snapshot"), Path(tmp, "check")
        stage.mkdir()
        # The database goes first: the application stores a blob before it commits the reference,
        # so blobs copied later cover every reference in the snapshot.
        origin = None
        if pg:
            print(f"Source: PostgreSQL {pg[0].split('@')[-1].split('?')[0]}, blobs {data_dir / 'blobs'}")
            if trial_url:
                origin = _pg_identity(pg)
            _dump_pg(pg, stage / PG_NAME)
        else:
            if seed:
                note("OPENSOLID_BACKUP_SEED_DEMO=1: creating a demo database, this is not a backup of user data")
                _seed_demo(data_dir)
            print(f"Source: SQLite {source}, blobs {data_dir / 'blobs'}")
            _dump_sqlite(source, stage / SQLITE_NAME)
            if trial_url:
                note("BACKUP_TRIAL_DATABASE_URL is ignored, this is a SQLite backup")
        _copy_blobs(data_dir / "blobs", stage / "blobs")
        _write_manifest(stage)
        archive = _save_archive(stage, out_dir, fd, stamp)
        shutil.rmtree(stage)  # from here on only the finished archive counts
        root.mkdir()
        try:
            if not _check_sidecar(archive, archive):
                raise NotDone(f"{archive.name}.sha256 has disappeared")
            files = _extract(archive, root)
            _check_manifest(root, files)
            counts, unproven = check_content(root, files)
            if pg and not trial_url:
                raise NotDone(
                    f"reading alone cannot prove that this can be restored{f': {unproven}' if unproven else ''}."
                    " Set BACKUP_TRIAL_DATABASE_URL to a new empty database"
                )
            if pg:
                _restore_pg(root / PG_NAME, "BACKUP_TRIAL_DATABASE_URL", trial_url, counts, files, origin or "unknown")
            _switch_latest(out_dir, fd, archive, before)
        except Damaged as exc:  # an incomplete copy is still better than none: keep it, but never call it good
            print(f"{exc.title}, latest.tar.gz left unchanged: {archive}\n{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            reason = _explain(exc) if isinstance(exc, NotDone) else f"the check was not completed: {_explain(exc)}"
            state = "left unchanged" if _link_target(out_dir / "latest.tar.gz") != archive.name else "ALREADY SWITCHED"
            print(f"Backup saved, but NOT CONFIRMED, latest.tar.gz {state}: {archive}\n{reason}", file=sys.stderr)
            return 3
        except BaseException:
            if _link_target(out_dir / "latest.tar.gz") != archive.name:
                print(f"Backup interrupted: saved, but NOT CONFIRMED, latest.tar.gz left unchanged: {archive}", file=sys.stderr)
            raise
    print(f"Backup created: {archive}")
    return 0


# ---------------- Archive integrity ----------------
def _check_sidecar(given: Path, real: Path) -> bool:
    """Compare with <archive>.sha256. The path inside is ignored: older versions wrote an absolute one.

    This is the only protection of the PostgreSQL table of contents (schema): the format has no checksum for it.
    """
    sidecars = {Path(f"{p}.sha256") for p in (given, real)}
    found = [s for s in sidecars if s.is_file()]
    actual = _hash_file(real)[0]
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
    problems, linked = set(), set()  # never the organisation, action or another stored value, except a digest
    for org, action, outcome, raw in rows:
        try:
            meta = json.loads(raw or "{}")
        except ValueError:
            raise Damaged("audit_logs.meta is not valid JSON") from None
        meta = meta if isinstance(meta, dict) else {}
        export = action.startswith("part.export.") and outcome == "ok"
        if not export and not {"sha256", "byteLength"} <= meta.keys():
            continue
        digest = str(meta.get("sha256")).lower()
        # Same directory rule as storage_service._org_blob_dir
        folder = "".join(c for c in org if c.isalnum() or c in "-_") or "org_default"
        rel = f"blobs/{folder}/{digest}"
        size = meta.get("byteLength")
        if not HEX64.fullmatch(digest):
            problems.add("an audit_logs record has no valid sha256")
        elif rel not in files:
            problems.add(f"attachment {digest} is missing")
        elif files[rel][1] != size:
            problems.add(f"attachment {digest} has {files[rel][1]} bytes, the database says {size if type(size) is int else 'no number'}")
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


def _check_schema(schema: Schema, versions: list[str], behaviour: list[str]) -> None:
    """Called last, so that the operator already knows whether the saved data itself is readable."""
    if problem := schema_problem(schema, versions):
        raise NotReady(one_line(f"Interrupted migration or wrong schema version: {problem}. See docs/OPERATIONS.md, interrupted migration"))
    if other := [*additions(schema), *behaviour]:
        more = f" (+{len(other) - 10} more)" if len(other) > 10 else ""
        note(f"objects that no OpenSolid migration creates, their effect is not checked: {', '.join(other[:10])}{more}")


def _check_sqlite(path: Path, files: Files) -> None:
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
            result = [r[0] for r in conn.execute("PRAGMA integrity_check")]
            if result != ["ok"]:
                raise Damaged(f"SQLite integrity_check failed: {'; '.join(map(str, result[:5]))}")
            broken = conn.execute("PRAGMA foreign_key_check").fetchall()
            _damaged("SQLite foreign_key_check failed", {f"{r[0]} -> {r[2]}" for r in broken})
            schema = read_sqlite(conn)
            versions = []
            if "alembic_version" in schema:
                versions = [str(r[0]) for r in conn.execute("SELECT version_num FROM alembic_version")]
            triggers = [f"TRIGGER {r[0]}" for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")]
            counts = {
                t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                for t in (*REQUIRED, "audit_logs")
                if t in schema
            }
            summary = _check_counts(counts)
            if not schema["audit_logs"].keys() >= set(AUDIT_COLUMNS):
                _check_schema(schema, versions, triggers)  # explains more than the failed query below
            links = _check_links(conn.execute(f"SELECT {', '.join(AUDIT_COLUMNS)} FROM audit_logs"), files)
    except sqlite3.DatabaseError as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        if (code if code is None else code & 0xFF) not in SQLITE_DAMAGED:
            raise  # no space, no memory, an unreadable disk: says nothing about the copy
        raise Damaged(f"SQLite database is damaged: {_explain(exc)}") from exc
    print(f"SQLite content OK: integrity=ok, {summary}, {links}")
    _check_schema(schema, versions, triggers)


def _need(tool: str) -> None:
    if not shutil.which(tool):
        raise NotDone(f"{tool} is required for PostgreSQL (postgresql-client, not older than the server)")


def _copy_field(raw: bytes) -> str | None:
    if raw == rb"\N":
        return None
    names = {b"b": b"\b", b"f": b"\f", b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v"}
    return re.sub(rb"\\(.)", lambda m: names.get(m[1], m[1]), raw, flags=re.S).decode("utf-8", "replace")


def _scan_pgdump(
    lines: Iterable[bytes], counts: Counts, schema: PgSchema, data: PgData, versions: list[str]
) -> Iterator[AuditRow]:
    """Read the SQL script produced by pg_restore: structure, version, rows of every table; yield audit_logs."""
    table: Table = ("", "")
    columns: list[str] = []
    for item in read_script(lines):
        if isinstance(item, Copy):
            table, columns = item.target()
            if table in counts:
                raise Unreadable("the rows of one table are listed twice")
            counts[table] = 0
            data.copy(table, columns)
        elif isinstance(item, Statement):
            schema.feed(item)
            data.other(item)
        else:
            counts[table] += 1
            data.row(item)
            if table == ("public", "audit_logs"):
                row = dict(zip(columns, item.rstrip(b"\n").split(b"\t"), strict=True))
                # A missing column is reported by the schema check
                org, action, outcome, meta = (_copy_field(row.get(c, rb"\N")) for c in AUDIT_COLUMNS)
                yield org or "", action or "", outcome or "", meta
            elif table == ("public", "alembic_version"):
                versions.append(_copy_field(item.rstrip(b"\n")) or "")


def _read_pgdump[T](path: Path, options: list[str], use: Callable[[IO[bytes]], T]) -> T:
    """Pass the SQL text of the archive to `use`. Nothing is executed."""
    env, unreadable = {**os.environ, "LC_ALL": "C"}, ""
    with tempfile.TemporaryFile() as err:
        with subprocess.Popen(["pg_restore", *options, "-f", "-", str(path)], stdout=subprocess.PIPE, stderr=err, env=env) as proc:
            assert proc.stdout
            try:
                result = use(proc.stdout)
            except (ValueError, KeyError) as exc:
                unreadable = _explain(exc) if isinstance(exc, Unreadable) else type(exc).__name__
                with suppress(subprocess.TimeoutExpired):  # a killed program also leaves a cut line
                    proc.wait(1)
                ended = proc.poll()
                proc.kill()
        err.seek(0)
        message = err.read().decode(errors="replace")
    code = ended if unreadable else proc.returncode
    if code and code < 0:
        raise Unconfirmed(f"pg_restore was stopped by signal {-code} while reading the archive")
    if code and DUMP_DAMAGED.search(message):
        raise Damaged("pg_restore cannot read the PostgreSQL archive: it is damaged")
    if code:
        raise Unconfirmed(f"pg_restore could not read the archive (exit code {code}): {_hint(message)}")
    if unreadable:
        raise Damaged(f"PostgreSQL archive has unreadable text or rows: {unreadable}")
    return result


def _check_pgdump(path: Path, files: Files) -> tuple[Counts, str]:
    """Decompress and read every row (each data block has a checksum). Unlike `pg_restore --list` this sees damage outside the table of contents."""
    _need("pg_restore")
    counts: Counts = {}
    reader = PgSchema()
    versions: list[str] = []
    # Constraints follow the rows in the text, so the structure is read first
    with closing(_read_pgdump(path, ["--schema-only"], read_structure)) as data:
        # --clean only adds DROP statements to the text, so that they are read too
        rows = _read_pgdump(
            path, ["--clean", "--if-exists"], lambda text: list(_scan_pgdump(text, counts, reader, data, versions))
        )
        summary = _check_counts({name: n for (space, name), n in counts.items() if space == "public"})
        schema = reader.schema
        if not schema.get("audit_logs", {}).keys() >= set(AUDIT_COLUMNS):
            _check_schema(schema, versions, reader.behaviour)  # explains more than the link check below
        print(f"PostgreSQL archive content OK (read in full, not restored): {summary}, {_check_links(rows, files)}")
        _check_schema(schema, versions, reader.behaviour)
        problems, notes = data.counter_problems()
        hint = "See docs/OPERATIONS.md, unusable PostgreSQL copy"
        also = f". Also counters: {', '.join(problems)}" if problems else ""
        _damaged(f"Stored rows violate the keys of the database{also}. {hint}. Keys", data.key_problems(), NotRestorable)
        _damaged(f"New rows cannot be saved, PostgreSQL counters are wrong. {hint}. Counters", problems, NotReady)
        if notes:
            note(f"PostgreSQL counters: {', '.join(notes)}")
        return counts, ", ".join(sorted(data.unproven)[:10])


def check_content(root: Path, files: Files) -> tuple[Counts, str]:
    """Checks that need no database server. For PostgreSQL returns row counts and what only a restore can prove."""
    _check_blobs(files)
    present = [n for n in (SQLITE_NAME, PG_NAME) if n in files]
    if len(present) != 1:
        raise Damaged(f"Expected exactly one of {SQLITE_NAME}, {PG_NAME}, found {len(present)}")
    if present == [PG_NAME]:
        return _check_pgdump(root / PG_NAME, files)
    _check_sqlite(root / SQLITE_NAME, files)
    return {}, ""


# ---------------- Restore into a database ----------------
def _pg_connect(target: tuple[str, dict[str, str]]) -> Any:
    try:
        import psycopg
    except ImportError as exc:
        raise NotDone(f"psycopg is required for a live restore ({exc}). Use the project .venv or set PYTHON") from exc
    return psycopg.connect(
        target[0], password=target[1].get("PGPASSWORD"), connect_timeout=10, autocommit=True, application_name="opensolid-backup",
        client_encoding="UTF8",  # names are compared with the names in the archive
    )


def _pg_identity(target: tuple[str, dict[str, str]]) -> str | None:
    """The same for every address of one database. None: not known, then a trial restore is refused."""
    try:
        with _pg_connect(target) as conn:
            return _identity(conn)
    except Exception:  # pg_dump explains a source that cannot be reached
        return None


def _identity(conn: Any) -> str:
    query = "SELECT pg_postmaster_start_time()::timestamptz(6) AT TIME ZONE 'UTC', oid FROM pg_database WHERE datname = current_database()"
    return "/".join(map(str, conn.execute(query).fetchone()))


OWN = "n.nspname <> 'information_schema' AND n.nspname !~ '^pg_' AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = {0}.oid AND d.deptype = 'e')"
USED = f"SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE {OWN.format('c')}"
# Functions, types and event triggers left in the trial database can make a good archive fail
LITTER = (
    f"SELECT (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE {OWN.format('p')})"
    f" + (SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace WHERE {OWN.format('t')})"
    " + (SELECT count(*) FROM pg_event_trigger)"
)


def _restore_pg(dump: Path, variable: str, url: str, counts: Counts, files: Files, origin: str = "") -> None:
    """Restore into an empty database that is not `origin`. Damaged only if the archive itself is certainly the cause."""
    target = pg_target(url)
    if not target:
        raise NotDone(f"{variable} must be a postgresql:// URL")
    try:
        conn = _pg_connect(target)
    except NotDone:
        raise
    except Exception as exc:
        raise NotDone(f"{variable} is not available: {_explain(exc)}") from exc
    with closing(conn):
        try:
            if origin == "unknown":
                raise NotDone(f"{variable} was not used: it could not be compared with the source database")
            if origin and origin == _identity(conn):
                raise NotDone(f"{variable} is the source database itself, so it is not empty. Nothing was changed")
            if conn.execute(USED).fetchone()[0]:
                raise NotDone(f"{variable} is not empty. Nothing was changed. Create a new empty database for each check")
            # A restore in progress is invisible until it is committed: another check, or the rest of a killed one
            mine = conn.execute("SELECT pg_try_advisory_lock(%s)", (TRIAL_LOCK,)).fetchone()[0]
            if not mine or conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
                " AND usesysid IS NOT NULL AND application_name <> 'opensolid-backup'"
            ).fetchone()[0]:
                raise NotDone(f"{variable} is in use by another connection. Create a new empty database for each check")
            litter, server = conn.execute(LITTER).fetchone()[0], conn.info.server_version // 10000
        except NotDone:
            raise
        except Exception as exc:
            raise NotDone(f"{variable} could not be examined: {_explain(exc)}") from exc

        options = ["--exit-on-error", "--no-owner", "--no-privileges"]
        cmd = ["pg_restore", "--single-transaction", *options, "-d", target[0], str(dump)]
        res = subprocess.run(cmd, env=target[1], stderr=subprocess.PIPE, check=False)
        if res.returncode:
            unclear = f"the server of {variable} did not complete the restore, this says nothing about the archive"
            if res.returncode < 0:
                raise Unconfirmed(f"{unclear}: pg_restore was stopped by signal {-res.returncode}")
            if litter:
                raise Unconfirmed(f"{unclear}: that database has functions, types or event triggers of its own. Create a new one")
            state, line = _replay_error(dump, options, target)
            if not state:
                raise Unconfirmed(f"{unclear}: the error did not happen again or has no code")
            if not ARCHIVE_ERROR.fullmatch(state):
                raise Unconfirmed(f"{unclear}: PostgreSQL error {state}")
            made, name = _dump_entry(dump, options, line)
            if made != server:
                raise Unconfirmed(f"{unclear}: PostgreSQL error {state}, and its version {server} is not the version of the source ({made})")
            raise NotRestorable(
                f"PostgreSQL refuses {name} with error {state}, twice. Repair this object in the database, see docs/OPERATIONS.md"
            )
        try:
            restored = _count_restored(conn, variable, counts)
            rows = conn.execute("SELECT org_id, action, outcome, meta::text FROM public.audit_logs").fetchall()
        except Unconfirmed:
            raise
        except Exception as exc:
            raise Unconfirmed(f"the restored database in {variable} could not be read: {_explain(exc)}") from exc
    _damaged(
        "Restored row counts differ from the archive",
        (f"{shown_table(t)}: {restored[t]} instead of {n}" for t, n in counts.items() if restored[t] != n),
    )
    links = _check_links(rows, files)
    print(f"PostgreSQL live restore OK: tables={len(counts)}, rows={sum(restored.values())}, {links}")


# Every ordinary table that holds rows, with the tables of extensions marked: pg_dump copies only some of those
RESTORED = (
    "SELECT n.nspname, c.relname, EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e')"
    " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE c.relkind = 'r' AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
)


def _count_restored(conn: Any, variable: str, counts: Counts) -> Counts:
    """Rows of every restored table. The names come from the catalog of the restored database and never from the archive;
    the list in the archive must be the same, otherwise something was read wrongly and nothing is confirmed."""
    from psycopg import sql

    conn.execute("SET default_transaction_read_only = on")
    conn.execute("SET row_security = off")  # an error instead of hidden rows
    found = {(space, name): extension for space, name, extension in conn.execute(RESTORED).fetchall()}
    lost = counts.keys() - found.keys()
    more = {t for t, extension in found.items() if not extension} - counts.keys()
    if lost or more:
        raise Unconfirmed(
            f"the tables restored in {variable} are not the tables read from the archive:"
            f" {len(lost)} not restored, {len(more)} not expected"
        )
    # ONLY: the rows of child tables are counted in their own tables, as in the archive
    query = sql.SQL("SELECT count(*) FROM ONLY {}")
    return {t: conn.execute(query.format(sql.Identifier(*t))).fetchone()[0] for t in counts}


def _replay_error(dump: Path, options: list[str], target: tuple[str, dict[str, str]]) -> tuple[str, int]:
    """(error code, line of the script), or no code. pg_restore shows only a translated text with stored rows in it,
    so psql repeats the restore, shows the code alone and rolls back."""
    if not shutil.which("psql"):
        return "", 0
    ask = ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=sqlstate", "-c", "BEGIN", "-f", "-", "-c", "ROLLBACK"]
    with (
        subprocess.Popen([*_script(dump), *options], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as text,
        subprocess.Popen([*ask, "-d", target[0]], env=target[1], stdin=text.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as psql,
    ):
        assert text.stdout and psql.stderr
        text.stdout.close()  # so that pg_restore stops together with psql
        try:
            message = psql.stderr.read().decode(errors="replace")
            psql.wait()
        except BaseException:
            psql.kill()
            text.kill()
            raise
    error = re.search(r"^psql:<stdin>:(\d+): .*:  ([0-9A-Z]{5})$", message, re.M)
    return (error[2], int(error[1])) if psql.returncode == 3 and error else ("", 0)


def _script(dump: Path) -> list[str]:
    return ["pg_restore", "--verbose", "-f", "-", str(dump)]  # --verbose adds the number of every entry


def _dump_entry(dump: Path, options: list[str], failed: int) -> tuple[int, str]:
    """(major version of the source server, kind and name of the object at this line). The name comes from the table of
    contents by the number of the entry, so a text that looks like an entry cannot get into the message."""
    reader = Reader()  # a row or a comment on an object may contain a line that looks like the number of an entry
    with subprocess.Popen([*_script(dump), *options], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as text:
        assert text.stdout
        for _number, line in zip(range(failed), text.stdout, strict=False):
            for _item in reader.feed(line):
                pass
    listing = subprocess.run(["pg_restore", "--list", str(dump)], env={**os.environ, "LC_ALL": "C"}, capture_output=True, check=False)
    contents = listing.stdout.decode(errors="replace")
    made = re.search(r"^;\s+Dumped from database version: (\d+)", contents, re.M)
    name = re.search(rf"^{reader.entry}; \d+ \d+ (.+) \S+$", contents, re.M) if reader.entry else None
    return int(made[1]) if made else 0, one_line(name[1]) if name else "an object"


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
        name = type(exc).__name__
        if name in ("OperationalError", "InterfaceError", "MemoryError"):  # connection, resources
            raise Unconfirmed(f"scripts/check_links.py did not finish: {name}") from exc
        raise Damaged(f"scripts/check_links.py could not read the restored database: {name}") from exc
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
    real = archive.resolve()  # a new backup may switch latest.tar.gz during the check
    if WINDOWS and real.name == "latest.tar.gz" and (named := _link_target(real)):
        real = real.with_name(named)
    if not _check_sidecar(archive, real):
        limits.append(f"no {archive.name}.sha256 next to the archive, so a changed archive may go unnoticed")
    with tempfile.TemporaryDirectory(prefix="opensolid-restore-") as tmp:
        root = Path(tmp)
        files = _extract(real, root)
        _check_manifest(root, files)
        counts, unproven = check_content(root, files)
        if SQLITE_NAME in files:
            if verify_url:
                note("VERIFY_DATABASE_URL is ignored, this is a SQLite backup")
            _report_assembly_links(f"sqlite:///{root / SQLITE_NAME}")
        elif verify_url:
            _restore_pg(root / PG_NAME, "VERIFY_DATABASE_URL", verify_url, counts, files)
            _report_assembly_links(re.sub(r"^postgres(ql)?(\+\w+)?:", "postgresql+psycopg:", verify_url))
        else:
            limits.append(
                "the PostgreSQL archive was read but NOT restored: keys, references and counters are consistent, restorability is unproven"
                f"{f' (not decided by reading: {unproven})' if unproven else ''}."
                " Set VERIFY_DATABASE_URL to a new empty database for a full check"
            )
    if limits:
        print(f"OPS-12 restore drill LIMITED for {archive}: {'; '.join(limits)}.")
        return 3
    print(f"OPS-12 restore drill PASSED for {archive}")
    return 0


def _stop(number: int, _frame: Any) -> None:
    sys.exit(128 + number)


def main(argv: list[str]) -> int:
    # So that temporary copies are removed
    for number in (signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        if signal.getsignal(number) != signal.SIG_IGN:  # nohup
            signal.signal(number, _stop)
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
    except Unconfirmed as exc:
        print(f"OPS-12 NOT CONFIRMED: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"OPS-12 NOT DONE: {_explain(exc)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
