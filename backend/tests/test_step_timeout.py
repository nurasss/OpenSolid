"""A STEP file that takes too long is a structured refusal, the parser is killed, the server goes on (SLD-STEP-TIMEOUT)."""

from __future__ import annotations

import functools
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_confirmed_face import H

from app.cad import exchange_io, sandbox_parser


def test_a_parser_timeout_is_answered(client_ctx: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = client_ctx
    started: list[subprocess.Popen[Any]] = []

    class Recorded(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            started.append(self)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    monkeypatch.setattr(
        exchange_io, "run_sandboxed_parser", functools.partial(sandbox_parser.run_sandboxed_parser, timeout_s=0.05)
    )
    answer = client.post("/v1/exchange/step/validate", headers=H, files={"file": ("slow.step", b"ISO-10303-21;\n")})
    assert answer.status_code == 422, answer.text
    assert answer.json()["code"] == "PARSE_TIMEOUT"
    assert started and all(p.poll() is not None for p in started)
    assert client.get("/v1/projects", headers=H).status_code == 200
