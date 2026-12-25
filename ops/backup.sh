#!/usr/bin/env bash
set -euo pipefail

# OPS-12 Consistent backup of the OpenSolid DB + content-addressed blobs. See docs/OPERATIONS.md.
# Exit code: 0 = created and checked, 1 = archive created but its content is incomplete, 2 = not created.
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
. "$ROOT_DIR/ops/python.sh"
exec "$PY" "$ROOT_DIR/ops/backup_tool.py" backup
