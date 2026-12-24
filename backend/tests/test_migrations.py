"""Test Alembic upgrade -> downgrade -> upgrade reversibility (CI-01)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_alembic_upgrade_downgrade_upgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "mig_test.db"
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{db_path}",
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH", "")) if p
        ),
    }
    backend_dir = Path(__file__).resolve().parents[1]
    for cmd in ("upgrade head", "downgrade base", "upgrade head"):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *cmd.split()],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {cmd} failed:\n{proc.stderr}\n{proc.stdout}"
    assert db_path.exists()


def _alembic(db_path: Path, *cmd: str) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    # Keep the caller's PYTHONPATH: dependencies may live outside site-packages
    path = os.pathsep.join(p for p in (str(backend_dir), os.environ.get("PYTHONPATH", "")) if p)
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *cmd],
        cwd=str(backend_dir),
        env={**os.environ, "DATABASE_URL": f"sqlite:///{db_path}", "PYTHONPATH": path},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_0004_keeps_rc3_conflicts_and_tolerates_table_created_at_startup(tmp_path: Path) -> None:
    db_path = tmp_path / "rc3.db"
    _alembic(db_path, "upgrade", "0003_v1_2_schema_upgrade")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO conflicts (conflict_id, org_id, artifact_id, base_rev, server_rev, base_snapshot,"
            " local_snapshot, server_snapshot, status, created_at)"
            " VALUES ('cfl-old', 'org_local', 'p1', 1, 2, '{}', '{\"h\": 14}', '{\"h\": 13}', 'open', '2026-12-24')"
        )
        before = conn.execute("SELECT * FROM conflicts").fetchall()

    # Desktop starts without Alembic: create_all() adds the missing table to the existing database
    from app.db.models import ConflictContext
    from app.db.session import Base, create_db_engine

    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    _alembic(db_path, "upgrade", "head")
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT * FROM conflicts").fetchall() == before
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ("0004_conflict_context",)
        from_app = conn.execute(f"PRAGMA table_info({ConflictContext.__tablename__})").fetchall()

    clean = tmp_path / "clean.db"
    _alembic(clean, "upgrade", "head")
    with sqlite3.connect(clean) as conn:
        assert conn.execute(f"PRAGMA table_info({ConflictContext.__tablename__})").fetchall() == from_app
