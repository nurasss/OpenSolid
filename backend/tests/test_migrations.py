"""Test Alembic upgrade -> downgrade -> upgrade reversibility (CI-01)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_alembic_upgrade_downgrade_upgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "mig_test.db"
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{db_path}",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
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
