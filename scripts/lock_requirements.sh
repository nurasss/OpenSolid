#!/usr/bin/env bash
# Rewrites the two lock files (Linux and Windows together, with hashes). Needs uv. Versions already locked are kept;
# pass --upgrade to move them.
set -euo pipefail
cd "$(dirname "$0")/../backend"
for name in requirements requirements-dev; do
  "${UV:-uv}" pip compile --universal --python-version 3.12 --generate-hashes --no-header --quiet "$@" "$name.in" -o "$name.lock"
done
