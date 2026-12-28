"""Generate SPDX 2.3 SBOM from the Python, npm and Rust lock files (CI-01). Usage: generate_sbom.py [out.json]"""

from __future__ import annotations

import json
import re
import sys
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _package(ecosystem: str, supplier: str, purl: str, name: str, version: str) -> dict[str, object]:
    safe = "".join(c for c in name if c.isalnum())
    return {
        "SPDXID": f"SPDXRef-{ecosystem}-{safe}-{version}",
        "name": name,
        "versionInfo": version,
        "downloadLocation": "NOASSERTION",
        "supplier": f"Organization: {supplier}",
        "externalRefs": [{
            "referenceCategory": "PACKAGE-MANAGER",
            "referenceType": "purl",
            "referenceLocator": f"pkg:{purl}/{name}@{version}",
        }],
    }


def locked_packages() -> list[dict[str, object]]:
    """What the three lock files fix, not what happens to be installed on the machine that runs this."""
    python = re.findall(r"^([A-Za-z0-9_.\-]+)==([^ ;\\]+)", (ROOT / "backend" / "requirements.lock").read_text(encoding="utf-8"), re.M)
    packages = [_package("Py", "PyPI", "pypi", name.lower(), version) for name, version in sorted(python)]
    npm = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    used = {(path.split("node_modules/")[-1], entry["version"]) for path, entry in npm.items() if path and not entry.get("dev")}
    packages += [_package("Npm", "npm", "npm", name, version) for name, version in sorted(used)]
    cargo = tomllib.loads((ROOT / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8"))["package"]
    packages += [_package("Cargo", "crates.io", "cargo", p["name"], p["version"]) for p in cargo if "source" in p]
    return packages


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "qa" / "reports" / "sbom.spdx.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    packages = locked_packages()

    sbom = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "OpenSolid-1.2.0-rc3",
        "documentNamespace": f"https://opensolid.nuraslabs.local/spdx/{uuid.uuid4()}",
        "creationInfo": {
            "created": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "creators": ["Tool: opensolid-generate_sbom.py"],
        },
        "packages": packages,
    }
    out_path.write_text(json.dumps(sbom, indent=2), encoding="utf-8")
    print(f"SPDX SBOM written: {out_path} ({len(packages)} packages)")


if __name__ == "__main__":
    main()
