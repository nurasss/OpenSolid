#!/usr/bin/env bash
set -euo pipefail

# OPS-12 Independent clean restore & verification drill (SQLite & PostgreSQL). See docs/OPERATIONS.md.
# Exit code: 0 = restored and verified, 1 = damaged or incomplete, 2 = check not done,
# 3 = no damage found, but not everything could be checked (PostgreSQL archive not restored because
# VERIFY_DATABASE_URL is unset, the restore was interrupted or refused by its server, or no .sha256 next to the archive).
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT_DIR/ops/python.sh"
exec "$PY" "$ROOT_DIR/ops/backup_tool.py" verify "$@"
