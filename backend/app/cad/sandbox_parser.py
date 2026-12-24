"""Sandboxed format parser & resource-limited subprocess executor (SEC-03).

All external/untrusted format parsing (STEP, STL, DXF, ZIP packages) executes inside
an isolated Python subprocess (`python -I`):
- Memory limit (RLIMIT_AS = 1.5 GB)
- CPU time limit (RLIMIT_CPU = 15 s) + wall timeout (20 s)
- File size cap (50 MB)
- Archive decompression ratio cap (20x) & path traversal check
- No network access (blocked proxy vars + disabled socket creation in worker)
- No active content / macro / script execution
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_DECOMPRESS_RATIO = 20.0
MAX_WALL_TIMEOUT_S = 20.0
MAX_CPU_SECONDS = 15
MAX_ADDRESS_SPACE_BYTES = 1536 * 1024 * 1024  # 1.5 GB


class SandboxError(RuntimeError):
    """Raised when sandboxed parsing fails, times out, or violates security limits."""


def validate_zip_limits(zip_path: Path, max_ratio: float = MAX_DECOMPRESS_RATIO) -> dict[str, Any]:
    """Validate archive size, decompression ratio, duplicate paths, and path traversal."""
    if not zip_path.exists():
        raise SandboxError("Archive does not exist.")
    compressed_size = zip_path.stat().st_size
    if compressed_size > MAX_FILE_BYTES:
        raise SandboxError(f"Archive exceeds maximum size limit ({MAX_FILE_BYTES} bytes).")
    total_uncompressed = 0
    seen: set[str] = set()
    entries: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename
            norm = os.path.normpath(name).replace("\\", "/")
            if norm.startswith("/") or norm.startswith("..") or "/../" in f"/{norm}/":
                raise SandboxError(f"Path traversal blocked in archive entry: '{name}'.")
            if norm in seen:
                raise SandboxError(f"Duplicate entry in archive: '{name}'.")
            seen.add(norm)
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_FILE_BYTES * 4:
                raise SandboxError("Uncompressed archive size exceeds limit.")
            if info.compress_size > 0 and (info.file_size / info.compress_size) > max_ratio:
                raise SandboxError(
                    f"Archive entry '{name}' exceeds decompression ratio limit ({max_ratio}x)."
                )
            entries.append(norm)
    overall_ratio = total_uncompressed / max(compressed_size, 1)
    if compressed_size > 1024 and overall_ratio > max_ratio:
        raise SandboxError(f"Overall archive compression ratio {overall_ratio:.1f}x exceeds limit.")
    return {"entries": entries, "compressedBytes": compressed_size, "uncompressedBytes": total_uncompressed}


_SANDBOX_WORKER_CODE = r"""
import json, resource, socket, sys

# Enforce resource limits (CPU & memory)
mem_bytes = int(sys.argv[3])
cpu_secs = int(sys.argv[4])
resource.setrlimit(resource.RLIMIT_CPU, (cpu_secs, cpu_secs))
try:
    resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
except (ValueError, OSError):
    pass

# Strictly forbid outbound/inbound network sockets inside parser worker
def _blocked_socket(*args, **kwargs):
    raise RuntimeError("Network access is disabled inside format parser sandbox")
socket.socket = _blocked_socket
socket.create_connection = _blocked_socket

mode = sys.argv[1]
target_path = sys.argv[2]

if mode == "step_validate":
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.BRep import BRep_Tool
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeAncestorsMap

    Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
    reader = STEPControl_Reader()
    status = reader.ReadFile(target_path)
    if status != IFSelect_RetDone:
        print(json.dumps({"ok": False, "error": "STEP_READ_FAILED", "status": int(status)}))
        sys.exit(0)
    unit_val = Interface_Static.CVal_s("xstep.cascade.unit")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape.IsNull():
        print(json.dumps({"ok": False, "error": "EMPTY_SHAPE"}))
        sys.exit(0)

    def count_unique(kind):
        exp = TopExp_Explorer(shape, kind)
        seen = []
        while exp.More():
            cur = exp.Current()
            if not any(cur.IsSame(s) for s in seen):
                seen.append(cur)
            exp.Next()
        return len(seen)

    solid_count = count_unique(TopAbs_SOLID)
    shell_count = count_unique(TopAbs_SHELL)
    face_count = count_unique(TopAbs_FACE)

    ef_map = ShapeAncestorsMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, ef_map)
    open_edges = 0
    for i in range(1, ef_map.Extent() + 1):
        edge = TopoDS.Edge(ef_map.FindKey(i))
        if BRep_Tool.Degenerated_s(edge):
            continue
        if ef_map.FindFromIndex(i).Extent() < 2:
            open_edges += 1

    is_closed = solid_count >= 1 and open_edges == 0
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    vol = abs(float(props.Mass())) if is_closed else 0.0
    sprops = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, sprops)
    area = abs(float(sprops.Mass()))
    analyzer = BRepCheck_Analyzer(shape, True)

    print(json.dumps({
        "ok": True,
        "units": unit_val or "MM",
        "solidCount": solid_count,
        "shellCount": shell_count,
        "faceCount": face_count,
        "openEdgeCount": open_edges,
        "isClosed": is_closed,
        "isValid": bool(analyzer.IsValid()),
        "volumeMm3": round(vol, 4),
        "surfaceAreaMm2": round(area, 4),
    }))

elif mode == "dxf_validate":
    import ezdxf
    doc = ezdxf.readfile(target_path)
    msp = doc.modelspace()
    entity_types = {}
    layers = sorted({e.dxf.layer for e in msp})
    outer_count = 0
    inner_count = 0
    for e in msp:
        t = e.dxftype()
        entity_types[t] = entity_types.get(t, 0) + 1
        if e.dxf.layer == "OUTER_CONTOUR":
            outer_count += 1
        elif e.dxf.layer == "INNER_CUTOUTS":
            inner_count += 1
    insunits = int(doc.header.get("$INSUNITS", 0))
    print(json.dumps({
        "ok": True,
        "dxfVersion": doc.dxfversion,
        "insunits": insunits,
        "layers": layers,
        "entityCounts": entity_types,
        "outerLoopCount": outer_count,
        "innerLoopCount": inner_count,
        "totalEntities": len(msp),
    }))

elif mode == "stl_validate":
    with open(target_path, "rb") as f:
        data = f.read()
    text_head = data[:256].lstrip()
    is_ascii = text_head.startswith(b"solid ") and b"facet " in data[:2048]
    if is_ascii:
        tri_count = data.count(b"facet normal")
        fmt = "ascii"
    else:
        import struct
        if len(data) < 84:
            print(json.dumps({"ok": False, "error": "STL_TRUNCATED"}))
            sys.exit(0)
        tri_count = struct.unpack("<I", data[80:84])[0]
        if 84 + tri_count * 50 != len(data):
            print(json.dumps({"ok": False, "error": "STL_SIZE_MISMATCH", "declaredTriangles": tri_count, "actualBytes": len(data)}))
            sys.exit(0)
        fmt = "binary"
    print(json.dumps({"ok": True, "format": fmt, "triangleCount": tri_count, "byteLength": len(data)}))
else:
    print(json.dumps({"ok": False, "error": f"UNKNOWN_MODE:{mode}"}))
"""


def run_sandboxed_parser(
    mode: str,
    file_path: Path,
    timeout_s: float = MAX_WALL_TIMEOUT_S,
    max_memory_bytes: int = MAX_ADDRESS_SPACE_BYTES,
    max_cpu_s: int = MAX_CPU_SECONDS,
) -> dict[str, Any]:
    """Execute untrusted file parsing inside a network-disabled resource-capped subprocess."""
    if not file_path.exists():
        raise SandboxError(f"File not found: {file_path}")
    size = file_path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise SandboxError(f"File exceeds sandbox max size ({size} > {MAX_FILE_BYTES} bytes).")
    if size == 0:
        return {"ok": False, "error": "EMPTY_FILE"}

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": tempfile.gettempdir(),
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "NO_PROXY": "*",
        "http_proxy": "",
        "https_proxy": "",
    }
    cmd = [
        sys.executable,
        "-I",
        "-c",
        _SANDBOX_WORKER_CODE,
        mode,
        str(file_path.resolve()),
        str(max_memory_bytes),
        str(max_cpu_s),
    ]
    # Add venv site-packages path cleanly via wrapper since -I ignores PYTHONPATH
    venv_runner = (
        f"import sys; sys.path.extend({[p for p in sys.path if 'site-packages' in p]!r});\n"
        + _SANDBOX_WORKER_CODE
    )
    cmd[3] = venv_runner

    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SandboxError(f"Parser sandbox timed out after {timeout_s}s.") from exc

    if proc.returncode != 0:
        err_snip = (proc.stderr or proc.stdout or "").strip()[-400:]
        return {"ok": False, "error": "PARSER_CRASHED", "returncode": proc.returncode, "detail": err_snip}

    out = proc.stdout.strip().splitlines()
    if not out:
        return {"ok": False, "error": "NO_OUTPUT"}
    try:
        return dict(json.loads(out[-1]))
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": "INVALID_JSON_OUTPUT", "detail": str(exc)}
