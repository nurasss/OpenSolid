"""Generate v1.1.0 release provenance, SHA-256 checksums, and Ed25519 signature (CI-01).

Uses a persistent Ed25519 private key stored OUTSIDE the repository:
  - Env var `OPENSOLID_RELEASE_PRIVKEY_PATH` (recommended in CI secrets / KMS export)
  - Fallback local dev key: `~/.opensolid_keys/opensolid_release_ed25519.pem`
Never writes a private key into the repository; publishes `qa/reports/release_pubkey.pem`
so anyone can independently verify via `scripts/verify_release.py`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_KEY_PATH = Path.home() / ".opensolid_keys" / "opensolid_release_ed25519.pem"
SKIP_NAMES = {"SHA256SUMS", "provenance.json", "provenance.sig.b64", "release_pubkey.pem"}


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


def load_or_create_private_key() -> tuple[Ed25519PrivateKey, str, str]:
    env_path = os.getenv("OPENSOLID_RELEASE_PRIVKEY_PATH")
    key_path = Path(env_path) if env_path else DEFAULT_KEY_PATH
    key_source = "env:OPENSOLID_RELEASE_PRIVKEY_PATH" if env_path else "persistent-local-key"

    if key_path.is_file():
        data = key_path.read_bytes()
        loaded = serialization.load_pem_private_key(data, password=None)
        if not isinstance(loaded, Ed25519PrivateKey):
            raise TypeError(f"Expected Ed25519 private key at {key_path}")
        priv = loaded
        status = "loaded-existing"
    else:
        if os.getenv("OPENSOLID_REQUIRE_EXISTING_KEY", "").lower() in ("1", "true", "yes"):
            raise FileNotFoundError(f"Signing key missing at {key_path}")
        key_path.parent.mkdir(parents=True, exist_ok=True)
        priv = Ed25519PrivateKey.generate()
        pem = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        key_path.write_bytes(pem)
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
        status = "generated-persistent"

    return priv, key_source, status


def collect_targets() -> list[Path]:
    targets: list[Path] = []
    for sub in ("qa/evidence", "qa/reports"):
        base = ROOT / sub
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and p.name not in SKIP_NAMES and "tmp_e2e" not in p.parts:
                targets.append(p)
    # Include key release metadata & verbatim acceptance suite so provenance binds them too.
    for rel in (
        "backend/tests_acceptance/test_opensolid_acceptance.py",
        "frontend/package.json",
        "src-tauri/Cargo.toml",
        "src-tauri/tauri.conf.json",
        "qa/OpenSolid-TZ-QA.csv",
        "qa/v1.2.0-rc3/Results.csv",
        "qa/v1.2.0-rc3/completeness.json",
    ):
        p = ROOT / rel
        if p.is_file() and p not in targets:
            targets.append(p)
    dist_dir = ROOT / "dist"
    if dist_dir.is_dir():
        for p in sorted(dist_dir.iterdir()):
            if p.is_file() and (p.name.endswith(".deb") or p.name.endswith(".tar.gz")) and p not in targets:
                targets.append(p)
    return sorted(targets, key=lambda x: x.relative_to(ROOT).as_posix())


def main() -> None:
    rep_dir = ROOT / "qa" / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)

    priv, key_source, key_status = load_or_create_private_key()
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_fp = hashlib.sha256(pub_pem).hexdigest()

    targets = collect_targets()
    lines = [f"{sha256_file(p)}  {p.relative_to(ROOT).as_posix()}" for p in targets]
    sums_path = rep_dir / "SHA256SUMS"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    provenance = {
        "product": "OpenSolid",
        "version": "1.2.0-rc3",
        "organization": "NURAS LABS",
        "commit": git_head(),
        "builtAtUtc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "checksumFile": "qa/reports/SHA256SUMS",
        "checksumFileSha256": sha256_file(sums_path),
        "artifactCount": len(targets),
        "signingKeySource": key_source,
        "signingKeyStatus": key_status,
        "publicKeyFile": "qa/reports/release_pubkey.pem",
        "publicKeySha256": pub_fp,
        "signingKeyNote": "Signed with persistent Ed25519 key outside repository; verify via scripts/verify_release.py.",
    }
    prov_path = rep_dir / "provenance.json"
    prov_bytes = json.dumps(provenance, indent=2).encode("utf-8")
    prov_path.write_bytes(prov_bytes)

    sig = priv.sign(prov_bytes)
    (rep_dir / "provenance.sig.b64").write_text(base64.b64encode(sig).decode("ascii"), encoding="utf-8")
    (rep_dir / "release_pubkey.pem").write_bytes(pub_pem)
    print(
        f"Provenance signed for commit {provenance['commit']} "
        f"({len(targets)} files, pubkey sha256={pub_fp[:16]}..., status={key_status})."
    )


if __name__ == "__main__":
    main()
