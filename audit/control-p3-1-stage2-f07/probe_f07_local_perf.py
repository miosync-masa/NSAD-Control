#!/usr/bin/env python3
"""Independent Final Closure Audit Probe: F07 Local Read-Admission & Clock Performance
(`dadbbd0` before vs `28d3d31` after, 3 strictly alternating subprocess trials on idle real `ext4`).

Measures both:
  1. Per-read F07 admission & ownership recheck overhead (`runner.require_history()`,
     cached single-row `records[127]`, and 128-row `records.snapshot(0, 128)`), and
  2. Full 68,385-coordinate `clocks` / `Index.db` storage, `Clock.locate`, 128-paged
     `Clock.state()`, 0-SQL `Index.reference()` (`auto`), and 4,096-row real Alibaba
     `m_384` `Session.advance` / `auto` save / manual save medians.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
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
PR27_CLOSURE_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-closure" / "probe_closure_f01_f04.py"
PR27_PERF_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-closure" / "probe_closure_hmac_perf.py"
EXPECTED_PR27_F01_SHA256 = "da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43"
EXPECTED_PR27_PERF_SHA256 = "6c30d35bed50565ab550f91bdc60b1d5c330b6ee4988fd279299333754e8a963"


def _sample_us(fn: Any, count: int) -> dict[str, float]:
    for _ in range(10):
        fn()
    samples: list[float] = []
    for _ in range(count):
        t0 = time.perf_counter_ns()
        fn()
        samples.append((time.perf_counter_ns() - t0) / 1000.0)
    ordered = sorted(samples)
    return {
        "n": count,
        "p50_us": round(float(statistics.median(ordered)), 3),
        "p99_us": round(float(ordered[max(0, count * 99 // 100 - 1)]), 3),
    }


def _run_read_admission_micro_worker(work: Path) -> dict[str, Any]:
    if hashlib.sha256(PR27_CLOSURE_PROBE.read_bytes()).hexdigest() != EXPECTED_PR27_F01_SHA256:
        raise RuntimeError("PR #27 closure probe SHA-256 mismatch")
    spec = importlib.util.spec_from_file_location("pr27_micro", PR27_CLOSURE_PROBE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    work.mkdir(parents=True, exist_ok=True)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(mod.prepare_closure_catalog(work / "cat"))
    with mod.make_client(work / "storage") as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 128}).raise_for_status()
        runner = api.app.state.runner
        log = runner.session.records

        def read_128() -> None:
            if sum(1 for _ in log.snapshot()) != 128:
                raise RuntimeError("incomplete 128-row prefix")

        adm = _sample_us(runner.require_history, 1000)
        cached = _sample_us(lambda: log[127], 1000)
        snap128 = _sample_us(read_128, 100)
        return {
            "require_history_us": adm,
            "cached_single_row_us": cached,
            "snapshot_128_rows_ms": {
                "n": snap128["n"],
                "p50_ms": round(snap128["p50_us"] / 1000.0, 3),
                "p99_ms": round(snap128["p99_us"] / 1000.0, 3),
            },
        }


def _spawn_combined_worker(
    codebase_root: Path, work_dir: Path, catalog: Path, trial_idx: int, label: str
) -> dict[str, Any]:
    if hashlib.sha256(PR27_PERF_PROBE.read_bytes()).hexdigest() != EXPECTED_PR27_PERF_SHA256:
        raise RuntimeError("PR #27 HMAC perf probe SHA-256 mismatch")
    out_hmac = work_dir / f"hmac_{label}_t{trial_idx}.json"
    out_micro = work_dir / f"micro_{label}_t{trial_idx}.json"
    env = {
        **os.environ,
        "PYTHONPATH": str(codebase_root / "backend"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NSAD_GATE1_PATH": "Standard",
    }
    proc_hmac = subprocess.run(
        [
            sys.executable,
            str(PR27_PERF_PROBE),
            "--internal-worker",
            "--catalog",
            str(catalog),
            "--work-dir",
            str(work_dir / f"sub_hmac_{label}_t{trial_idx}"),
            "--trial-index",
            str(trial_idx),
            "--label",
            label,
            "--output",
            str(out_hmac),
        ],
        cwd=str(codebase_root),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc_hmac.returncode != 0:
        raise RuntimeError(f"HMAC perf worker {label} t{trial_idx} failed: {proc_hmac.stderr[-1500:]}")

    proc_micro = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--internal-micro-worker",
            "--work-dir",
            str(work_dir / f"sub_micro_{label}_t{trial_idx}"),
            "--output",
            str(out_micro),
        ],
        cwd=str(codebase_root),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc_micro.returncode != 0:
        raise RuntimeError(f"Micro perf worker {label} t{trial_idx} failed: {proc_micro.stderr[-1500:]}")

    base = json.loads(out_hmac.read_text(encoding="utf-8"))
    base["f07_read_admission"] = json.loads(out_micro.read_text(encoding="utf-8"))
    return base


def run_f07_local_perf(work_dir: Path, catalog: Path, pre_worktree: Path, trials: int) -> dict[str, Any]:
    t0 = time.monotonic()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    before_trials: list[dict[str, Any]] = []
    after_trials: list[dict[str, Any]] = []
    for t_idx in range(trials):
        order = (
            [("before_dadbbd0", pre_worktree, before_trials), ("after_28d3d31", REPO_ROOT, after_trials)]
            if t_idx % 2 == 0
            else [("after_28d3d31", REPO_ROOT, after_trials), ("before_dadbbd0", pre_worktree, before_trials)]
        )
        for lbl, root_p, bucket in order:
            bucket.append(_spawn_combined_worker(root_p, work_dir, catalog, t_idx, lbl))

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
            "before_dadbbd0": b_clocks_b,
            "after_28d3d31": a_clocks_b,
            "delta_bytes": a_clocks_b - b_clocks_b,
        },
        "full_index_db_bytes": {
            "before_dadbbd0": b_full_b,
            "after_28d3d31": a_full_b,
            "delta_bytes": a_full_b - b_full_b,
        },
        "require_history_admission_p50_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["f07_read_admission"]["require_history_us"]["p50_us"]),
            "after_28d3d31": med(after_trials, lambda x: x["f07_read_admission"]["require_history_us"]["p50_us"]),
        },
        "require_history_admission_p99_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["f07_read_admission"]["require_history_us"]["p99_us"]),
            "after_28d3d31": med(after_trials, lambda x: x["f07_read_admission"]["require_history_us"]["p99_us"]),
        },
        "cached_single_row_p50_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["f07_read_admission"]["cached_single_row_us"]["p50_us"]),
            "after_28d3d31": med(after_trials, lambda x: x["f07_read_admission"]["cached_single_row_us"]["p50_us"]),
        },
        "cached_single_row_p99_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["f07_read_admission"]["cached_single_row_us"]["p99_us"]),
            "after_28d3d31": med(after_trials, lambda x: x["f07_read_admission"]["cached_single_row_us"]["p99_us"]),
        },
        "snapshot_128_rows_p50_ms": {
            "before_dadbbd0": med(before_trials, lambda x: x["f07_read_admission"]["snapshot_128_rows_ms"]["p50_ms"]),
            "after_28d3d31": med(after_trials, lambda x: x["f07_read_admission"]["snapshot_128_rows_ms"]["p50_ms"]),
        },
        "snapshot_128_rows_p99_ms": {
            "before_dadbbd0": med(before_trials, lambda x: x["f07_read_admission"]["snapshot_128_rows_ms"]["p99_ms"]),
            "after_28d3d31": med(after_trials, lambda x: x["f07_read_admission"]["snapshot_128_rows_ms"]["p99_ms"]),
        },
        "single_random_locate_p50_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["random_locate_us"]["p50"]),
            "after_28d3d31": med(after_trials, lambda x: x["random_locate_us"]["p50"]),
        },
        "single_random_locate_p99_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["random_locate_us"]["p99"]),
            "after_28d3d31": med(after_trials, lambda x: x["random_locate_us"]["p99"]),
        },
        "single_sequential_locate_p50_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["sequential_locate_us"]["p50"]),
            "after_28d3d31": med(after_trials, lambda x: x["sequential_locate_us"]["p50"]),
        },
        "index_add_34334_records_ms": {
            "before_dadbbd0": med(before_trials, lambda x: x["index_add_34334_records_ms"]),
            "after_28d3d31": med(after_trials, lambda x: x["index_add_34334_records_ms"]),
        },
        "clock_state_128paged_68385_coords_ms": {
            "before_dadbbd0": med(before_trials, lambda x: x["clock_state_68385_coords_median_ms"]),
            "after_28d3d31": med(after_trials, lambda x: x["clock_state_68385_coords_median_ms"]),
        },
        "index_reference_auto_o1_us": {
            "before_dadbbd0": med(before_trials, lambda x: x["index_reference_auto_o1_us"]),
            "after_28d3d31": med(after_trials, lambda x: x["index_reference_auto_o1_us"]),
        },
        "real_m384_4096_rows_advance_rows_per_sec": {
            "before_dadbbd0": med(before_trials, lambda x: x["real_m384_4096_rows"]["advance_rows_per_sec"]),
            "after_28d3d31": med(after_trials, lambda x: x["real_m384_4096_rows"]["advance_rows_per_sec"]),
        },
        "real_m384_4096_rows_auto_save_ms": {
            "before_dadbbd0": med(before_trials, lambda x: x["real_m384_4096_rows"]["auto_save_ms"]),
            "after_28d3d31": med(after_trials, lambda x: x["real_m384_4096_rows"]["auto_save_ms"]),
        },
        "real_m384_4096_rows_manual_save_ms": {
            "before_dadbbd0": med(before_trials, lambda x: x["real_m384_4096_rows"]["manual_save_ms"]),
            "after_28d3d31": med(after_trials, lambda x: x["real_m384_4096_rows"]["manual_save_ms"]),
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
        "require_history_p50_under_500us": medians["require_history_admission_p50_us"]["after_28d3d31"] < 500.0,
        "snapshot_128_rows_p50_under_50ms": medians["snapshot_128_rows_p50_ms"]["after_28d3d31"] < 50.0,
        "single_query_p50_under_500us": medians["single_random_locate_p50_us"]["after_28d3d31"] < 500.0,
        "auto_save_clock_reference_o1_under_100us": medians["index_reference_auto_o1_us"]["after_28d3d31"] < 100.0,
        "paged_128_clock_state_under_2000ms_at_34k_rows": (
            medians["clock_state_128paged_68385_coords_ms"]["after_28d3d31"] < 2000.0
        ),
    }

    return {
        "area": "CP3-S2-CLOSURE-F07-LOCAL-PERF",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "trials_per_variant": trials,
        "all_passed": all(checks.values()),
        "checks": checks,
        "summary_medians": medians,
        "trials": {
            "before_dadbbd0": before_trials,
            "after_28d3d31": after_trials,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--internal-micro-worker", action="store_true")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--pre-worktree", type=Path, help="Path to detached dadbbd0 worktree")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            REPO_ROOT
            / "docs"
            / "qa"
            / "independent-control-p3-1-stage2-f07"
            / "raw"
            / "closure_local_perf.json"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.internal_micro_worker:
        res = _run_read_admission_micro_worker(args.work_dir.resolve())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
        return 0

    if args.catalog is None or args.pre_worktree is None:
        raise SystemExit("--catalog and --pre-worktree are required")
    out = run_f07_local_perf(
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
