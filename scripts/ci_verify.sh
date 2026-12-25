#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

echo "=== [1/9] Python lint (ruff) & typecheck (mypy) ==="
.venv/bin/ruff check backend/app
PYTHONPATH=backend .venv/bin/mypy --config-file backend/pyproject.toml backend/app

echo "=== [2/9] Alembic migrations (from backend/) & Backend pytest suite ==="
(cd backend && PYTHONPATH=. ../.venv/bin/alembic -c alembic.ini upgrade head)
PYTHONPATH=backend .venv/bin/pytest backend/tests/ -q --tb=short

echo "=== [3/9] Verbatim 5 review acceptance tests (separate pytest process) ==="
PYTHONPATH=backend .venv/bin/pytest backend/tests_acceptance/test_opensolid_acceptance.py -q --tb=short

echo "=== [4/9] Frontend typecheck, Vitest & Vite build ==="
(cd frontend && npx tsc --noEmit && npm run test && npm run build)

echo "=== [5/9] Rust local_store tests & Tauri v2 desktop release binary ==="
(cd src-tauri && cargo test --lib --quiet && cargo build --release --quiet)

echo "=== [6/9] OPS-12 backup & independent restore drill ==="
OPENSOLID_BACKUP_SEED_DEMO=1 bash ops/backup.sh
bash ops/restore_verify.sh

echo "=== [7/9] PERF-01/02/03 honest benchmarks (real HTTP ack + uncached + incremental) ==="
.venv/bin/python benchmarks/run_benchmarks.py

echo "=== [8/9] Strict Offline Playwright UI-04 E2E acceptance ==="
.venv/bin/python e2e/test_ui_acceptance.py
.venv/bin/pytest e2e/test_conflict_recovery.py -q --tb=short

echo "=== [9/9] QA evidence pack, SPDX SBOM, SHA256SUMS, Ed25519 sign & independent verify ==="
.venv/bin/python scripts/generate_qa_evidence.py
.venv/bin/python scripts/generate_sbom.py
.venv/bin/python scripts/sign_release.py
.venv/bin/python scripts/verify_release.py

echo "=== ALL OPENSOLID v1.1.0 CI-01 CHECKS PASSED ==="
