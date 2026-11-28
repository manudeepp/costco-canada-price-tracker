#!/usr/bin/env bash
set -euo pipefail

WEB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -x "${WEB_DIR}/venv/bin/python3" ]]; then
  PYTHON_BIN="${WEB_DIR}/venv/bin/python3"
elif [[ -x "${WEB_DIR}/../engine/venv/bin/python3" ]]; then
  PYTHON_BIN="${WEB_DIR}/../engine/venv/bin/python3"
elif [[ -x "${WEB_DIR}/../costco-tracker/venv/bin/python3" ]]; then
  PYTHON_BIN="${WEB_DIR}/../costco-tracker/venv/bin/python3"
else
  PYTHON_BIN="python3"
fi

exec "${PYTHON_BIN}" "${WEB_DIR}/app/server.py"
