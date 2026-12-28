#!/usr/bin/env bash
# Every check of a change in one place, for a developer machine and for CI (SLD-CI). Run on Linux.
#   OPENSOLID_TEST_PG_URL / OPS_TEST_PG_URL   an empty PostgreSQL: without it the PostgreSQL tests are skipped
#   OPENSOLID_CI_PACKAGE=1                    also build the Ubuntu package
#   OPENSOLID_CI_E2E=0                        leave out the browser tests (they need Playwright browsers)
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"
export PYTHONDONTWRITEBYTECODE=1
step() { printf '\n=== %s ===\n' "$*"; }

step "Python environment from the lock file"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q --only-binary=:all: --require-hashes -r backend/requirements-dev.lock
PY="$ROOT_DIR/.venv/bin/python"

step "Lint and types"
.venv/bin/ruff check backend/app scripts/bundle_runtime.py scripts/generate_sbom.py
PYTHONPATH=backend .venv/bin/mypy --config-file backend/pyproject.toml backend/app

step "Backend tests"
PYTHONPATH=backend "$PY" -m pytest backend/tests -q -p no:cacheprovider
step "Acceptance tests of the review (separate process)"
PYTHONPATH=backend "$PY" -m pytest backend/tests_acceptance/test_opensolid_acceptance.py -q -p no:cacheprovider

step "Interface: types, tests, build"
(cd frontend && npm ci --no-audit --no-fund && npx tsc --noEmit && npm test && npm run build)

step "Desktop shell"
(cd src-tauri && cargo test --locked --quiet && cargo build --release --locked --features custom-protocol --quiet)

step "Backup and restore drill"
drill="$(mktemp -d)"
trap 'rm -rf "$drill"' EXIT
OPENSOLID_BACKUP_SEED_DEMO=1 OPENSOLID_DATA_DIR="$drill/data" BACKUP_DIR="$drill/backups" PYTHON="$PY" bash ops/backup.sh
BACKUP_DIR="$drill/backups" PYTHON="$PY" bash ops/restore_verify.sh

if [ "${OPENSOLID_CI_E2E:-1}" = 1 ]; then
  for browser in chromium firefox; do
    step "Browser tests: $browser"
    OPENSOLID_E2E_BROWSER=$browser PYTHONPATH=backend "$PY" -m pytest e2e -q -p no:cacheprovider
  done
  step "Offline interface acceptance"
  PYTHONPATH=backend "$PY" e2e/test_ui_acceptance.py
fi

step "SBOM from the lock files"
"$PY" scripts/generate_sbom.py "$drill/sbom.spdx.json"

if [ "${OPENSOLID_CI_PACKAGE:-0}" = 1 ]; then
  step "Ubuntu package"
  bash scripts/build_deb.sh
fi

step "ALL OPENSOLID CHECKS PASSED"
