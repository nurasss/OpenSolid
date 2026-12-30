"""The server inside the desktop application.

The shell starts it, reads one line `OPENSOLID_READY {...}` from its output and keeps its input open. When the shell
goes away, however it goes, the input ends and the server stops. Data lives in the folder of the user, never beside
the program.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import IO

WINDOWS = os.name == "nt"


def default_data_dir() -> Path:
    if explicit := os.environ.get("OPENSOLID_DATA_DIR"):
        return Path(explicit)
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "OpenSolid"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opensolid"


def lock_data_dir(data_dir: Path) -> IO[str]:
    """One server per data folder. The lock ends with the process, however it ends."""
    data_dir.mkdir(parents=True, exist_ok=True)
    handle = open(data_dir / ".lock", "a+")
    try:
        if sys.platform == "win32":  # spelled out for the type checker
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError(
            "OpenSolid уже запущен с этой папкой данных.\n"
            "OpenSolid осы деректер қалтасымен іске қосылған.\n"
            "OpenSolid is already running with this data folder."
        ) from exc
    return handle


def listen(port: int) -> socket.socket:
    """The wanted port, or any free one. Another program on a port is never taken for this server."""
    for wanted in dict.fromkeys((port, 0)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":  # without this a second program may bind the same port and take the requests
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:  # a restart may reuse the port while old connections linger
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", wanted))
            sock.listen(128)
            return sock
        except OSError:
            sock.close()
    raise RuntimeError("Нет свободного локального порта.\nБос жергілікті порт жоқ.\nNo local port is free.")


def _redirect_output(data_dir: Path) -> IO[str]:
    """Send everything, also what OCCT prints by itself, to a log file. Returns the channel to the shell."""
    shell = os.fdopen(os.dup(1), "w", encoding="utf-8")
    log_path = data_dir / "logs" / "server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists() and log_path.stat().st_size > 5_000_000:
        os.replace(log_path, log_path.with_suffix(".log.1"))
    log = open(log_path, "a", encoding="utf-8", buffering=1)
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log
    return shell


def _tell(shell: IO[str], word: str, payload: dict[str, object]) -> None:
    shell.write(f"{word} {json.dumps(payload)}\n")
    shell.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--legacy-data", action="append", default=[], type=Path)
    parser.add_argument("--watch-stdin", action="store_true")
    args = parser.parse_args(argv)

    data_dir = default_data_dir().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    shell = _redirect_output(data_dir)
    _tell(shell, "OPENSOLID_LOG", {"path": str(data_dir / "logs" / "server.log")})
    try:
        lock = lock_data_dir(data_dir)
        os.environ.update(
            OPENSOLID_DATA_DIR=str(data_dir),
            DATABASE_URL=f"sqlite:///{(data_dir / 'opensolid.db').as_posix()}",
            OPENSOLID_LOCAL_MODE="true",
            OPENSOLID_AUTO_SEED="true",
        )
        os.environ.setdefault("OPENSOLID_CORS_ORIGINS", "tauri://localhost,http://tauri.localhost,https://tauri.localhost")

        from app.db.local_upgrade import prepare

        legacy = list(args.legacy_data)
        if old := os.environ.get("OPENSOLID_LEGACY_DATA_DIR"):
            legacy.insert(0, Path(old))
        prepare(data_dir, legacy)

        import uvicorn

        from app.main import app

        sock = listen(args.port)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))

        def announce() -> None:
            while not server.started and not server.should_exit:
                time.sleep(0.05)
            if server.started:
                _tell(shell, "OPENSOLID_READY", {"port": port, "version": app.version})

        def watch() -> None:
            while sys.stdin.buffer.read(4096):
                pass
            server.should_exit = True
            time.sleep(10)
            os._exit(0)  # a request that never ends must not leave a process behind

        threading.Thread(target=announce, daemon=True).start()
        if args.watch_stdin:
            threading.Thread(target=watch, daemon=True).start()
        server.run(sockets=[sock])
        lock.close()
        return 0
    except Exception as exc:
        import traceback

        traceback.print_exc()
        # UpgradeError and RuntimeError texts are written for the user
        text = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}. See logs in {data_dir}."
        _tell(shell, "OPENSOLID_FAILED", {"error": text})
        return 1
