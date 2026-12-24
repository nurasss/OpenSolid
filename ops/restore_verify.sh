#!/usr/bin/env bash
set -euo pipefail

# OPS-12 Independent clean restore & verification drill (SQLite & PostgreSQL)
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
cur.execute('PRAGMA integrity_check')
integrity = cur.fetchone()[0]
assert integrity == 'ok', f'SQLite integrity_check failed: {integrity}'
cur.execute('SELECT count(*) FROM projects')
projects = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM artifacts')
artifacts = cur.fetchone()[0]
cur.execute('SELECT count(*) FROM revisions')
revs = cur.fetchone()[0]
assert projects >= 1 and artifacts >= 1 and revs >= 1, f'Empty restore: {projects}/{artifacts}/{revs}'
print(f'SQLite restore verification OK: integrity={integrity}, projects={projects}, artifacts={artifacts}, revisions={revs}')
"
fi

if [ -f "$RESTORE_DIR/opensolid.pgdump" ]; then
  if ! command -v pg_restore >/dev/null 2>&1; then
    echo "pg_restore is required to verify PostgreSQL archive opensolid.pgdump" >&2
    exit 1
  fi
  pg_restore --list "$RESTORE_DIR/opensolid.pgdump" >/dev/null
  echo "PostgreSQL archive structure OK (pg_restore --list passed)."
  if [ -n "${VERIFY_DATABASE_URL:-}" ]; then
    pg_restore --clean --if-exists --no-owner --no-privileges --dbname="$VERIFY_DATABASE_URL" "$RESTORE_DIR/opensolid.pgdump"
    PYTHONPATH="$ROOT_DIR/backend" "$ROOT_DIR/.venv/bin/python" -c "
import os
from sqlalchemy import create_engine, text
eng = create_engine(os.environ['VERIFY_DATABASE_URL'])
with eng.connect() as conn:
    projects = conn.execute(text('SELECT count(*) FROM projects')).scalar_one()
    artifacts = conn.execute(text('SELECT count(*) FROM artifacts')).scalar_one()
    revs = conn.execute(text('SELECT count(*) FROM revisions')).scalar_one()
assert projects >= 1 and artifacts >= 1 and revs >= 1, f'Empty PG restore: {projects}/{artifacts}/{revs}'
print(f'PostgreSQL live restore verification OK: projects={projects}, artifacts={artifacts}, revisions={revs}')
"
  else
    echo "Note: VERIFY_DATABASE_URL unset; live pg_restore replay skipped (archive TOC verified)."
  fi
fi

echo "OPS-12 restore drill PASSED for $BACKUP_FILE"
