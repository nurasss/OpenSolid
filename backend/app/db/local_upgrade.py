"""Bringing the local SQLite database of the desktop application to the schema of this release.

The database in use is never altered in place. It is first copied to backups/ and the copy is proven, then a second
copy is migrated and checked, and only a finished result replaces the original in one rename. A failure or a power
cut at any earlier moment leaves the original as it was.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from app.db import models  # noqa: F401  (registers the tables)
from app.db.session import Base

_BACKEND = Path(__file__).resolve().parents[2]
DB_NAME = "opensolid.db"


class UpgradeError(RuntimeError):
    """The data cannot be used by this release. Nothing has been changed."""


def _config(database: Path) -> Config:
    config = Config()
    config.set_main_option("script_location", str(_BACKEND / "alembic"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database.as_posix()}".replace("%", "%%"))
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(_config(Path(DB_NAME))).get_current_head()
    assert head is not None
    return head


def _tables(conn: sqlite3.Connection) -> list[str]:
    query = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite~_%' ESCAPE '~'"
    return [row[0] for row in conn.execute(query)]


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _rows(conn: sqlite3.Connection) -> dict[str, int]:
    return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in _tables(conn) if t != "alembic_version"}


def _check(conn: sqlite3.Connection, what: str) -> None:
    result = [row[0] for row in conn.execute("PRAGMA integrity_check")]
    if result != ["ok"]:
        raise UpgradeError(f"{what} is damaged: {result[0]}")


def recorded_revision(database: Path) -> tuple[str | None, bool]:
    """(revision, recorded). Without a record the revision is read from the columns; None means an empty database."""
    with closing(sqlite3.connect(database)) as conn:
        tables = _tables(conn)
        if not tables:
            return None, False
        if "alembic_version" in tables and (row := conn.execute("SELECT version_num FROM alembic_version").fetchone()):
            return row[0], True
        if "artifacts" not in tables:
            raise UpgradeError(f"{database} is not an OpenSolid database.")
        artifacts = _columns(conn, "artifacts")
        if "confirmed_contour_data" not in artifacts:
            return "0001_initial_schema", False
        if "snapshot_version" not in artifacts or not {"max_attempts", "worker_id", "lease_until"} <= _columns(conn, "jobs"):
            return "0002_v1_1_contour_data", False
        return "0003_v1_2_schema_upgrade", False


def _copy(source: Path, target: Path) -> None:
    """A consistent copy through SQLite itself, so committed pages still in the write-ahead log come along."""
    with closing(sqlite3.connect(source, timeout=30)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def _proven_backup(database: Path, folder: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = folder / "backups" / f"before-upgrade-{stamp}" / DB_NAME
    target.parent.mkdir(parents=True)
    _copy(database, target)
    with closing(sqlite3.connect(database)) as src, closing(sqlite3.connect(target)) as dst:
        _check(dst, "The backup copy")
        if _rows(dst) != _rows(src):
            raise UpgradeError("The backup copy does not hold the same rows as the database.")
    return target


def _migrate(staging: Path, revision: str | None, recorded: bool) -> None:
    config = _config(staging)
    if revision is not None and not recorded:
        command.stamp(config, revision)
    command.upgrade(config, "head")
    with closing(sqlite3.connect(staging)) as conn:
        _check(conn, "The migrated database")
        for table in Base.metadata.sorted_tables:
            if missing := {c.name for c in table.columns} - _columns(conn, table.name):
                raise UpgradeError(f"Migration left '{table.name}' without {', '.join(sorted(missing))}.")


def _leave_wal(database: Path) -> None:
    """Fold the write-ahead log into the file. A log left beside a replaced database would be applied to the new one."""
    with closing(sqlite3.connect(database, timeout=5)) as conn:
        mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    if mode != "delete" or any(Path(f"{database}{suffix}").exists() for suffix in ("-wal", "-shm")):
        raise UpgradeError("The database is open in another program. Close it and start OpenSolid again.")


def _import_legacy(data_dir: Path, legacy: Path) -> None:
    """Copy the data of an older installation. The old folder is only read and stays where it is."""
    with tempfile.TemporaryDirectory(dir=data_dir) as work:
        for suffix in ("", "-wal"):
            if Path(f"{legacy / DB_NAME}{suffix}").is_file():
                shutil.copyfile(f"{legacy / DB_NAME}{suffix}", Path(work) / f"{DB_NAME}{suffix}")
        staging = Path(work) / "import.db"
        _copy(Path(work) / DB_NAME, staging)
        with closing(sqlite3.connect(staging)) as conn:
            _check(conn, f"The database in {legacy}")
        for blob in sorted((legacy / "blobs").glob("*/*")):
            target = data_dir / "blobs" / blob.parent.name / blob.name
            if target.exists() or not blob.is_file():
                continue
            content = blob.read_bytes()
            if len(blob.name) == 64 and hashlib.sha256(content).hexdigest() != blob.name:
                raise UpgradeError(f"Attachment {blob} is damaged.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.with_suffix(".part").write_bytes(content)
            os.replace(target.with_suffix(".part"), target)
        os.replace(staging, data_dir / DB_NAME)  # last: until now a repeated start imports again


def prepare(data_dir: Path, legacy_dirs: list[Path] | None = None) -> Path:
    """Return the database of data_dir at the current schema. The caller holds the lock of the folder."""
    data_dir.mkdir(parents=True, exist_ok=True)
    database = data_dir / DB_NAME
    if not database.exists():
        for legacy in legacy_dirs or []:
            if (legacy / DB_NAME).is_file() and legacy.resolve() != data_dir.resolve():
                _import_legacy(data_dir, legacy)
                break

    exists = database.is_file() and database.stat().st_size > 0
    try:
        revision, recorded = recorded_revision(database) if exists else (None, False)
    except sqlite3.DatabaseError as exc:
        raise UpgradeError(f"{database} cannot be read: {exc}") from exc
    head = head_revision()
    if recorded and revision == head:
        return database
    known = {s.revision for s in ScriptDirectory.from_config(_config(database)).walk_revisions()}
    if revision is not None and revision not in known:
        raise UpgradeError("The data was written by a newer OpenSolid. Install that version or a later one.")

    staging = data_dir / f"{DB_NAME}.upgrading"
    for leftover in data_dir.glob(f"{DB_NAME}.upgrading*"):
        leftover.unlink()
    try:
        if revision is not None:
            _proven_backup(database, data_dir)
            _copy(database, staging)
        _migrate(staging, revision, recorded)
        if exists:
            _leave_wal(database)
        os.replace(staging, database)
    except UpgradeError:
        raise
    except Exception as exc:
        raise UpgradeError(f"The data could not be upgraded ({type(exc).__name__}). The database is unchanged.") from exc
    finally:
        for leftover in data_dir.glob(f"{DB_NAME}.upgrading*"):
            leftover.unlink()
    return database
