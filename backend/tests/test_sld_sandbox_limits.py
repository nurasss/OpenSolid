"""SLD-SANDBOX-WIN: untrusted files are parsed under memory and CPU limits on Windows and Linux."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from app.cad import sandbox_parser
from app.cad.exchange_io import export_step
from app.cad.rebuild_engine import Feature, rebuild_part

MB = 1024 * 1024


def _ascii_stl(path: Path, size: int = 0) -> Path:
    body = b"solid s\nfacet normal 0 0 1\nendfacet\nendsolid s\n"
    path.write_bytes(body + b" " * max(0, size - len(body)))
    return path


def _under_limits(code: str, memory: int, cpu_s: int) -> subprocess.CompletedProcess[str]:
    prelude = sandbox_parser._LIMITS_CODE
    return subprocess.run(
        [sys.executable, "-I", "-c", prelude + code, "none", "none", str(memory), str(cpu_s)],
        capture_output=True, text=True, timeout=30, check=False,
    )


def test_step_is_parsed_in_the_sandbox(tmp_path: Path) -> None:
    feats = [Feature.from_dict({"featureId": "f", "kind": "extrude", "parameters": {"profile": {"kind": "rect", "x": 0, "y": 0, "width": 10, "height": 20}, "distance": 30}})]
    step = tmp_path / "box.step"
    body = rebuild_part(feats).body
    assert body is not None
    export_step(body.shape, step)
    res = sandbox_parser.run_sandboxed_parser("step_validate", step)
    assert res["ok"] is True, res
    assert abs(res["volumeMm3"] - 6000) < 0.01


def test_parser_runs_out_of_memory_under_a_small_limit(tmp_path: Path) -> None:
    stl = _ascii_stl(tmp_path / "big.stl", 45 * MB)
    assert sandbox_parser.run_sandboxed_parser("stl_validate", stl)["ok"] is True
    assert sandbox_parser.run_sandboxed_parser("stl_validate", stl, max_memory_bytes=40 * MB)["ok"] is False


def test_nothing_is_parsed_when_a_limit_cannot_be_set(tmp_path: Path) -> None:
    res = sandbox_parser.run_sandboxed_parser("stl_validate", _ascii_stl(tmp_path / "a.stl"), max_memory_bytes=0)
    assert res["ok"] is False
    assert "limit" in res["detail"].lower()


def test_memory_and_cpu_limits_stop_the_process() -> None:
    assert _under_limits("print('ran')", 512 * MB, 5).stdout.strip() == "ran"
    hog = _under_limits("x = bytearray(300 * 1024 * 1024)\nprint('allocated')", 100 * MB, 5)
    assert hog.returncode != 0 and "allocated" not in hog.stdout
    spin = _under_limits("while True:\n    pass", 512 * MB, 1)
    assert spin.returncode != 0
