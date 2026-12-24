#!/usr/bin/env bash
set -euo pipefail

# OPS-12 Consistent backup script for OpenSolid DB + content-addressed blobs
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA_DIR="${OPENSOLID_DATA_DIR:-$ROOT_DIR/data}"
BACKUP_DIR="${BACKUP_DIR:-$ROOT_DIR/ops/backups}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_ARCHIVE="$BACKUP_DIR/opensolid-backup-${STAMP}.tar.gz"
LATEST_LINK="$BACKUP_DIR/latest.tar.gz"

mkdir -p "$BACKUP_DIR" "$DATA_DIR/blobs"

# Ensure database exists and is seeded cleanly before snapshot
if [ ! -f "$DATA_DIR/opensolid.db" ] && [ -z "${DATABASE_URL:-}" ]; then
  PYTHONPATH="$ROOT_DIR/backend" "$ROOT_DIR/.venv/bin/python" -c "
from app.db.session import Base, engine, SessionLocal
from app.services.seed_service import seed_demo_project
Base.metadata.create_all(bind=engine)
with SessionLocal() as db:
    seed_demo_project(db)
"
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

if [ -n "${DATABASE_URL:-}" ] && echo "$DATABASE_URL" | grep -q "^postgresql"; then
  pg_dump "$DATABASE_URL" -Fc -f "$STAGE/opensolid.pgdump"
else
  # Consistent online SQLite backup via Python sqlite3.backup API
  "$ROOT_DIR/.venv/bin/python" -c "
import sqlite3, pathlib
src = sqlite3.connect('$DATA_DIR/opensolid.db')
dst = sqlite3.connect('$STAGE/opensolid.db')
src.backup(dst)
dst.close(); src.close()
"
fi

cp -a "$DATA_DIR/blobs" "$STAGE/blobs"
(cd "$STAGE" && find . -type f ! -name 'MANIFEST.sha256' | sort | xargs sha256sum > MANIFEST.sha256)
tar -czf "$OUT_ARCHIVE" -C "$STAGE" .
sha256sum "$OUT_ARCHIVE" > "${OUT_ARCHIVE}.sha256"
ln -sf "$OUT_ARCHIVE" "$LATEST_LINK"

echo "Backup created: $OUT_ARCHIVE"
