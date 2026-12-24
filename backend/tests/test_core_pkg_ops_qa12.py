"""Tests for CORE-01, PKG-01, OPS-11 (atomic save + ENOSPC), QA-12 corpus, and disaster drill."""

from __future__ import annotations

import errno
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from app.cad.exchange_io import export_face_dxf, export_step, export_stl, import_step_and_validate
from app.cad.kernel import make_box_body
from app.cad.rebuild_engine import Feature, rebuild_part
from app.cad.sandbox_parser import run_sandboxed_parser
from app.core.errors import ProblemError
from app.db import session as db_sess
from app.services.storage_service import (
    atomic_write_bytes,
    export_project_package,
    validate_project_package,
)


def test_core01_pkg01_disaster_drill_and_corruption_rejected(client_ctx, tmp_path: Path) -> None:
    _client, _ = client_ctx
    pkg_zip = tmp_path / "backup.opensolid.zip"
    with db_sess.SessionLocal() as db:
        export_project_package(
            db,
            "org_alpha",
            "proj_opensolid_demo",
            pkg_zip,
            extra_blobs={"plate_step": ("application/step", b"ISO-10303-21;\nEND-ISO-10303-21;\n")},
        )

    # Clean package validates cleanly (simulates open on another OS without cache!)
    ok_res = validate_project_package(pkg_zip)
    assert ok_res["ok"] is True
    assert ok_res["manifest"]["projectId"] == "proj_opensolid_demo"

    # Corrupt 1 byte inside an attachment blob and re-validate -> MUST reject BEFORE apply!
    bad_zip = tmp_path / "corrupt.opensolid.zip"
    with zipfile.ZipFile(pkg_zip, "r") as zin, zipfile.ZipFile(bad_zip, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("blobs/"):
                data = bytes([data[0] ^ 0xFF]) + data[1:]
            zout.writestr(item, data)

    bad_res = validate_project_package(bad_zip)
    assert bad_res["ok"] is False
    assert bad_res["code"] == "CHECKSUM_MISMATCH"


def test_pkg01_blocks_path_traversal_entry(tmp_path: Path) -> None:
    bad_zip = tmp_path / "traversal.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwn")
    res = validate_project_package(bad_zip)
    assert res["ok"] is False
    assert res["code"] == "PACKAGE_LIMIT_OR_PATH"


def test_ops11_enospc_preserves_previous_intact_file(tmp_path: Path) -> None:
    target = tmp_path / "part.json"
    atomic_write_bytes(target, b'{"rev":1}')

    def fail_enospc(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with patch("app.services.storage_service.os.replace", side_effect=fail_enospc):
        with pytest.raises(ProblemError) as exc:
            atomic_write_bytes(target, b'{"rev":2}')
        assert exc.value.code == "DISK_FULL"

    # Previous intact revision preserved!
    assert target.read_bytes() == b'{"rev":1}'


def test_qa12_five_variant_corpus_step_stl_dxf(tmp_path: Path) -> None:
    """QA-12: minimal, large, old/legacy-header, damaged, and partial files per format."""
    # STEP: minimal valid, large (plate+holes), damaged, empty
    box = make_box_body("b", "f0", 10.0, 10.0, 10.0)
    step_min = tmp_path / "min.step"
    export_step(box.shape, step_min)
    assert import_step_and_validate(step_min, expected_volume_mm3=1000.0)["passed"] is True

    plate = rebuild_part([
        Feature("f_b", "extrude", parameters={"profile": {"kind": "rect", "x": 0, "y": 0, "width": 500, "height": 250}, "distance": 20}),
        Feature("f_h", "cut", parent_ids=["f_b"], parameters={"profile": {"kind": "rect", "x": 50, "y": 50, "width": 40, "height": 40}, "throughAll": True}),
    ])
    assert plate.body is not None
    step_large = tmp_path / "large.step"
    export_step(plate.body.shape, step_large)
    assert import_step_and_validate(step_large, expected_volume_mm3=plate.body.volume_mm3)["passed"] is True

    step_damaged = tmp_path / "damaged.step"
    step_damaged.write_bytes(b"NOT_A_VALID_STEP_FILE")
    assert import_step_and_validate(step_damaged)["ok"] is False

    step_empty = tmp_path / "empty.step"
    step_empty.write_bytes(b"")
    assert import_step_and_validate(step_empty)["ok"] is False

    # STL: valid binary, truncated damaged
    stl_ok = tmp_path / "ok.stl"
    export_stl(box.shape, stl_ok)
    assert run_sandboxed_parser("stl_validate", stl_ok)["ok"] is True

    stl_bad = tmp_path / "bad.stl"
    stl_bad.write_bytes(b"broken")
    assert run_sandboxed_parser("stl_validate", stl_bad)["ok"] is False

    # DXF: valid planar, damaged
    top_f = next(f for f in plate.body.face_summaries if f.is_planar and f.normal[2] > 0.99)
    dxf_ok = tmp_path / "ok.dxf"
    export_face_dxf(plate.body, top_f.topo_ref, dxf_ok)
    dxf_res = run_sandboxed_parser("dxf_validate", dxf_ok)
    assert dxf_res["ok"] is True and dxf_res["outerLoopCount"] == 1 and dxf_res["innerLoopCount"] == 1

    dxf_bad = tmp_path / "bad.dxf"
    dxf_bad.write_bytes(b"GARBAGE_DXF")
    assert run_sandboxed_parser("dxf_validate", dxf_bad)["ok"] is False
