"""Data written by the released v1.1.0 code, then opened by the desktop server of this package (SLD-DESK-MIGRATE).

Usage: python check_upgrade_from_1_1.py <backend of v1.1.0> <runtime of the package> <empty work folder>
Extract the old code with: git archive v1.1.0 backend. The script runs itself with the Python of this interpreter for
the old code and with the Python of the runtime for the new server, and also kills the new server during the upgrade.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

OLD_CODE = """
from fastapi.testclient import TestClient
from app.main import app
from app.db.session import SessionLocal
from app.services.seed_service import seed_demo_project
with TestClient(app) as client:
    with SessionLocal() as db:
        seed_demo_project(db)
    for n in range(3):
        answer = client.post('/v1/projects', json={'name': f'user project {n}'})
        assert answer.status_code < 300, answer.text
"""


@contextmanager
def opened(database: Path) -> Iterator[sqlite3.Connection]:
    """A copy together with its write-ahead log: a killed server leaves a log that a read-only connection cannot apply."""
    with tempfile.TemporaryDirectory() as folder:
        for suffix in ("", "-wal"):
            if (part := Path(f"{database}{suffix}")).exists():
                shutil.copyfile(part, f"{folder}/copy.db{suffix}")
        with closing(sqlite3.connect(f"{folder}/copy.db")) as conn:
            yield conn


def contents(database: Path) -> dict[str, str]:
    """Every row of every table, only the columns that 1.1.0 already had."""
    with opened(database) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        result = {}
        for table in tables:
            columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            result[table] = json.dumps([columns, sorted(map(repr, conn.execute(f"SELECT * FROM {table}")))])
    return result


def kept(before: dict[str, str], database: Path) -> list[str]:
    """Tables of the old database whose rows are not all present after the upgrade."""
    lost = []
    with opened(database) as conn:
        for table, packed in before.items():
            columns, rows = json.loads(packed)
            now = sorted(map(repr, conn.execute(f"SELECT {', '.join(columns)} FROM {table}")))
            if not set(rows) <= set(now):
                lost.append(table)
    return lost


def blobs(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob("*") if p.is_file()}


def serve(runtime: Path, data: Path, legacy: Path | None, kill_after: float | None = None) -> dict[str, object] | None:
    python = runtime / ("python/python.exe" if os.name == "nt" else "python/bin/python3")
    command = [str(python), "-I", "-B", str(runtime / "backend" / "run_desktop.py"), "--watch-stdin"]
    if legacy:
        command += ["--legacy-data", str(legacy)]
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    env.update(OPENSOLID_DATA_DIR=str(data), PATH="")
    proc = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        if kill_after is not None:
            time.sleep(kill_after)
            proc.kill()
            return None
        assert proc.stdout is not None
        word, _, payload = proc.stdout.readline().partition(" ")
        if word == "OPENSOLID_LOG":  # where the log is, before the server is ready
            word, _, payload = proc.stdout.readline().partition(" ")
        assert word == "OPENSOLID_READY", (word, payload)
        base = f"http://127.0.0.1:{json.loads(payload)['port']}"
        with urllib.request.urlopen(base + "/healthz", timeout=30) as answer:
            return json.load(answer)
    finally:
        if proc.poll() is None and proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=60)


def main() -> None:
    old_backend, runtime, work = (Path(a).resolve() for a in sys.argv[1:4])
    old = work / "old-data"
    env = {**os.environ, "OPENSOLID_DATA_DIR": str(old), "PYTHONPATH": str(old_backend),
           "OPENSOLID_LOCAL_MODE": "true", "OPENSOLID_AUTO_SEED": "false", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("DATABASE_URL", None)
    old.mkdir(parents=True)
    subprocess.run([sys.executable, "-B", "-c", OLD_CODE], env=env, cwd=old_backend, check=True, capture_output=True)
    before, files = contents(old / "opensolid.db"), blobs(old / "blobs")
    assert "alembic_version" not in before, "v1.1.0 recorded no schema version"
    print(f"v1.1.0 data: {len(before)} tables, {sum(len(json.loads(v)[1]) for v in before.values())} rows, {len(files)} blobs")

    # 1. The data of the old installation is taken over and stays where it was
    data = work / "taken-over"
    print("takeover:", serve(runtime, data, old)["status"])
    assert not kept(before, data / "opensolid.db") and blobs(data / "blobs") == files
    assert contents(old / "opensolid.db") == before and blobs(old / "blobs") == files

    # 2. The data folder already holds a 1.1.0 database: a proven copy comes first
    data = work / "in-place"
    shutil.copytree(old, data)
    print("in place:", serve(runtime, data, None)["status"])
    assert not kept(before, data / "opensolid.db")
    copies = list((data / "backups").glob("before-upgrade-*/opensolid.db"))
    assert len(copies) == 1 and contents(copies[0]) == before

    # 3. Killed at a random moment of the first start, then started again
    random.seed(20261228)
    seen = {"old": 0, "upgraded": 0}
    for n in range(20):
        data = work / f"killed-{n}"
        shutil.copytree(old, data)
        serve(runtime, data, None, kill_after=random.uniform(0.3, 4.0))
        time.sleep(0.2)
        state = contents(data / "opensolid.db")
        seen["upgraded" if "alembic_version" in state else "old"] += 1
        assert not kept(before, data / "opensolid.db"), n
        serve(runtime, data, None)
        assert not kept(before, data / "opensolid.db"), n
        assert "alembic_version" in contents(data / "opensolid.db")
    print(f"killed 20 times: database was still old {seen['old']}, already upgraded {seen['upgraded']}, nothing lost")
    print("UPGRADE FROM v1.1.0: PASS")


if __name__ == "__main__":
    main()
