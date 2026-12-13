#!/usr/bin/env python3
"""Section 3 Independent Closure Audit Probe: F05/F06 Local Performance Non-Regression
(`aa53c50` vs `dadbbd0`, 3 alternating subprocess trials on real `ext4` at 68,385 coordinates
+ 4,096 real Alibaba `m_384` rows)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
PR27_PERF_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-closure" / "probe_closure_hmac_perf.py"
EXPECTED_PR27_PERF_SHA256 = "6c30d35bed50565ab550f91bdc60b1d5c330b6ee4988fd279299333754e8a963"


def _spawn_perf_worker(
    codebase_root: Path, work_dir: Path, catalog: Path, trial_idx: int, label: str
) -> dict[str, Any]:
    actual_sha = hashlib.sha256(PR27_PERF_PROBE.read_bytes()).hexdigest()
    if actual_sha != EXPECTED_PR27_PERF_SHA256:
        raise RuntimeError(f"PR #27 HMAC perf probe SHA-256 mismatch: {actual_sha}")
    out_file = work_dir / f"perf_{label}_t{trial_idx}.json"
    env = {
        **os.environ,
        "PYTHONPATH": str(codebase_root / "backend"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NSAD_GATE1_PATH": "Standard",
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(PR27_PERF_PROBE),
            "--internal-worker",
            "--catalog",
            str(catalog),
            "--work-dir",
            str(work_dir / f"sub_{label}_t{trial_idx}"),
            "--trial-index",
            str(trial_idx),
            "--label",
            label,
            "--output",
            str(out_file),
        ],
        cwd=str(codebase_root),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Perf worker {label} t{trial_idx} failed (rc={proc.returncode}): {proc.stderr[-1500:]}")
    return json.loads(out_file.read_text(encoding="utf-8"))


def run_local_perf(work_dir: Path, catalog: Path, pre_worktree: Path, trials: int) -> dict[str, Any]:
    t0 = time.monotonic()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    before_trials: list[dict[str, Any]] = []
    after_trials: list[dict[str, Any]] = []
    for t_idx in range(trials):
        order = (
            [("before_aa53c50", pre_worktree, before_trials), ("after_dadbbd0", REPO_ROOT, after_trials)]
            if t_idx % 2 == 0
            else [("after_dadbbd0", REPO_ROOT, after_trials), ("before_aa53c50", pre_worktree, before_trials)]
        )
        for lbl, root_p, bucket in order:
            bucket.append(_spawn_perf_worker(root_p, work_dir, catalog, t_idx, lbl))

    def med(items: list[dict[str, Any]], getter: Any) -> float:
        return round(float(statistics.median(getter(x) for x in items)), 3)

    b_clocks_b = int(before_trials[0]["clocks_only_db_bytes"])
    a_clocks_b = int(after_trials[0]["clocks_only_db_bytes"])
    b_full_b = int(before_trials[0]["full_index_db_bytes"])
    a_full_b = int(after_trials[0]["full_index_db_bytes"])
    n_coords = int(after_trials[0]["total_clock_coordinates"])

    medians = {
        "total_clock_coordinates": n_coords,
        "clocks_only_db_bytes": {
            "before_aa53c50": b_clocks_b,
            "after_dadbbd0": a_clocks_b,
            "delta_bytes": a_clocks_b - b_clocks_b,
        },
        "full_index_db_bytes": {
            "before_aa53c50": b_full_b,
            "after_dadbbd0": a_full_b,
            "delta_bytes": a_full_b - b_full_b,
        },
        "single_random_locate_p50_us": {
            "before_aa53c50": med(before_trials, lambda x: x["random_locate_us"]["p50"]),
            "after_dadbbd0": med(after_trials, lambda x: x["random_locate_us"]["p50"]),
        },
        "single_random_locate_p99_us": {
            "before_aa53c50": med(before_trials, lambda x: x["random_locate_us"]["p99"]),
            "after_dadbbd0": med(after_trials, lambda x: x["random_locate_us"]["p99"]),
        },
        "single_sequential_locate_p50_us": {
            "before_aa53c50": med(before_trials, lambda x: x["sequential_locate_us"]["p50"]),
            "after_dadbbd0": med(after_trials, lambda x: x["sequential_locate_us"]["p50"]),
        },
        "index_add_34334_records_ms": {
            "before_aa53c50": med(before_trials, lambda x: x["index_add_34334_records_ms"]),
            "after_dadbbd0": med(after_trials, lambda x: x["index_add_34334_records_ms"]),
        },
        "clock_state_128paged_68385_coords_ms": {
            "before_aa53c50": med(before_trials, lambda x: x["clock_state_68385_coords_median_ms"]),
            "after_dadbbd0": med(after_trials, lambda x: x["clock_state_68385_coords_median_ms"]),
        },
        "index_reference_auto_o1_us": {
            "before_aa53c50": med(before_trials, lambda x: x["index_reference_auto_o1_us"]),
            "after_dadbbd0": med(after_trials, lambda x: x["index_reference_auto_o1_us"]),
        },
        "real_m384_4096_rows_advance_rows_per_sec": {
            "before_aa53c50": med(before_trials, lambda x: x["real_m384_4096_rows"]["advance_rows_per_sec"]),
            "after_dadbbd0": med(after_trials, lambda x: x["real_m384_4096_rows"]["advance_rows_per_sec"]),
        },
        "real_m384_4096_rows_auto_save_ms": {
            "before_aa53c50": med(before_trials, lambda x: x["real_m384_4096_rows"]["auto_save_ms"]),
            "after_dadbbd0": med(after_trials, lambda x: x["real_m384_4096_rows"]["auto_save_ms"]),
        },
        "real_m384_4096_rows_manual_save_ms": {
            "before_aa53c50": med(before_trials, lambda x: x["real_m384_4096_rows"]["manual_save_ms"]),
            "after_dadbbd0": med(after_trials, lambda x: x["real_m384_4096_rows"]["manual_save_ms"]),
        },
    }

    checks = {
        "alternating_trials_completed": len(before_trials) >= 3 and len(after_trials) >= 3,
        "hmac_proof_column_unchanged_zero_storage_delta": (
            all(t["has_hmac_proof_column"] for t in before_trials)
            and all(t["has_hmac_proof_column"] for t in after_trials)
            and a_clocks_b == b_clocks_b
            and a_full_b == b_full_b
        ),
        "single_query_p50_under_500us": medians["single_random_locate_p50_us"]["after_dadbbd0"] < 500.0,
        "auto_save_clock_reference_o1_under_100us": medians["index_reference_auto_o1_us"]["after_dadbbd0"] < 100.0,
        "paged_128_clock_state_under_2000ms_at_34k_rows": (
            medians["clock_state_128paged_68385_coords_ms"]["after_dadbbd0"] < 2000.0
        ),
    }

    return {
        "area": "CP3-S2-CLOSURE-F05-F06-LOCAL-PERF",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "trials_per_variant": trials,
        "all_passed": all(checks.values()),
        "checks": checks,
        "summary_medians": medians,
        "trials": {
            "before_aa53c50": before_trials,
            "after_dadbbd0": after_trials,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument(
        "--pre-worktree",
        type=Path,
        required=True,
        help="Path to detached aa53c50 worktree",
    )
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            REPO_ROOT
            / "docs"
            / "qa"
            / "independent-control-p3-1-stage2-f05-f06"
            / "raw"
            / "closure_local_perf.json"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = run_local_perf(
        args.work_dir.resolve(),
        args.catalog.resolve(),
        args.pre_worktree.resolve(),
        args.trials,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"area": out["area"], "all_passed": out["all_passed"], "written": str(args.output)}))
    return 0 if out["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
