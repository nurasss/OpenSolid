"""The database of the desktop application is upgraded on a copy and never lost (SLD-DESK-MIGRATE)."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from alembic import command
from app.db import local_upgrade
from app.db.local_upgrade import DB_NAME, UpgradeError, prepare

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND.parent / "ops"))
from schema_check import read_sqlite, schema_problem  # noqa: E402

OLD = ["0001_initial_schema", "0002_v1_1_contour_data"]
TITLE = "Корпус насоса Ә"


def _old_database(folder: Path, revision: str, recorded: bool = False) -> Path:
    """A database as 1.0 and 1.1 left it: their tables, their rows and, without Alembic, no version."""
    folder.mkdir(parents=True, exist_ok=True)
    database = folder / DB_NAME
    command.upgrade(local_upgrade._config(database), revision)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("INSERT INTO organizations (org_id, name) VALUES ('o', 'o')")
        conn.execute("INSERT INTO projects (project_id, org_id, name, owner_id) VALUES ('p', 'o', ?, 'u')", (TITLE,))
        if not recorded:
            conn.execute("DROP TABLE alembic_version")
    return database


def _dump(database: Path) -> str:
    with closing(sqlite3.connect(database)) as conn:
        return "\n".join(conn.iterdump())


def _versions(database: Path) -> list[str]:
    with closing(sqlite3.connect(database)) as conn:
        return [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")]


def _assert_current(database: Path) -> None:
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT name FROM projects WHERE project_id = 'p'").fetchone() == (TITLE,)
        assert schema_problem(read_sqlite(conn), _versions(database)) is None
    assert _versions(database) == [local_upgrade.head_revision()]


@pytest.mark.parametrize("recorded", [False, True], ids=["without_version", "with_version"])
@pytest.mark.parametrize("revision", OLD)
def test_an_old_database_is_upgraded_after_a_proven_copy(tmp_path: Path, revision: str, recorded: bool) -> None:
    database = _old_database(tmp_path, revision, recorded)
    before = _dump(database)
    assert prepare(tmp_path) == database
    _assert_current(database)
    copies = list(tmp_path.glob("backups/before-upgrade-*/" + DB_NAME))
    assert len(copies) == 1 and _dump(copies[0]) == before
    assert not list(tmp_path.glob(DB_NAME + ".upgrading*"))
    prepare(tmp_path)  # nothing left to do, no second copy
    assert len(list(tmp_path.glob("backups/*"))) == 1


def test_a_new_folder_gets_the_current_schema_with_a_version(tmp_path: Path) -> None:
    database = prepare(tmp_path / "new")
    with closing(sqlite3.connect(database)) as conn:
        assert schema_problem(read_sqlite(conn), _versions(database)) is None
    assert not (tmp_path / "new" / "backups").exists()


def test_a_failed_upgrade_leaves_the_database_as_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = _old_database(tmp_path, OLD[0])
    before = _dump(database)
    real = command.upgrade

    def fails_at_the_end(config: Any, target: str) -> None:
        real(config, target)
        raise OSError("disk is full")

    monkeypatch.setattr(local_upgrade.command, "upgrade", fails_at_the_end)
    with pytest.raises(UpgradeError, match="unchanged"):
        prepare(tmp_path)
    assert _dump(database) == before
    assert not list(tmp_path.glob(DB_NAME + ".upgrading*"))
    monkeypatch.undo()
    prepare(tmp_path)
    _assert_current(database)


@pytest.mark.parametrize("moment", ["_proven_backup", "_migrate", "_leave_wal"])
def test_a_process_killed_during_an_upgrade_loses_nothing(tmp_path: Path, moment: str) -> None:
    database = _old_database(tmp_path, OLD[0])
    before = _dump(database)
    kill = (
        "import os, sys\nfrom pathlib import Path\nfrom app.db import local_upgrade as u\n"
        f"real = u.{moment}\ndef die(*a):\n    real(*a)\n    os._exit(9)\nu.{moment} = die\nu.prepare(Path(sys.argv[1]))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(BACKEND), "DATABASE_URL": f"sqlite:///{tmp_path / 'unused.db'}"}
    assert subprocess.run([sys.executable, "-c", kill, str(tmp_path)], env=env, cwd=BACKEND, check=False).returncode == 9
    assert _dump(database) == before
    prepare(tmp_path)
    _assert_current(database)


def test_data_of_a_newer_release_is_not_touched(tmp_path: Path) -> None:
    database = _old_database(tmp_path, OLD[0], recorded=True)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE alembic_version SET version_num = '0099_from_the_future'")
    before = database.read_bytes()
    with pytest.raises(UpgradeError, match="newer"):
        prepare(tmp_path)
    assert database.read_bytes() == before


def test_a_file_that_is_not_a_database_is_not_replaced(tmp_path: Path) -> None:
    (tmp_path / DB_NAME).write_bytes(b"not a database at all" * 100)
    with pytest.raises(UpgradeError):
        prepare(tmp_path)
    assert (tmp_path / DB_NAME).read_bytes() == b"not a database at all" * 100


def test_data_of_an_old_installation_is_copied_and_left_in_place(tmp_path: Path) -> None:
    old, new = tmp_path / "program" / "data", tmp_path / "home"
    _old_database(old, OLD[1])
    content = b"attachment"
    digest = hashlib.sha256(content).hexdigest()
    (old / "blobs" / "o").mkdir(parents=True)
    (old / "blobs" / "o" / digest).write_bytes(content)
    before = _dump(old / DB_NAME)
    prepare(new, [old])
    _assert_current(new / DB_NAME)
    assert (new / "blobs" / "o" / digest).read_bytes() == content
    assert _dump(old / DB_NAME) == before
    # The folder of the user wins from now on
    with closing(sqlite3.connect(new / DB_NAME)) as conn, conn:
        conn.execute("UPDATE projects SET name = 'changed'")
    prepare(new, [old])
    with closing(sqlite3.connect(new / DB_NAME)) as conn:
        assert conn.execute("SELECT name FROM projects").fetchone() == ("changed",)
