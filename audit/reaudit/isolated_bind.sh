#!/usr/bin/env bash
# Run from the audited checkout after scripts/setup.sh. No container ports or network.
set -euo pipefail
docker run --rm --network none --mount "type=bind,src=$PWD,dst=/source,readonly" \
  -e PYTHONPATH=/source/backend:/source/.venv/lib/python3.13/site-packages \
  -e OPENBLAS_NUM_THREADS=1 \
  python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 \
  sh -ec '
    for bind in 0.0.0.0 ::; do
      result=0
      message=$(timeout 12 python -m nsad_control --host "$bind" --port 8840 2>&1) || result=$?
      test "$result" -eq 2
      printf "%s\n" "$message" | grep -F "refusing to listen"
      printf "bind=%s exit=%s\n" "$bind" "$result"
    done
  '
