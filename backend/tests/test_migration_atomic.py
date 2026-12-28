"""An interrupted SQLite migration leaves the old database intact, a half-migrated one never passes (SLD-MIG-ATOMIC).

The check with the real v1.0 application needs its source tree (commit 5bde5d3) in OPENSOLID_V10_TREE.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
from test_diagnose_0003 import _snapshot, v10  # noqa: F401
from test_migrations import _alembic
from test_ops_backup import _run, schema_check

BACKEND = Path(__file__).resolve().parents[1]
V10_TREE = os.environ.get("OPENSOLID_V10_TREE", "")
REVISIONS = [step for step, _added in schema_check.SCHEMA_STEPS]
R1, R2, R3, R4 = REVISIONS

# Statements that the old upgrade committed one by one, in this order
DDL = {
    R1: ["ALTER TABLE artifacts ADD COLUMN confirmed_contour_data JSON"],
    R2: [
        "ALTER TABLE artifacts ADD COLUMN snapshot_version INTEGER DEFAULT '1' NOT NULL",
        "ALTER TABLE jobs ADD COLUMN max_attempts INTEGER DEFAULT '3' NOT NULL",
        "ALTER TABLE jobs ADD COLUMN worker_id VARCHAR(128)",
        "ALTER TABLE jobs ADD COLUMN lease_until DATETIME",
    ],
    R3: [
        "CREATE TABLE conflict_contexts (conflict_id VARCHAR(64) NOT NULL, org_id VARCHAR(64) NOT NULL,"
        " project_id VARCHAR(64) NOT NULL, author_id VARCHAR(64) NOT NULL, base_snapshot_version INTEGER,"
        " server_snapshot_version INTEGER NOT NULL, PRIMARY KEY (conflict_id),"
        " FOREIGN KEY(conflict_id) REFERENCES conflicts (conflict_id) ON DELETE CASCADE)",
        "CREATE INDEX ix_conflict_contexts_org_id ON conflict_contexts (org_id)",
    ],
}
PARTIAL = [(rev, n) for rev, ddl in DDL.items() for n in range(1, len(ddl) + 1)]

# Every kind of change made by 0002-0004, the last one is the last statement of the whole upgrade
MARKERS = [
    "ADD COLUMN confirmed_contour_data",
    "ADD COLUMN snapshot_version",
    "ADD COLUMN lease_until",
    "INSERT INTO revisions",
    "migration.0003.demo_repair",
    "CREATE TABLE conflict_contexts",
    "ix_conflict_contexts_author_id",
    f"SET version_num='{R4}'",
]

# Runs Alembic and stops right after a statement: by SIGKILL, or by an error raised inside the migration
INTERRUPT = """
import os, signal, sys
from alembic.config import main
from sqlalchemy import event
from sqlalchemy.engine import Engine

how, marker, *command = sys.argv[1:]

@event.listens_for(Engine, "after_cursor_execute")
def stop(conn, cursor, statement, parameters, context, executemany):
    if marker in f"{statement} {parameters}":
        if how == "kill":
            os.kill(os.getpid(), signal.SIGKILL)
        raise RuntimeError("synthetic interruption")

main(argv=["-c", "alembic.ini", *command])
"""


def _python(code: str, *args: str, cwd: Path = BACKEND, **env: str) -> subprocess.CompletedProcess[str]:
    path = os.pathsep.join(p for p in (str(cwd), os.environ.get("PYTHONPATH", "")) if p)
    base = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    return subprocess.run(
        [sys.executable, "-c", code, *args], cwd=cwd, env={**base, "PYTHONPATH": path, **env},
        capture_output=True, text=True, check=False,
    )


def _interrupt(db: Path, how: str, marker: str, *command: str) -> None:
    if how == "kill" and os.name == "nt":
        pytest.skip("Windows has no SIGKILL")
    res = _python(INTERRUPT, how, marker, *command, DATABASE_URL=f"sqlite:///{db}")
    if how == "kill":
        assert res.returncode == -signal.SIGKILL, res.stderr
    else:
        assert res.returncode == 1 and "synthetic interruption" in res.stderr, res.stderr


def _dump(db: Path) -> list[str]:
    """Complete schema and data."""
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        return list(conn.iterdump())
    finally:
        conn.close()


def _columns(db: Path) -> dict[str, set[tuple[Any, ...]]]:
    conn = sqlite3.connect(db)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {
            t: {r[1:] for r in conn.execute(f"PRAGMA table_info({t})")}
            | {("index", r[1]) for r in conn.execute(f"PRAGMA index_list({t})")}
            for t in tables
        }
    finally:
        conn.close()


def _version(db: Path) -> str:
    conn = sqlite3.connect(db)
    try:
        return str(conn.execute("SELECT version_num FROM alembic_version").fetchone()[0])
    finally:
        conn.close()


def _backup(data: Path, out: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    res = _run("backup.sh", OPENSOLID_DATA_DIR=str(data), BACKUP_DIR=str(out))
    return res, max(out.glob("opensolid-backup-*.tar.gz"))


def _copies_pass(data: Path, out: Path) -> Path:
    res, archive = _backup(data, out)
    assert res.returncode == 0, res.stderr
    res = _run("restore_verify.sh", str(archive))
    assert res.returncode == 0 and "PASSED" in res.stdout, res.stdout + res.stderr
    return archive


def _unpack(archive: Path, target: Path) -> Path:
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter="data")
    return target


@pytest.fixture()
def data(v10: Path, tmp_path: Path) -> Path:  # noqa: F811
    """Data directory with the untouched v1.0 demo at 0001 and an attachment."""
    folder = tmp_path / "data"
    blobs = folder / "blobs" / "org_local"
    blobs.mkdir(parents=True)
    (blobs / hashlib.sha256(b"drawing").hexdigest()).write_bytes(b"drawing")
    shutil.copy(v10, folder / "opensolid.db")
    _alembic(folder / "opensolid.db", "downgrade", R1)
    return folder


@pytest.fixture(scope="module")
def clean(v10: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:  # noqa: F811
    """The same demo after an upgrade that nothing interrupted."""
    db = Path(shutil.copy(v10, tmp_path_factory.mktemp("clean") / "clean.db"))
    _alembic(db, "upgrade", "head")
    return db


# ---------------- Interruption of the current upgrade ----------------
@pytest.mark.parametrize("how", ["error", "kill"])
@pytest.mark.parametrize("marker", MARKERS)
def test_interrupted_upgrade_changes_nothing(data: Path, tmp_path: Path, marker: str, how: str) -> None:
    db = data / "opensolid.db"
    before = _dump(db)
    _interrupt(db, how, marker, "upgrade", "head")
    # Copy first: after SIGKILL nothing has opened the database yet, its journal is still there
    archive = _copies_pass(data, tmp_path / "bak")
    assert _dump(_unpack(archive, tmp_path / "restored") / "opensolid.db") == before
    assert _dump(db) == before
    if marker != MARKERS[-1]:
        return  # the database equals the original, so one repeated upgrade per kind of interruption is enough
    _alembic(db, "upgrade", "head")
    after = _dump(db)
    assert _version(db) == R4
    assert _snapshot(db)["occurrences"][3]["partId"] == "part_plate_02"
    _alembic(db, "upgrade", "head")
    assert _dump(db) == after
    _copies_pass(data, tmp_path / "bak2")


@pytest.mark.parametrize("marker", ["DROP TABLE jobs", "DROP TABLE artifacts", f"SET version_num='{R1}'"])
def test_interrupted_downgrade_changes_nothing(data: Path, marker: str) -> None:
    db = data / "opensolid.db"
    _alembic(db, "upgrade", "head")
    before = _dump(db)
    _interrupt(db, "kill", marker, "downgrade", R1)
    assert _dump(db) == before


def test_failed_upgrade_of_unversioned_database_leaves_no_trace(data: Path) -> None:
    """create_all() without `alembic stamp`: 0001 refuses, the database stays without a version."""
    db = data / "opensolid.db"
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE alembic_version")
    before = _dump(db)
    with pytest.raises(AssertionError, match="already exists"):
        _alembic(db, "upgrade", "head")
    assert _dump(db) == before


# ---------------- Databases left half-migrated by earlier builds ----------------
@pytest.mark.parametrize(("version", "steps"), PARTIAL)
def test_half_migrated_database_is_reported_saved_and_completed(
    data: Path, clean: Path, tmp_path: Path, version: str, steps: int
) -> None:
    db = data / "opensolid.db"
    if version != R1:
        _alembic(db, "upgrade", version)
    good = _copies_pass(data, tmp_path / "bak")
    with sqlite3.connect(db) as conn:
        for statement in DDL[version][:steps]:
            conn.execute(statement)
    before = _dump(db)

    res, archive = _backup(data, tmp_path / "bak")
    assert res.returncode == 1 and "Interrupted migration" in res.stderr and "saved in full" in res.stderr
    assert archive != good and (tmp_path / "bak" / "latest.tar.gz").resolve() == good.resolve()
    assert _dump(db) == before
    res = _run("restore_verify.sh", str(archive))
    assert res.returncode == 1 and "PASSED" not in res.stdout, res.stdout
    assert f"version is {version}, but the database already has" in res.stderr
    saved = _unpack(archive, tmp_path / "saved")
    assert _dump(saved / "opensolid.db") == before
    assert [p.read_bytes() for p in saved.glob("blobs/org_local/*")] == [b"drawing"]

    # The database equals the saved copy (checked above), so this holds for a restored copy too
    _alembic(db, "upgrade", "head")
    after = _dump(db)
    _alembic(db, "upgrade", "head")
    assert _dump(db) == after
    assert _version(db) == R4
    assert _columns(db) == _columns(clean)
    assert _snapshot(db)["occurrences"][3]["partId"] == "part_plate_02"
    _copies_pass(data, tmp_path / "bak2")


def test_missing_columns_are_reported_and_completed_after_stamp(data: Path, tmp_path: Path) -> None:
    """A wrong `stamp` or an interrupted downgrade of an earlier build: `upgrade head` alone reports success."""
    db = data / "opensolid.db"
    _alembic(db, "stamp", R4)
    _alembic(db, "upgrade", "head")
    res, archive = _backup(data, tmp_path / "bak")
    assert res.returncode == 1 and "lacks artifacts.confirmed_contour_data" in res.stderr
    assert _run("restore_verify.sh", str(archive)).returncode == 1
    _alembic(db, "stamp", R1)
    _alembic(db, "upgrade", "head")
    _copies_pass(data, tmp_path / "bak2")


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("CREATE TABLE _alembic_tmp_jobs (id INTEGER)", "unfinished table copy _alembic_tmp_jobs"),
        ("UPDATE alembic_version SET version_num = '0099_future'", "0099_future is unknown"),
    ],
)
def test_other_unclear_schemas_do_not_pass(data: Path, tmp_path: Path, sql: str, message: str) -> None:
    with sqlite3.connect(data / "opensolid.db") as conn:
        conn.execute(sql)
    res, _archive = _backup(data, tmp_path / "bak")
    assert res.returncode == 1 and message in res.stderr


@pytest.mark.parametrize("versioned", [True, False])
@pytest.mark.parametrize("new_table", [False, True])
def test_every_released_schema_passes(data: Path, tmp_path: Path, versioned: bool, new_table: bool) -> None:
    """Also without Alembic, and with the table that a newer application adds at start."""
    db = data / "opensolid.db"
    scripts = [p.stem[:4] for p in sorted((BACKEND / "alembic" / "versions").glob("0*.py"))]
    assert [r[:4] for r in REVISIONS] == scripts, "SCHEMA_STEPS in ops/schema_check.py must describe every migration"
    for revision in REVISIONS:
        _alembic(db, "upgrade", revision)
        copy = tmp_path / revision
        shutil.copytree(data, copy)
        with sqlite3.connect(copy / "opensolid.db") as conn:
            if new_table and revision != R4:
                for statement in (*DDL[R3], "CREATE INDEX ix_conflict_contexts_author_id ON conflict_contexts (author_id)"):
                    conn.execute(statement)
            if not versioned:
                conn.execute("DROP TABLE alembic_version")
        _copies_pass(copy, tmp_path / f"bak_{revision}")


# ---------------- The real v1.0 application ----------------
V10_CREATE = """
import subprocess, sys
subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], check=True)
from fastapi.testclient import TestClient
from app.db.session import SessionLocal
from app.main import app
from app.services.seed_service import seed_demo_project
with SessionLocal() as db:
    seed_demo_project(db)
if sys.argv[1] == "used":
    headers = {"X-Org-Id": "org_local", "X-User-Role": "admin", "X-User-Id": "usr_local"}
    with TestClient(app) as client:
        for fmt in ("step", "dxf"):
            res = client.post(f"/v1/parts/part_plate_01/export/{fmt}", headers=headers)
            assert res.status_code == 200, res.text
        url = "/v1/artifacts/part_plate_01"
        snapshot = client.get(url, headers=headers).json()["snapshot"]
        res = client.post(f"{url}/revisions", headers={**headers, "If-Match": "1"}, json={"snapshot": snapshot})
        assert res.status_code in (200, 201), res.text
"""
V10_READ = """
import json
from fastapi.testclient import TestClient
from app.main import app
headers = {"X-Org-Id": "org_local", "X-User-Role": "admin", "X-User-Id": "usr_local"}
with TestClient(app) as client:
    def get(url):
        res = client.get(url, headers=headers)
        assert res.status_code == 200, res.text
        return res.json()
    ids = ("part_plate_01", "asm_plates_01")
    out = {"artifacts": [get(f"/v1/artifacts/{i}") for i in ids]}
    out["history"] = [get(f"/v1/artifacts/{i}/revisions") for i in ids]
    out["audit"] = get("/v1/audit")
    res = client.post("/v1/parts/part_plate_01/rebuild", headers=headers, json={"preview": True})
    assert res.status_code == 200, res.text
    out["volume"] = res.json()["metrics"]["volumeMm3"]
print("RESULT:" + json.dumps(out, sort_keys=True))
"""


@pytest.mark.skipif(not V10_TREE, reason="needs OPENSOLID_V10_TREE with the v1.0 source (5bde5d3)")
@pytest.mark.parametrize("state", ["untouched", "used"])
def test_v10_application_reads_database_after_interruption_and_restore(tmp_path: Path, state: str) -> None:
    folder = tmp_path / "data"
    folder.mkdir()
    db = folder / "opensolid.db"
    old = Path(V10_TREE) / "backend"

    def v10_app(code: str, where: Path, *args: str) -> str:
        res = _python(
            code, *args, cwd=old, OPENSOLID_DATA_DIR=str(where), DATABASE_URL=f"sqlite:///{where / 'opensolid.db'}",
            OPENSOLID_LOCAL_MODE="true", OPENSOLID_AUTO_SEED="false",
        )
        assert res.returncode == 0, res.stdout + res.stderr
        return res.stdout

    def read(where: Path) -> dict[str, Any]:
        return json.loads(v10_app(V10_READ, where).split("RESULT:")[1])

    def blobs(where: Path) -> dict[str, str]:
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in where.glob("blobs/*/*")}

    v10_app(V10_CREATE, folder, state)
    seen, files, before = read(folder), blobs(folder), _dump(db)
    assert seen["volume"] == pytest.approx(48000.0)
    assert all(name == digest for name, digest in files.items())
    assert len(files) == (2 if state == "used" else 0)

    for how, marker in (("error", "ADD COLUMN lease_until"), ("kill", f"SET version_num='{R4}'")):
        _interrupt(db, how, marker, "upgrade", "head")
        restored = _unpack(_copies_pass(folder, tmp_path / f"bak_{how}"), tmp_path / f"restored_{how}")
        for where in (folder, restored):
            assert _dump(where / "opensolid.db") == before
            assert read(where) == seen
            assert blobs(where) == files

    tables = ("revisions", "audit_logs", "artifacts")
    with sqlite3.connect(db) as conn:
        history = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables}
    for where in (folder, tmp_path / "restored_kill"):
        target = where / "opensolid.db"
        _alembic(target, "upgrade", "head")
        after = _dump(target)
        _alembic(target, "upgrade", "head")
        assert _dump(target) == after
        assert blobs(where) == files
        if state == "used":  # work of the user: every stored row is kept as it was
            with sqlite3.connect(target) as conn:
                for table, rows in history.items():
                    kept = conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                    assert [r[: len(old_row)] for r, old_row in zip(kept, rows, strict=True)] == rows
        else:
            assert _snapshot(target)["occurrences"][3]["partId"] == "part_plate_02"
    _copies_pass(folder, tmp_path / "bak_final")
