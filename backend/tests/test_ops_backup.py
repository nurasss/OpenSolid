"""ops/backup.sh and ops/restore_verify.sh: a damaged or incomplete copy is never reported as good (OPS-12).

PostgreSQL cases need an administrator URL of a disposable server in OPS_TEST_PG_URL and postgresql-client.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.db import session as db_sess
from app.db.models import AuditLog
from app.db.session import Base, configure_database
from app.services.seed_service import seed_demo_project
from app.services.storage_service import store_blob

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("backup_tool", ROOT / "ops" / "backup_tool.py")
assert _spec and _spec.loader
backup_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup_tool)
schema_check = sys.modules["schema_check"]
PG_ADMIN = os.environ.get("OPS_TEST_PG_URL", "")
needs_pg = pytest.mark.skipif(
    not PG_ADMIN or not shutil.which("pg_dump"), reason="needs OPS_TEST_PG_URL and postgresql-client"
)
Mutation = Callable[[Path], None]


def _run(script: str, *args: str, cwd: Path = ROOT, **env: str) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        pytest.skip("ops backup scripts need Linux or macOS (bash, file locks); Windows copies are stage 4 (SLD-OPS-WIN)")
    base = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "OPENSOLID_DATA_DIR", "BACKUP_DIR")}
    return subprocess.run(
        ["bash", str(ROOT / "ops" / script), *args],
        cwd=cwd, env={"PYTHON": sys.executable, **base, **env}, capture_output=True, text=True, check=False,
    )


def _fill(url: str, data: Path) -> str:
    """Demo project plus one recorded export and one attachment nobody refers to. Returns the export digest."""
    previous = db_sess.engine.url.render_as_string(hide_password=False)
    configure_database(url)
    try:
        Base.metadata.create_all(bind=db_sess.engine)
        blob = store_blob("org_local", b"ISO-10303-21; synthetic \xd0\x96\n" * 50, data)
        store_blob("org_b", b"unreferenced", data)
        with db_sess.SessionLocal() as db:
            seed_demo_project(db)
            db.add(AuditLog(
                org_id="org_local", actor_id="u", actor_role="admin", action="part.export.step", target_type="artifact",
                target_id="part_plate_01", trace_id="t", outcome="ok",
                meta={"format": "step", "sha256": blob["sha256"], "byteLength": blob["byteLength"], "n": 'tab\t"\\ Ж'},
            ))
            db.commit()
    finally:
        configure_database(previous)
    return str(blob["sha256"])


def _backup(out: Path, **env: str) -> Path:
    res = _run("backup.sh", BACKUP_DIR=str(out), **env)
    assert res.returncode == 0, res.stderr
    return (out / "latest.tar.gz").resolve()


def _repack(archive: Path, out: Path, mutate: Mutation, manifest: bool = True, sidecar: bool = False) -> Path:
    """Change the unpacked copy and pack it like the pre-fix backup.sh did (absolute path in .sha256)."""
    tree = out / "tree"
    with tarfile.open(archive) as tar:
        tar.extractall(tree, filter="data")
    mutate(tree)
    if manifest:
        files = sorted(p for p in tree.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256")
        (tree / "MANIFEST.sha256").write_text(
            "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  ./{p.relative_to(tree)}\n" for p in files)
        )
    res = out / "copy.tar.gz"
    with tarfile.open(res, "w:gz") as tar:
        tar.add(tree, arcname=".")
    source = res if sidecar else archive  # the stale checksum of the untouched archive
    Path(f"{res}.sha256").write_text(f"{hashlib.sha256(source.read_bytes()).hexdigest()}  {res}\n")
    return res


def _flip(path: Path) -> None:
    raw = bytearray(path.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    path.write_bytes(raw)


def _flip_data(dump: Path) -> None:
    """Damage a compressed data block. The first half of a small dump is only the table of contents."""
    raw = bytearray(dump.read_bytes())
    raw[raw.rindex(b"\x78\x9c") + 6] ^= 0xFF
    dump.write_bytes(raw)


@pytest.fixture(scope="module")
def sqlite_copy(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, str]:
    """(data directory, archive, digest of the recorded export)"""
    data = tmp_path_factory.mktemp("src")
    digest = _fill(f"sqlite:///{data / 'opensolid.db'}", data)
    return data, _backup(tmp_path_factory.mktemp("bak"), OPENSOLID_DATA_DIR=str(data)), digest


# ---------------- Verification ----------------
def test_intact_copies_of_both_generations_pass(sqlite_copy, tmp_path: Path) -> None:
    _data, archive, _digest = sqlite_copy
    res = _run("restore_verify.sh", str(archive))
    assert res.returncode == 0, res.stderr
    assert "PASSED" in res.stdout and "1 attachment(s) have no reference" in res.stdout
    old = _repack(archive, tmp_path, lambda t: None, sidecar=True)
    assert _run("restore_verify.sh", str(old)).returncode == 0
    Path(f"{old}.sha256").unlink()
    res = _run("restore_verify.sh", str(old))
    assert res.returncode == 3 and "no copy.tar.gz.sha256" in res.stdout and "PASSED" not in res.stdout


@pytest.mark.parametrize("sidecar", [False, True], ids=["stale_sha256", "recomputed_sha256"])
@pytest.mark.parametrize("case", ["C5_blob_changed", "C7_blob_removed", "C9_extra_file", "no_database"])
def test_damaged_copy_fails(sqlite_copy, tmp_path: Path, case: str, sidecar: bool) -> None:
    _data, archive, digest = sqlite_copy

    def mutate(tree: Path) -> None:
        blob = tree / "blobs" / "org_local" / digest
        {
            "C5_blob_changed": lambda: _flip(blob),
            "C7_blob_removed": blob.unlink,
            "C9_extra_file": lambda: (tree / "blobs" / "extra.bin").write_bytes(b"x"),
            "no_database": (tree / "opensolid.db").unlink,
        }[case]()

    bad = _repack(archive, tmp_path, mutate, manifest=case != "C9_extra_file", sidecar=sidecar)
    res = _run("restore_verify.sh", str(bad))
    assert res.returncode == 1, res.stdout + res.stderr
    assert "PASSED" not in res.stdout


def test_link_and_truncation_fail(sqlite_copy, tmp_path: Path) -> None:
    _data, archive, digest = sqlite_copy

    def to_link(tree: Path) -> None:
        blob = tree / "blobs" / "org_local" / digest
        blob.unlink()
        blob.symlink_to("/etc/hostname")

    assert _run("restore_verify.sh", str(_repack(archive, tmp_path, to_link, sidecar=True))).returncode == 1
    cut = tmp_path / "cut.tar.gz"
    cut.write_bytes(archive.read_bytes()[:-6])  # all files are there, the gzip checksum is not
    assert _run("restore_verify.sh", str(cut)).returncode == 1


# ---------------- Backup ----------------
def test_sqlite_source_is_taken_from_database_url(sqlite_copy, tmp_path: Path) -> None:
    data, _archive, _digest = sqlite_copy
    work = tmp_path / "other dir"
    shutil.copytree(data, work)
    (work / "opensolid.db").rename(work / "my base.db")
    with sqlite3.connect(work / "my base.db") as conn:
        conn.execute("UPDATE projects SET name = 'chosen'")
    env = {"OPENSOLID_DATA_DIR": str(data)}
    for i, url in enumerate((f"sqlite:///{work}/my base.db", "sqlite+pysqlite:///my base.db?timeout=5")):
        res = _run("backup.sh", cwd=work, DATABASE_URL=url, BACKUP_DIR=str(tmp_path / f"b{i}"), **env)
        assert res.returncode == 0, res.stderr
        with tarfile.open(tmp_path / f"b{i}" / "latest.tar.gz") as tar:
            tar.extractall(tmp_path / f"x{i}", filter="data")
        with sqlite3.connect(tmp_path / f"x{i}" / "opensolid.db") as conn:
            assert conn.execute("SELECT DISTINCT name FROM projects").fetchall() == [("chosen",)]
    for url in (f"sqlite:///{work}/absent.db", "sqlite://", "mysql://u:hidden@h/db"):
        res = _run("backup.sh", DATABASE_URL=url, BACKUP_DIR=str(tmp_path / "none"), **env)
        assert res.returncode == 2 and "hidden" not in res.stderr
    assert not (tmp_path / "none").exists() and not (work / "absent.db").exists()


def test_missing_database_is_not_replaced_by_demo(tmp_path: Path) -> None:
    env = {"OPENSOLID_DATA_DIR": str(tmp_path / "data"), "BACKUP_DIR": str(tmp_path / "bak")}
    assert _run("backup.sh", **env).returncode == 2
    assert not list(tmp_path.iterdir())
    res = _run("backup.sh", OPENSOLID_BACKUP_SEED_DEMO="1", **{**env, "OPENSOLID_DATA_DIR": str(tmp_path)})
    assert res.returncode == 0 and "demo database" in res.stdout, res.stderr


def test_relative_directory_and_unusual_names(sqlite_copy, tmp_path: Path) -> None:
    data, _archive, _digest = sqlite_copy
    shutil.copytree(data / "blobs", tmp_path / "disk")
    source = tmp_path / "src dir"
    source.mkdir()
    shutil.copy(data / "opensolid.db", source)
    (source / "blobs").symlink_to(tmp_path / "disk")  # attachments on another disk
    for name in ("with space.bin", "line\nbreak\\.bin", ".tmp_unfinished"):
        (tmp_path / "disk" / "org_b" / name).write_bytes(b"x")
    res = _run("backup.sh", cwd=tmp_path, OPENSOLID_DATA_DIR="src dir", BACKUP_DIR="rel out")
    assert res.returncode == 0, res.stderr
    (tmp_path / "rel out").rename(tmp_path / "moved")
    latest = tmp_path / "moved" / "latest.tar.gz"
    res = _run("restore_verify.sh", str(latest))
    assert res.returncode == 0 and "attachments=4, linked=1" in res.stdout, res.stdout + res.stderr
    sidecar = f"{latest.resolve()}.sha256"
    subprocess.run(["sha256sum", "-c", sidecar], cwd=latest.parent, check=True)
    with tarfile.open(latest) as tar:
        tar.extractall(tmp_path / "x", filter="data")
    subprocess.run(["sha256sum", "--strict", "-c", "MANIFEST.sha256"], cwd=tmp_path / "x", check=True)
    assert not list((tmp_path / "x").rglob(".tmp_*"))


def test_incomplete_source_is_kept_but_reported(sqlite_copy, tmp_path: Path) -> None:
    data, _archive, digest = sqlite_copy
    shutil.copytree(data, tmp_path / "src")
    env = {"OPENSOLID_DATA_DIR": str(tmp_path / "src"), "BACKUP_DIR": str(tmp_path / "bak")}
    good = _backup(tmp_path / "bak", OPENSOLID_DATA_DIR=env["OPENSOLID_DATA_DIR"])
    (tmp_path / "src" / "blobs" / "org_local" / digest).unlink()
    res = _run("backup.sh", **env)
    assert res.returncode == 1 and "INCOMPLETE" in res.stderr
    assert len(list((tmp_path / "bak").glob("opensolid-backup-*.tar.gz"))) == 2
    assert (tmp_path / "bak" / "latest.tar.gz").resolve() == good


def test_interpreter_is_checked(tmp_path: Path) -> None:
    res = _run("backup.sh", PYTHON=str(tmp_path / "absent"), BACKUP_DIR=str(tmp_path / "bak"))
    assert res.returncode == 2 and "Python 3.12+" in res.stderr


# ---------------- PostgreSQL ----------------
@pytest.fixture(scope="module")
def new_db() -> Iterator[Callable[[], str]]:
    """Creates empty databases with a password that needs percent-encoding, drops them afterwards."""
    admin = create_engine(make_url(PG_ADMIN).set(drivername="postgresql+psycopg"), isolation_level="AUTOCOMMIT")
    role = f"ops_test_{uuid.uuid4().hex[:8]}"
    names: list[str] = []

    def create() -> str:
        names.append(f"{role}_{len(names)}")
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{names[-1]}" OWNER "{role}"'))
        url = make_url(PG_ADMIN).set(drivername="postgresql+psycopg", username=role, password="p@s:s/%", database=names[-1])
        return url.render_as_string(hide_password=False)

    with admin.connect() as conn:
        conn.execute(text(f"CREATE ROLE \"{role}\" LOGIN PASSWORD 'p@s:s/%'"))
    yield create
    with admin.connect() as conn:
        for name in names:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'DROP ROLE "{role}"'))
    admin.dispose()


@pytest.fixture(scope="module")
def pg_copy(new_db, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    data, url = tmp_path_factory.mktemp("pgsrc"), new_db()
    digest = _fill(url, data)
    env = {"DATABASE_URL": url, "OPENSOLID_DATA_DIR": str(data), "BACKUP_TRIAL_DATABASE_URL": new_db()}
    return _backup(tmp_path_factory.mktemp("pgbak"), **env), digest


@needs_pg
def test_pg_limited_and_full_checks_are_different(pg_copy, new_db) -> None:
    archive, _digest = pg_copy
    res = _run("restore_verify.sh", str(archive))
    assert res.returncode == 3, res.stdout + res.stderr
    assert "LIMITED" in res.stdout and "PASSED" not in res.stdout
    for scheme in ("postgresql+psycopg://", "postgresql://"):
        url = new_db().replace("postgresql+psycopg://", scheme)
        res = _run("restore_verify.sh", str(archive), VERIFY_DATABASE_URL=url)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "live restore OK" in res.stdout and "PASSED" in res.stdout and "linked=1" in res.stdout
    # The database is in use now: it must not be overwritten
    res = _run("restore_verify.sh", str(archive), VERIFY_DATABASE_URL=url)
    assert res.returncode == 2 and "not empty" in res.stderr


@needs_pg
@pytest.mark.parametrize("case", ["P2_dump_data_changed", "P4_blob_changed", "blob_removed"])
@pytest.mark.parametrize("full", [False, True], ids=["limited", "full"])
def test_pg_damaged_copy_fails(pg_copy, new_db, tmp_path: Path, case: str, full: bool) -> None:
    archive, digest = pg_copy

    def mutate(tree: Path) -> None:
        blob = tree / "blobs" / "org_local" / digest
        {
            "P2_dump_data_changed": lambda: _flip_data(tree / "opensolid.pgdump"),
            "P4_blob_changed": lambda: _flip(blob),
            "blob_removed": blob.unlink,
        }[case]()

    bad = _repack(archive, tmp_path, mutate, sidecar=True)
    env = {"VERIFY_DATABASE_URL": new_db()} if full else {}
    res = _run("restore_verify.sh", str(bad), **env)
    assert res.returncode == 1, res.stdout + res.stderr


@needs_pg
@pytest.mark.parametrize("full", [False, True], ids=["limited", "full"])
def test_pg_changed_schema_never_passes_without_original_checksum(pg_copy, new_db, tmp_path: Path, full: bool) -> None:
    """The table of contents has no checksum: the old .sha256 reveals the change, without it the result is limited."""
    archive, _digest = pg_copy
    bad = _repack(archive, tmp_path, lambda tree: _flip(tree / "opensolid.pgdump"))
    env = {"VERIFY_DATABASE_URL": new_db()} if full else {}
    assert _run("restore_verify.sh", str(bad), **env).returncode == 1
    Path(f"{bad}.sha256").unlink()
    res = _run("restore_verify.sh", str(bad), **env)
    assert res.returncode in (1, 3) and "PASSED" not in res.stdout, res.stdout + res.stderr
