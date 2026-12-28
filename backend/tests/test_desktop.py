"""The desktop server: data folder of the user, free port, its own identity, end with its shell (SLD-DESK-DATA, -PORT)."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import urllib.request
from contextlib import closing
from pathlib import Path

import pytest

from app import desktop
from app.db.local_upgrade import DB_NAME

BACKEND = Path(__file__).resolve().parents[1]


def test_the_data_folder_of_the_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENSOLID_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert desktop.default_data_dir().parent == tmp_path
    assert BACKEND.parent not in desktop.default_data_dir().parents


def test_one_server_per_data_folder(tmp_path: Path) -> None:
    held = desktop.lock_data_dir(tmp_path)
    with pytest.raises(RuntimeError, match="already running"):
        desktop.lock_data_dir(tmp_path)
    held.close()
    desktop.lock_data_dir(tmp_path).close()


def test_a_taken_port_is_left_alone() -> None:
    with closing(socket.socket()) as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        taken = other.getsockname()[1]
        with closing(desktop.listen(taken)) as ours:
            assert ours.getsockname()[1] != taken


def test_the_server_starts_on_its_own_port_and_ends_with_its_shell(tmp_path: Path) -> None:
    with closing(socket.socket()) as stranger:  # somebody else on the port that is asked for
        stranger.bind(("127.0.0.1", 0))
        stranger.listen()
        taken = stranger.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "PYTHONPATH")}
        env.update(OPENSOLID_DATA_DIR=str(tmp_path / "данные"), OPENSOLID_INSTANCE="mine")
        server = subprocess.Popen(
            [sys.executable, "-B", str(BACKEND / "run_desktop.py"), "--port", str(taken), "--watch-stdin"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True, encoding="utf-8",
        )
        try:
            assert server.stdout is not None and server.stdin is not None
            word, _, payload = server.stdout.readline().partition(" ")
            # First where the log is: the window shows it when the start fails
            assert word == "OPENSOLID_LOG" and Path(json.loads(payload)["path"]).is_file()
            word, _, payload = server.stdout.readline().partition(" ")
            assert word == "OPENSOLID_READY", payload
            port = json.loads(payload)["port"]
            assert port != taken
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=10) as answer:
                assert json.load(answer)["instance"] == "mine"
            assert (tmp_path / "данные" / DB_NAME).is_file()
            server.stdin.close()
            assert server.wait(timeout=30) == 0
        finally:
            server.kill()


def test_the_window_sees_every_header_the_interface_reads() -> None:
    """The names of downloaded files and the pause of Retry-After come from headers (found on the Windows package)."""
    from starlette.middleware.cors import CORSMiddleware

    from app.main import app

    client = (BACKEND.parent / "frontend" / "src" / "lib" / "api.ts").read_text(encoding="utf-8")
    read = set(re.findall(r"headers\.get\('([^']+)'\)", client))
    cors = next(m for m in app.user_middleware if m.cls is CORSMiddleware)
    assert read and read <= set(cors.kwargs["expose_headers"])
