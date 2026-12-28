"""Stage build/runtime, the server that goes inside the desktop package (docs/ADR-002-desktop-packaging.md).

    python scripts/bundle_runtime.py

Takes a relocatable CPython from the pinned release, installs backend/requirements.lock into it (hashes checked,
wheels only) and adds the server, the backup tool and the licence texts of everything included. Builds for the
platform it runs on. Downloads are kept in .tools/dl and checked before use. Needs only the standard library.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "runtime"
DL = ROOT / ".tools" / "dl"
WINDOWS = os.name == "nt"
RELEASE = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-"
PYTHON = {
    "windows": ("x86_64-pc-windows-msvc", "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da"),
    "linux": ("x86_64-unknown-linux-gnu", "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad"),
}
# Parts of CPython the server never imports
UNUSED = ("tkinter", "idlelib", "turtledemo", "ensurepip", "test", "lib2to3")
# What the geometry kernel's wheel brings along for drawing windows and charts, which the server never does
CHARTS = ("matplotlib", "mpl_toolkits", "pylab.py", "kiwisolver", "contourpy", "PIL", "pillow.libs", "cycler")
# Imports every module of the server, then names every native file and Python package that got loaded
PROBE = r"""
import importlib, json, os, pkgutil, sys
sys.path.insert(0, sys.argv[1])
import app
for module in pkgutil.walk_packages(app.__path__, "app."):
    importlib.import_module(module.name)
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    handles, needed = (wintypes.HMODULE * 4096)(), wintypes.DWORD()
    assert kernel.K32EnumProcessModules(kernel.GetCurrentProcess(), handles, ctypes.sizeof(handles), ctypes.byref(needed))
    files, name = [], ctypes.create_unicode_buffer(1024)
    for handle in handles[: needed.value // ctypes.sizeof(wintypes.HMODULE)]:
        kernel.GetModuleFileNameW(handle, name, 1024)
        files.append(name.value)
else:
    files = [line.split(maxsplit=5)[5].strip() for line in open("/proc/self/maps") if len(line.split(maxsplit=5)) == 6]
print(json.dumps({"files": sorted(set(files)), "modules": sorted({m.split(".")[0] for m in sys.modules})}))
"""
NATIVE = re.compile(r"\.(pyd|dll|so(\.[\d.]+)?)$", re.IGNORECASE)
LICENCE_NAME = re.compile(r"(licen[cs]e|copying|copyright|notice|exception|authors)", re.IGNORECASE)


def fetch_python() -> Path:
    triple, digest = PYTHON["windows" if WINDOWS else "linux"]
    url = f"{RELEASE}{triple}-install_only_stripped.tar.gz"
    archive = DL / url.rsplit("/", 1)[1].replace("%2B", "+")
    if not archive.exists():
        DL.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(url, archive.with_suffix(".part"))
        archive.with_suffix(".part").rename(archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != digest:
        raise SystemExit(f"{archive} does not match the pinned checksum")
    return archive


def site_packages(python: Path) -> Path:
    return python / "Lib" / "site-packages" if WINDOWS else python / "lib" / "python3.12" / "site-packages"


def copy_licences(python: Path, target: Path) -> list[dict[str, object]]:
    """One folder per distribution with every licence file its wheel carries; a list of what is included."""
    listing = []
    for info in sorted(site_packages(python).glob("*.dist-info")):
        metadata = (info / "METADATA").read_text(encoding="utf-8", errors="replace").split("\n\n")[0].splitlines()
        field = {k: v for k, _, v in (line.partition(": ") for line in metadata) if k in ("Name", "Version", "License-Expression", "License")}
        classifiers = [line.split(" :: ")[-1] for line in metadata if line.startswith("Classifier: License")]
        folder = target / f"{field['Name']}-{field['Version']}"
        copied = 0
        record = (info / "RECORD").read_text(encoding="utf-8").splitlines()
        for name in sorted(line.rsplit(",", 2)[0].strip('"') for line in record):
            source = site_packages(python) / name
            if ".." in name or not source.is_file() or source.suffix in (".py", ".pyc", ".pyi", ".so", ".pyd", ".dll"):
                continue
            if LICENCE_NAME.search(source.name) or "/licenses/" in name or "/license_files/" in name:
                destination = folder / name.replace(f"{info.name}/", "")
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
                copied += 1
        if not copied:  # the wheel carries no text: keep what it says about itself
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "METADATA").write_text("\n".join(metadata) + "\n", encoding="utf-8")
        listing.append({
            "name": field["Name"], "version": field["Version"], "files": copied,
            "license": field.get("License-Expression") or "; ".join(classifiers) or field.get("License", "")[:80],
        })
    return listing


def copy_npm_licences(target: Path) -> list[dict[str, object]]:
    """The libraries compiled into the interface: the runtime dependencies of package-lock.json."""
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    listing = []
    for path, entry in sorted(lock["packages"].items()):
        if not path or entry.get("dev"):
            continue
        source = ROOT / "frontend" / path
        name = path.split("node_modules/")[-1]
        folder = target / f"{name.replace('/', '__')}-{entry['version']}"
        files = [f for f in source.iterdir() if f.is_file() and LICENCE_NAME.search(f.name)]
        folder.mkdir(parents=True, exist_ok=True)
        for f in files or [source / "package.json"]:
            shutil.copyfile(f, folder / f.name)
        listing.append({"name": name, "version": entry["version"], "license": entry.get("license", ""), "files": len(files)})
    return listing


def copy_cargo_licences(target: Path) -> list[dict[str, object]]:
    """The crates compiled into the window for this platform."""
    triple = PYTHON["windows" if WINDOWS else "linux"][0]
    metadata = json.loads(subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--locked", "--filter-platform", triple],
        cwd=ROOT / "src-tauri", check=True, capture_output=True, encoding="utf-8",
    ).stdout)
    used = {node["id"] for node in metadata["resolve"]["nodes"]}
    listing = []
    for package in sorted(metadata["packages"], key=lambda p: (p["name"], p["version"])):
        if package["id"] not in used or package["source"] is None:
            continue
        source = Path(package["manifest_path"]).parent
        files = [f for f in source.iterdir() if f.is_file() and LICENCE_NAME.search(f.name)]
        folder = target / f"{package['name']}-{package['version']}"
        folder.mkdir(parents=True, exist_ok=True)
        for f in files or [source / "Cargo.toml"]:
            shutil.copyfile(f, folder / f.name)
        listing.append({"name": package["name"], "version": package["version"], "license": package["license"], "files": len(files)})
    return listing


def trim(python: Path, executable: Path) -> None:
    """Remove the VTK libraries the server does not load and the chart libraries it does not import (size, SLD-PKG)."""
    out = subprocess.run(
        [str(executable), "-I", "-B", "-c", PROBE, str(ROOT / "backend")], check=True, capture_output=True, encoding="utf-8"
    ).stdout
    loaded = json.loads(out.strip().splitlines()[-1])
    used = {os.path.normcase(os.path.realpath(f)) for f in loaded["files"]}
    site = site_packages(python)
    vtk = [f for folder in ("vtkmodules", "vtk.libs") for f in (site / folder).rglob("*") if f.is_file() and NATIVE.search(f.name)]
    unused = [f for f in vtk if os.path.normcase(os.path.realpath(f)) not in used]
    if len(unused) == len(vtk):
        raise SystemExit("The probe saw no VTK library loaded: nothing can be said to be unused")
    for f in unused:
        f.unlink(missing_ok=True)
    for name in CHARTS:
        if name.split(".")[0] in loaded["modules"]:
            raise SystemExit(f"{name} is imported by the server and cannot be removed")
        path = site / name
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    print(f"Removed {len(unused)} of {len(vtk)} VTK libraries and the chart libraries")


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    with tarfile.open(fetch_python()) as archive:
        archive.extractall(OUT, filter="data")
    python = OUT / "python"
    executable = python / ("python.exe" if WINDOWS else "bin/python3")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PIP_CACHE_DIR": str(ROOT / ".tools" / "pip-cache")}
    env.pop("PYTHONPATH", None)
    subprocess.run(
        [str(executable), "-I", "-m", "pip", "install", "--no-compile", "--require-hashes", "--only-binary=:all:",
         "--disable-pip-version-check", "-r", str(ROOT / "backend" / "requirements.lock")],
        check=True, env=env,
    )

    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    for name in ("app", "alembic"):
        shutil.copytree(ROOT / "backend" / name, OUT / "backend" / name, ignore=ignore)
    for name in ("alembic.ini", "run_desktop.py", "requirements.lock"):
        shutil.copyfile(ROOT / "backend" / name, OUT / "backend" / name)
    shutil.copytree(ROOT / "ops", OUT / "ops", ignore=shutil.ignore_patterns("__pycache__", "*.sh", "backups"))
    (OUT / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts" / "check_links.py", OUT / "scripts" / "check_links.py")
    for name in ("backup.cmd", "restore_verify.cmd") if WINDOWS else ():
        shutil.copyfile(ROOT / "ops" / name, OUT / name)

    licences = OUT / "licenses"
    listing = {
        "python": copy_licences(python, licences / "python"),
        "npm": copy_npm_licences(licences / "npm"),
        "cargo": copy_cargo_licences(licences / "cargo"),
    }
    for name in ("LICENSE.txt", "LICENSE"):
        for found in (python / name, python / "lib" / "python3.12" / name, python / "Lib" / name):
            if found.is_file():
                shutil.copyfile(found, licences / "CPython-LICENSE.txt")
    shutil.copytree(ROOT / "packaging" / "licenses" / ("windows" if WINDOWS else "linux"), licences / "bundled-with-python")
    (licences / "INDEX.json").write_text(json.dumps(listing, indent=1, ensure_ascii=False), encoding="utf-8")

    # pip and the unused parts go after their licences are recorded
    trim(python, executable)
    for path in list(site_packages(python).glob("pip*")) + [p for n in UNUSED for p in python.rglob(n) if p.parent.name in ("Lib", "python3.12")]:
        shutil.rmtree(path)
    for extra in ("tcl", "include", "share"):
        shutil.rmtree(python / extra, ignore_errors=True)
    # Compiled once here: the installed folder is read only, and the result does not depend on file times
    subprocess.run(
        [str(executable), "-I", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", str(python), str(OUT / "backend"), str(OUT / "ops")],
        check=False, env={k: v for k, v in env.items() if k != "PYTHONDONTWRITEBYTECODE"}, stdout=subprocess.DEVNULL,
    )
    total = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"{OUT}: {total / 1e6:.0f} MB, {len(listing['python'])} Python, {len(listing['npm'])} npm, {len(listing['cargo'])} crate licences")


if __name__ == "__main__":
    sys.exit(main())
