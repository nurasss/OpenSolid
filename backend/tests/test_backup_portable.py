"""Copies of the local SQLite database on Windows and Linux (SLD-OPS-WIN)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from app.db.local_upgrade import prepare

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "ops" / "backup_tool.py"


def _database(data: Path) -> Path:
    """A database as the application has it: at the current schema and with the demonstration project."""
    database = prepare(data)
    seed = (
        "from app.db.session import SessionLocal\nfrom app.services.seed_service import seed_demo_project\n"
        "with SessionLocal() as db:\n    seed_demo_project(db)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT / "backend"), "DATABASE_URL": f"sqlite:///{database.as_posix()}",
           "OPENSOLID_DATA_DIR": str(data)}
    subprocess.run([sys.executable, "-B", "-c", seed], env=env, check=True)
    return database


def _env(data: Path, out: Path, **extra: str) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "BACKUP_DIR", "OPENSOLID_DATA_DIR")}
    return {**base, "PYTHONIOENCODING": "utf-8", "OPENSOLID_DATA_DIR": str(data), "BACKUP_DIR": str(out), **extra}


def _run(data: Path, out: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(TOOL), *args], env=_env(data, out, **extra),
        capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=120,
    )


def _latest(out: Path) -> str:
    link = out / "latest.tar.gz"
    return next(a.name for a in out.glob("opensolid-backup-*.tar.gz") if a.samefile(link))


def test_copy_of_a_database_in_use_and_its_check(tmp_path: Path) -> None:
    data, out = tmp_path / "данные", tmp_path / "копии"
    database = _database(data)
    with closing(sqlite3.connect(database)) as open_elsewhere:  # the application is running
        first = _run(data, out, "backup")
        assert first.returncode == 0, first.stdout + first.stderr
        one = _latest(out)
        with open_elsewhere:
            open_elsewhere.execute("INSERT INTO organizations (org_id, name) VALUES ('later', 'later')")
        second = _run(data, out, "backup")
        assert second.returncode == 0, second.stdout + second.stderr
    two = _latest(out)
    assert two != one and (out / one).is_file()
    for args in ((), (str(out / one),), (str(out / "latest.tar.gz"),)):
        checked = _run(data, out, "verify", *args)
        assert checked.returncode == 0, checked.stdout + checked.stderr


def test_a_damaged_source_is_never_named_latest(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "out"
    database = _database(data)
    assert _run(data, out, "backup").returncode == 0
    good = _latest(out)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("DROP TABLE revisions")
    assert _run(data, out, "backup").returncode == 1
    assert _latest(out) == good
    damaged = bytearray((out / good).read_bytes())
    damaged[len(damaged) // 2] ^= 0xFF
    (out / "broken.tar.gz").write_bytes(damaged)
    assert _run(data, out, "verify", str(out / "broken.tar.gz")).returncode != 0


def test_a_file_of_the_user_named_latest_is_not_replaced(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "out"
    _database(data)
    out.mkdir()
    (out / "latest.tar.gz").write_bytes(b"mine")
    assert _run(data, out, "backup").returncode != 0
    assert (out / "latest.tar.gz").read_bytes() == b"mine"


def test_one_backup_at_a_time(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "out"
    _database(data)
    out.mkdir()
    hold = (
        "import sys, time\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nimport backup_tool\n"
        "with backup_tool._exclusive(Path(sys.argv[2]), 0):\n    print('held', flush=True)\n    time.sleep(60)\n"
    )
    holder = subprocess.Popen([sys.executable, "-B", "-c", hold, str(ROOT / "ops"), str(out)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout is not None and holder.stdout.readline() == "held\n"
        refused = _run(data, out, "backup", BACKUP_LOCK_TIMEOUT="0")
        assert refused.returncode == 2 and "still running" in refused.stderr
    finally:
        holder.kill()
        holder.wait()
    time.sleep(0.2)
    assert _run(data, out, "backup").returncode == 0
