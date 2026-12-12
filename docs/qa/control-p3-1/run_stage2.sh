#!/usr/bin/env bash
# Run from repo root with the verified backend venv active. Private outputs include replay rows.
set -euo pipefail
umask 077
: "${NSAD_CONTROL_REPLAY_CATALOG:?set to the approved offline catalogue}"
: "${ORACLE:?set to PR 2 audit/mvp/oracle.py}"
printf '%s  %s\n' 90605e85846cd55b500d9ff792651fdb57c8b52cf40e7a07e86bf71ae6c5fead "$ORACLE" | sha256sum --check -
q=docs/qa/control-p3-1
export MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
export NSAD_CONTROL_U_MAX=64 NSAD_CONTROL_L_MAX=64
out=$(mktemp -d)
echo "private output $out"
for r in Standard Optimized; do
  export NSAD_GATE1_PATH=$r
  python -m pytest backend/tests -o addopts='' -q --tb=short | tee "$out/$r.log"
  d=$out/$r
  for step in profile read; do
    python "$q/measure_stage2.py" "$step" "$d" >"$out/$step-$r.json"
  done
  python "$q/measure_auto.py" "$d" >"$out/auto-$r.json"
  python "$q/measure_projection.py" "$d" >"$out/projection-$r.json"
  python scripts/replay_oracle.py "$NSAD_CONTROL_REPLAY_CATALOG/replay-m_384-longest" \
    "$d/records.jsonl" "$ORACLE" "$r" >"$out/oracle-$r.json"
  python "$q/measure_stage2.py" cold "$d" >"$out/cold-$r.json"
  for args in "400 64 64" "1200 64 64" "4000 64 64" "1200 5 64" "1200 32 64" "1200 65 64" "1200 64 65"; do
    read -r n u width <<< "$args"
    python "$q/tag_budget.py" "$n" "$u" "$width" >> "$out/tags-$r.jsonl"
  done
done
