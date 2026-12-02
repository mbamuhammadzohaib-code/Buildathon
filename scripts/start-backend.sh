#!/usr/bin/env sh
set -eu

PROJECT_ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cd "$PROJECT_ROOT"

if [ -n "${HISAAB_PYTHON:-}" ]; then
    PYTHON_BIN=$HISAAB_PYTHON
elif [ -x .venv/bin/python ]; then
    PYTHON_BIN=.venv/bin/python
else
    PYTHON_BIN=python3
fi

exec "$PYTHON_BIN" -m uvicorn backend.main:app \
    --host "${HISAAB_HOST:-127.0.0.1}" --port "${PORT:-${HISAAB_PORT:-8000}}" "$@"
