#!/usr/bin/env bash
set -euo pipefail

# OPS-12 Independent clean restore & verification drill
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_FILE="${1:-$ROOT_DIR/ops/backups/latest.tar.gz}"

if [ ! -f "$BACKUP_FILE" ]; then
  echo "Backup archive not found: $BACKUP_FILE" >&2
  exit 1
fi

RESTORE_DIR="$(mktemp -d)"
trap 'rm -rf "$RESTORE_DIR"' EXIT

tar -xzf "$BACKUP_FILE" -C "$RESTORE_DIR"
(cd "$RESTORE_DIR" && sha256sum -c MANIFEST.sha256 >/dev/null)

if [ -f "$RESTORE_DIR/opensolid.db" ]; then
  PYTHONPATH="$ROOT_DIR/backend" "$ROOT_DIR/.venv/bin/python" -c "
import sqlite3
conn = sqlite3.connect('$RESTORE_DIR/opensolid.db')
cur = conn.cursor()
cur.execute('SELECT count(*) FROM projects')
projects = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM artifacts')
artifacts = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM revisions')
revs = cur.fetchone()[0]
assert projects >= 1 and artifacts >= 1 and revs >= 1, f'Empty restore: {projects}/{artifacts}/{revs}'
print(f'Restore verification OK: projects={projects}, artifacts={artifacts}, revisions={revs}')
"
fi

echo "OPS-12 restore drill PASSED for $BACKUP_FILE"
