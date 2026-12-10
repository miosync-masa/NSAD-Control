#!/usr/bin/env bash
# One-shot local setup: locked backend dependencies, the pinned NSAD wheel, the frontend build.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r backend/requirements.lock
.venv/bin/python scripts/build_nsad_wheel.py "$@"        # clones NSAD at the pinned commit, checks SHA-256
.venv/bin/python scripts/install_nsad_wheel.py
.venv/bin/python -m pip install --require-hashes -r deploy/control-build-requirements.txt
.venv/bin/python -m pip install --no-deps --no-build-isolation -e backend
if [ "${NSAD_CONTROL_DEV:-0}" = "1" ]; then
  .venv/bin/python -m pip install --require-hashes -r backend/requirements-dev.lock
fi
(cd frontend && npm ci && npm run build)
echo "setup complete: .venv/bin/python -m nsad_control  ->  http://127.0.0.1:8765/"
