"""Generate SPDX 2.3 SBOM listing Python and npm dependencies (CI-01)."""

from __future__ import annotations

import importlib.metadata as md
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    out_path = ROOT / "qa" / "reports" / "sbom.spdx.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    packages = []

    for dist in sorted(md.distributions(), key=lambda d: d.metadata["Name"].lower()):
        name = dist.metadata["Name"]
        ver = dist.version
        packages.append({
            "SPDXID": f"SPDXRef-Py-{''.join(c for c in name if c.isalnum())}-{ver}",
            "name": name,
            "versionInfo": ver,
            "downloadLocation": "NOASSERTION",
            "supplier": "Organization: PyPI",
            "externalRefs": [{
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator": f"pkg:pypi/{name.lower()}@{ver}",
            }],
        })

    pkg_json = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    for section in ("dependencies", "devDependencies"):
        for name, ver in sorted(pkg_json.get(section, {}).items()):
            safe = "".join(c for c in name if c.isalnum())
            packages.append({
                "SPDXID": f"SPDXRef-Npm-{safe}",
                "name": name,
                "versionInfo": ver,
                "downloadLocation": "NOASSERTION",
                "supplier": "Organization: npm",
                "externalRefs": [{
                    "referenceCategory": "PACKAGE-MANAGER",
                    "referenceType": "purl",
                    "referenceLocator": f"pkg:npm/{name}@{ver.lstrip('^~')}",
                }],
            })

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
