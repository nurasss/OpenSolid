#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

echo "=== [1/8] Python lint (ruff) & typecheck (mypy) ==="
.venv/bin/ruff check backend/app
PYTHONPATH=backend .venv/bin/mypy --config-file backend/pyproject.toml backend/app

echo "=== [2/8] Backend pytest suite (CAD, X26-X34, E05, REV/SYNC, SEC, PKG/QA-12, migrations) ==="
PYTHONPATH=backend .venv/bin/pytest backend/tests/ -q --tb=short

echo "=== [3/8] Frontend typecheck, Vitest & Vite build ==="
(cd frontend && npx tsc --noEmit && npm run test && npm run build)

echo "=== [4/8] Rust local_store atomic transaction tests ==="
(cd src-tauri && cargo test --quiet)

echo "=== [5/8] OPS-12 backup & independent restore drill ==="
bash ops/backup.sh
bash ops/restore_verify.sh

echo "=== [6/8] PERF-01/02/03 benchmarks ==="
.venv/bin/python benchmarks/run_benchmarks.py

echo "=== [7/8] Playwright UI-04 E2E acceptance (RU/KK/EN, 200% zoom, keyboard) ==="
.venv/bin/python e2e/test_ui_acceptance.py

echo "=== [8/8] QA evidence pack, SPDX SBOM, SHA256SUMS & Ed25519 signature ==="
.venv/bin/python scripts/generate_qa_evidence.py
.venv/bin/python scripts/generate_sbom.py
.venv/bin/python scripts/sign_release.py

echo "=== ALL OPENSOLID CI-01 CHECKS PASSED ==="
