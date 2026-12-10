#!/usr/bin/env bash
# Run from a checkout set up by scripts/setup.sh. Docker exposes no ports here.
set -euo pipefail
docker run --rm -i --network none \
  --mount "type=bind,src=$PWD,dst=/source,readonly" \
  -e PYTHONPATH=/source/backend:/source/.venv/lib/python3.13/site-packages \
  -e NSAD_CONTROL_STORAGE=/tmp/control-state -e OPENBLAS_NUM_THREADS=1 \
  python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 \
  sh -ec 'python -m nsad_control --host 0.0.0.0 --port 8765 </dev/null & pid=$!; trap "kill $pid" EXIT; python -' \
  < audit/mvp/check_bind.py
