"""Generate release provenance, SHA-256 checksums, and Ed25519 signature (CI-01)."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def git_head() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "uncommitted"


def main() -> None:
    rep_dir = ROOT / "qa" / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)

    targets = []
    for sub in ("qa/evidence", "qa/reports"):
        base = ROOT / sub
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and p.name not in ("SHA256SUMS", "provenance.json", "provenance.sig.b64", "release_pubkey.pem") and "tmp_e2e" not in p.parts:
                targets.append(p)

    lines = []
    for p in targets:
        rel = p.relative_to(ROOT).as_posix()
        lines.append(f"{sha256_file(p)}  {rel}")
    sums_path = rep_dir / "SHA256SUMS"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    provenance = {
        "product": "OpenSolid",
        "version": "1.0.0",
        "organization": "NURAS LABS",
        "commit": git_head(),
        "builtAtUtc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "checksumFile": "qa/reports/SHA256SUMS",
        "checksumFileSha256": sha256_file(sums_path),
        "artifactCount": len(targets),
        "signingKeyNote": "Ephemeral Ed25519 release verification keypair (replace with HSM/KMS key in production CI).",
    }
    prov_path = rep_dir / "provenance.json"
    prov_bytes = json.dumps(provenance, indent=2).encode("utf-8")
    prov_path.write_bytes(prov_bytes)

    # Sign provenance with Ed25519 and save public key only (never commit private key!)
    priv = Ed25519PrivateKey.generate()
    sig = priv.sign(prov_bytes)
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    (rep_dir / "provenance.sig.b64").write_text(base64.b64encode(sig).decode("ascii"), encoding="utf-8")
    (rep_dir / "release_pubkey.pem").write_bytes(pub_pem)
    print(f"Provenance signed for commit {provenance['commit']} ({len(targets)} files checksummed).")


if __name__ == "__main__":
    main()
