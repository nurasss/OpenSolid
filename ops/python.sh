# Sourced by backup.sh and restore_verify.sh: picks the interpreter for ops/backup_tool.py.
# Order: $PYTHON, the project .venv, python3 from PATH. Python 3.12+ is required.
if [ -n "${PYTHON:-}" ]; then
  PY="$PYTHON"
elif [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  PY="$ROOT_DIR/.venv/bin/python"
else
  PY=python3
fi
if ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
  echo "Python 3.12+ is required, '$PY' is missing or older. Create .venv or set PYTHON=/path/to/python3.12" >&2
  exit 2
fi
