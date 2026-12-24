"""Verify OpenSolid release checksums, provenance integrity, and Ed25519 signature (CI-01)."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[1]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify() -> None:
    rep_dir = ROOT / "qa" / "reports"
    prov_path = rep_dir / "provenance.json"
    sig_path = rep_dir / "provenance.sig.b64"
    pub_path = rep_dir / "release_pubkey.pem"
    sums_path = rep_dir / "SHA256SUMS"

    for p in (prov_path, sig_path, pub_path, sums_path):
        if not p.is_file():
            raise FileNotFoundError(f"Missing release verification file: {p}")

    prov_bytes = prov_path.read_bytes()
    prov = json.loads(prov_bytes.decode("utf-8"))
    pub_bytes = pub_path.read_bytes()
    pub = serialization.load_pem_public_key(pub_bytes)
    if not isinstance(pub, Ed25519PublicKey):
        raise TypeError("release_pubkey.pem is not an Ed25519 public key")

    # 1. Verify public key fingerprint matches provenance
    pub_fp = hashlib.sha256(pub_bytes).hexdigest()
    expected_fp = prov.get("publicKeySha256")
    if expected_fp and expected_fp != pub_fp:
        raise ValueError(f"Public key SHA-256 mismatch: expected {expected_fp}, got {pub_fp}")

    # 2. Verify Ed25519 signature over exact provenance.json bytes
    sig = base64.b64decode(sig_path.read_text(encoding="utf-8").strip())
    try:
        pub.verify(sig, prov_bytes)
    except InvalidSignature as exc:
        raise ValueError("Ed25519 signature verification FAILED for provenance.json") from exc

    # 3. Verify SHA256SUMS file hash matches provenance
    actual_sums_sha = sha256_file(sums_path)
    if actual_sums_sha != prov.get("checksumFileSha256"):
        raise ValueError(
            f"SHA256SUMS hash mismatch: expected {prov.get('checksumFileSha256')}, got {actual_sums_sha}"
        )

    # 4. Verify every listed artifact checksum
    checked = 0
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        expected_hash, rel_path = line.split("  ", 1)
        file_path = ROOT / rel_path
        if not file_path.is_file():
            raise FileNotFoundError(f"Checksummed file missing: {rel_path}")
        actual_hash = sha256_file(file_path)
        if actual_hash != expected_hash:
            raise ValueError(f"Checksum mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}")
        checked += 1

    if checked != prov.get("artifactCount"):
        raise ValueError(f"Artifact count mismatch: provenance={prov.get('artifactCount')}, checked={checked}")

    print(
        f"Release verification PASSED: version={prov.get('version')}, commit={prov.get('commit')}, "
        f"files_verified={checked}, pubkey_sha256={pub_fp[:16]}..."
    )


if __name__ == "__main__":
    try:
        verify()
    except Exception as exc:
        print(f"Release verification FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
