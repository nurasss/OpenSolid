"""SLD-PKG-RATIO and SLD-ZIP-500 (FMT-04): an export passes its own check, a damaged file is refused with a reason."""

from __future__ import annotations

import io
import json
import zipfile
import tracemalloc

import pytest

from app.services import package_format
from app.services.storage_service import validate_project_package

ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}
DEMO = "proj_opensolid_demo"


def _export(client, project: str = DEMO) -> bytes:
    res = client.post(f"/v1/projects/{project}/export-package", headers=ADMIN)
    assert res.status_code == 200, res.text
    return res.content


def _holes(n: int) -> list[dict]:
    plate = {
        "featureId": "base", "kind": "extrude", "name": "base",
        "parameters": {"distance": 10, "profile": {"type": "rectangle", "width": 1000, "height": 600}},
    }
    return [plate] + [
        {
            "featureId": f"h{i}", "kind": "cut", "name": f"h{i}",
            "parameters": {"profile": {"type": "circle", "radius": 8, "center": [30 + 40 * (i % 24), 30 + 40 * (i // 24)]}, "throughAll": True},
        }
        for i in range(n)
    ]


@pytest.mark.parametrize("holes", [0, 15, 30, 200])
def test_the_export_passes_its_own_check(client_ctx, tmp_path, holes: int) -> None:
    client, _ = client_ctx
    made = client.post("/v1/projects", headers=ADMIN, json={"name": f"holes {holes}"}).json()["projectId"]
    res = client.post(
        f"/v1/projects/{made}/artifacts", headers=ADMIN, json={"kind": "part", "snapshot": {"features": _holes(holes)}}
    )
    assert res.status_code == 201, res.text
    data = _export(client, made)
    (tmp_path / "p.zip").write_bytes(data)
    assert validate_project_package(tmp_path / "p.zip")["ok"], validate_project_package(tmp_path / "p.zip")


def test_a_bomb_is_refused_without_unpacking_it(tmp_path) -> None:
    bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.json", b" " * (400 * 1024 * 1024))
    tracemalloc.start()
    res = validate_project_package(bomb)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert res["code"] == "PACKAGE_LIMIT_OR_PATH" and peak < 5 * 1024 * 1024, (res, peak)


def test_a_large_assembly_passes_its_own_check(client_ctx, tmp_path) -> None:
    client, _ = client_ctx
    occurrences = [
        {"occurrenceId": f"occ{i}", "partId": "part_plate_01", "partRev": 1, "transform": {"tx": 0, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0}, "isFixed": False}
        for i in range(5000)
    ]
    res = client.post(
        f"/v1/projects/{DEMO}/artifacts", headers=ADMIN,
        json={"kind": "assembly", "snapshot": {"occurrences": occurrences, "mates": []}},
    )
    assert res.status_code == 201, res.text
    data = _export(client)
    (tmp_path / "p.zip").write_bytes(data)
    worst = max(i.file_size / max(i.compress_size, 1) for i in zipfile.ZipFile(tmp_path / "p.zip").infolist())
    assert validate_project_package(tmp_path / "p.zip")["ok"], worst


def test_a_project_that_cannot_be_packaged_says_so_at_export(client_ctx, monkeypatch) -> None:
    client, _ = client_ctx
    monkeypatch.setattr(package_format, "MAX_ENTRY_BYTES", 1000)
    res = client.post(f"/v1/projects/{DEMO}/export-package", headers=ADMIN)
    assert (res.status_code, res.json()["code"]) == (422, "PACKAGE_NOT_PORTABLE"), res.text


def _rewritten(data: bytes, change) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item.filename, change(item.filename, zin.read(item.filename)))
    return out.getvalue()


def _damaged(data: bytes) -> dict[str, bytes]:
    documents = sorted(n for n in zipfile.ZipFile(io.BytesIO(data)).namelist() if n.startswith("documents/"))
    return {
        "truncated": data[: len(data) // 2],
        "not a zip": b"PK\x03\x04garbage",
        "bit flip": data[:200] + bytes([data[200] ^ 0xFF]) + data[201:],
        "last document altered": _rewritten(data, lambda n, b: b + b" " if n == documents[-1] else b),
        "manifest of another shape": _rewritten(data, lambda n, b: b"[]" if n == "project.json" else b),
        "artifacts is a number": _rewritten(
            data, lambda n, b: json.dumps({**json.loads(b), "artifacts": 5}).encode() if n == "project.json" else b
        ),
    }


def test_a_damaged_package_is_refused_with_a_reason(client_ctx) -> None:
    client, _ = client_ctx
    data = _export(client)
    for name, bad in _damaged(data).items():
        res = client.post("/v1/projects/import-package/validate", headers=ADMIN, files={"file": ("p.zip", bad, "application/zip")})
        assert res.status_code == 422, (name, res.status_code, res.text)
