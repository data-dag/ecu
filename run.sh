#!/bin/bash
# Start an offline, read-only live dump. Runs until Ctrl-C.
# Uses .venv if present, otherwise python3 from PATH.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  PY="${PYTHON:-$(command -v python3 || true)}"
fi
if [[ -z "$PY" ]]; then
  echo "No Python found. Create .venv or install python3." >&2
  exit 1
fi
exec "$PY" "$ROOT/dump.py" "$@"
