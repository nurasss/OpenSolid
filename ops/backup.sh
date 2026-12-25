#!/usr/bin/env bash
set -euo pipefail

# OPS-12 Consistent backup of the OpenSolid DB + content-addressed blobs. See docs/OPERATIONS.md.
# Exit code: 0 = the finished archive is proven and latest.tar.gz names it, 1 = archive saved but damaged, incomplete or
# impossible to restore, 2 = not created, 3 = archive saved, but nothing proves that it can be restored (for PostgreSQL
# also when BACKUP_TRIAL_DATABASE_URL is unset). latest.tar.gz changes only with exit code 0.
# One run at a time works in BACKUP_DIR, another one waits up to BACKUP_LOCK_TIMEOUT seconds (600).
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT_DIR/ops/python.sh"
exec "$PY" "$ROOT_DIR/ops/backup_tool.py" backup
