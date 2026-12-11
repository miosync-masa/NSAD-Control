#!/usr/bin/env python3
"""Independent QA-A, QA-B, QA-C, QA-D1/D2, and QA-E auditor from raw Alibaba v2018 data.

Independence guarantee:
  - Does NOT import `nsad_control` or `scripts/*`.
  - Uses ONLY Python standard library, NumPy, and the pinned NSAD wheel public APIs:
      * `lambda3_detector.preprocessing.CausalRateTransformer`
      * `lambda3_detector.model_builder.{ReferenceFitConfig, fit_frozen_reference, fit_context_reference}`
      * `lambda3_detector.gate2.NSADStreamingEngine`
      * `context_conditioned_nsad.engine.ContextConditionedNSADEngine`
  - Reconstructs Raw-5D, Rate-5D, contiguous reference runs, C5 command tags,
    adversarial non-leakage proofs, direct-wheel Core/Phase 2 evaluation outputs,
    and P1b counterfactual tag-swap windows directly from verified raw archives.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import heapq
import io
import json
import math
import random
import subprocess
import sys
import tarfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from lambda3_detector.model_builder import (
    ReferenceFitConfig,
    fit_context_reference,
    fit_frozen_reference,
)
from lambda3_detector.preprocessing import CausalRateTransformer

OFFICIAL_ARCHIVES: dict[str, tuple[int, str]] = {
    "machine_meta": (
        92432,
        "b5b1b786b22cd413a3674b8f2ebfb2f02fac991c95df537f363ef2797c8f6d55",
    ),
    "container_meta": (
        2491220,
        "febd75e693d1f208a8941395e7faa7e466e50d21c256eff12a815b7e2fa2053f",
    ),
    "batch_task": (
        130310549,
        "7c4b32361bd1ec2083647a8f52a6854a03bc125ca5c202652316c499fbf978c6",
    ),
    "machine_usage": (
        1774523160,
        "3e6ee87fd204bb85b9e234c5c75a5096580fdabc8f085b224033080090753a7a",
    ),
    "batch_instance": (
        21204654955,
        "e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6",
    ),
}

FEATURE_NAMES: tuple[str, ...] = (
    "cpu_util_percent",
    "mem_util_percent",
    "net_in",
    "net_out",
    "disk_io_percent",
)
FEATURE_COLS_IN_USAGE: tuple[int, ...] = (2, 3, 6, 7, 8)
FEATURE_KINDS: dict[str, str] = {
    "cpu_util_percent": "instantaneous",
    "mem_util_percent": "instantaneous",
    "net_in": "counter",
    "net_out": "counter",
    "disk_io_percent": "instantaneous",
}
REF_WINDOW = (0, 259200)
BUF_WINDOW = (259200, 345600)
EVAL_WINDOW = (345600, 691200)
SAMPLING_INTERVAL = 10.0
GAP_MULTIPLIER = 3.5
RATE_TIME_UNIT = 10.0


def sha256_file(path: Path) -> tuple[int, str]:
    with path.open("rb") as fh:
        size = path.stat().st_size
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    return size, digest


def iter_tar_csv(archive_path: Path, expected_member: str):
    found = False
    with tarfile.open(archive_path, "r|gz") as tf:
        for member in tf:
            if member.isfile() and Path(member.name).name == expected_member:
                if found:
                    raise ValueError(f"Duplicate {expected_member} in {archive_path}")
                found = True
                stream = tf.extractfile(member)
                assert stream is not None
                with stream:
                    yield from csv.reader((line.decode("ascii") for line in stream), strict=True)
    if not found:
        raise ValueError(f"Missing {expected_member} in {archive_path}")


def extract_machine_usage_independent(
    archive_path: Path, machine_id: str, numbered_usage_csv: Path | None = None
) -> dict[str, Any]:
    """Read numbered machine_usage rows (NR + 9 cols) or scan raw machine_usage.tar.gz directly."""
    raw_records: list[tuple[int, int, list[float], dict[str, str], str]] = []
    numbered_cut_hasher = hashlib.sha256()
    raw_9col_hasher = hashlib.sha256()
    total_table_rows = 0
    prev_raw_ts: int | None = None
    raw_order_inversions = 0

    if numbered_usage_csv is not None and numbered_usage_csv.is_file():
        prev_nr = 0
        with numbered_usage_csv.open("r", encoding="ascii", newline="") as fh:
            for row10 in csv.reader(fh, strict=True):
                if len(row10) != 10:
                    raise ValueError(f"Expected 10 cols in numbered usage cut, got {len(row10)}")
                nr = int(row10[0])
                if nr <= prev_nr:
                    raise ValueError(f"Non-increasing NR {nr} <= {prev_nr}")
                prev_nr = nr
                row = row10[1:]
                if row[0] != machine_id:
                    raise ValueError(f"Foreign machine {row[0]} in usage cut")
                numbered_cut_hasher.update((",".join(row10) + "\n").encode("ascii"))
                raw_line = ",".join(row) + "\n"
                raw_9col_hasher.update(raw_line.encode("ascii"))
                ts = int(row[1])
                if prev_raw_ts is not None and ts < prev_raw_ts:
                    raw_order_inversions += 1
                prev_raw_ts = ts
                vals: list[float] = []
                qual: dict[str, str] = {}
                for fname, col_idx in zip(FEATURE_NAMES, FEATURE_COLS_IN_USAGE, strict=True):
                    cell = row[col_idx]
                    if cell == "":
                        vals.append(math.nan)
                        qual[fname] = "source_missing"
                    else:
                        v = float(cell)
                        if math.isfinite(v) and 0.0 <= v <= 100.0:
                            vals.append(v)
                        else:
                            vals.append(math.nan)
                            qual[fname] = "out_of_range"
                raw_records.append((ts, nr, vals, qual, raw_line.rstrip("\n")))
        total_table_rows = prev_nr
    else:
        for nr, row in enumerate(iter_tar_csv(archive_path, "machine_usage.csv"), 1):
            total_table_rows = nr
            if len(row) != 9:
                raise ValueError(f"Invalid machine_usage width at line {nr}: {len(row)}")
            if row[0] != machine_id:
                continue
            numbered_cut_hasher.update((f"{nr}," + ",".join(row) + "\n").encode("ascii"))
            raw_line = ",".join(row) + "\n"
            raw_9col_hasher.update(raw_line.encode("ascii"))
            ts = int(row[1])
            if prev_raw_ts is not None and ts < prev_raw_ts:
                raw_order_inversions += 1
            prev_raw_ts = ts

            vals = []
            qual = {}
            for fname, col_idx in zip(FEATURE_NAMES, FEATURE_COLS_IN_USAGE, strict=True):
                cell = row[col_idx]
                if cell == "":
                    vals.append(math.nan)
                    qual[fname] = "source_missing"
                else:
                    v = float(cell)
                    if math.isfinite(v) and 0.0 <= v <= 100.0:
                        vals.append(v)
                    else:
                        vals.append(math.nan)
                        qual[fname] = "out_of_range"
            raw_records.append((ts, nr, vals, qual, raw_line.rstrip("\n")))

    # Sort chronologically by acquisition timestamp (breaking any tie by original NR)
    raw_records.sort(key=lambda item: (item[0], item[1]))

    duplicate_timestamps = 0
    non_10s_deltas = Counter()
    gaps_over_35s_all = 0
    for i in range(1, len(raw_records)):
        dt = raw_records[i][0] - raw_records[i - 1][0]
        if dt == 0:
            duplicate_timestamps += 1
        if dt != 10:
            non_10s_deltas[dt] += 1
        if dt > 35:
            gaps_over_35s_all += 1

    timestamps = np.asarray([r[0] for r in raw_records], dtype=np.int64)
    source_ids = [str(r[1]) for r in raw_records]
    X_raw = np.asarray([r[2] for r in raw_records], dtype=np.float64)
    qualities = [r[3] for r in raw_records]

    return {
        "total_machine_usage_rows_scanned": total_table_rows,
        "machine_rows": len(raw_records),
        "raw_archive_order_inversions_before_sort": raw_order_inversions,
        "duplicate_timestamps": duplicate_timestamps,
        "gaps_over_35s_full_trace": gaps_over_35s_all,
        "top_non_10s_dt_counts": dict(non_10s_deltas.most_common(12)),
        "numbered_10col_cut_sha256": numbered_cut_hasher.hexdigest(),
        "raw_9col_cut_sha256": raw_9col_hasher.hexdigest(),
        "min_timestamp": int(timestamps[0]),
        "max_timestamp": int(timestamps[-1]),
        "timestamps": timestamps,
        "source_ids": source_ids,
        "X_raw": X_raw,
        "qualities": qualities,
    }


def make_rate_transformer() -> CausalRateTransformer:
    return CausalRateTransformer(
        feature_kinds=dict(FEATURE_KINDS),
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
        rate_time_unit=RATE_TIME_UNIT,
    )


def audit_preprocessing_window(
    X_raw_full: np.ndarray,
    ts_full: np.ndarray,
    qualities_full: list[dict[str, str]],
    window: tuple[int, int],
) -> dict[str, Any]:
    mask = (ts_full >= window[0]) & (ts_full < window[1])
    idx = np.flatnonzero(mask)
    X_w = X_raw_full[idx]
    ts_w = ts_full[idx]
    q_w = [qualities_full[int(i)] for i in idx]
    fids_w = np.arange(len(idx), dtype=np.int64)

    # Cold-start transformer at the beginning of the requested window
    tr_chunk = make_rate_transformer()
    res_chunk = tr_chunk.process_chunk(
        X_w, feature_names=FEATURE_NAMES, timestamps=ts_w, frame_ids=fids_w
    )

    # Verify single-frame streaming equivalence vs chunk preprocessing
    tr_step = make_rate_transformer()
    step_vals = np.empty_like(res_chunk.values)
    step_obs = np.empty(len(idx), dtype=bool)
    step_gaps = 0
    step_resets = 0
    for i in range(len(idx)):
        r1 = tr_step.process_chunk(
            X_w[i : i + 1],
            feature_names=FEATURE_NAMES,
            timestamps=ts_w[i : i + 1],
            frame_ids=fids_w[i : i + 1],
        )
        step_vals[i] = r1.values[0]
        step_obs[i] = bool(r1.observable_mask[0])
        step_gaps += len(r1.comm_loss_events)
        step_resets += int(np.any(r1.counter_reset_mask[0]))

    np.testing.assert_allclose(res_chunk.values, step_vals, rtol=0.0, atol=0.0, equal_nan=True)
    assert np.array_equal(res_chunk.observable_mask, step_obs)
    assert len(res_chunk.comm_loss_events) == step_gaps

    valid_mask = np.asarray(res_chunk.observable_mask, dtype=bool) & np.isfinite(
        res_chunk.values
    ).all(axis=1)
    unobs_indices = np.flatnonzero(~valid_mask)
    raw_bad_mask = ~np.isfinite(X_w).all(axis=1)
    dt_gaps = np.flatnonzero(np.diff(ts_w) > 35) + 1  # recovery row index inside window

    reason_counts = Counter()
    for u in unobs_indices:
        u_i = int(u)
        if u_i == 0 and not raw_bad_mask[u_i]:
            reason_counts["cold_start_initial_counter_row"] += 1
        elif raw_bad_mask[u_i]:
            reason_counts["raw_sentinel_or_missing"] += 1
        elif u_i in set(int(g) for g in dt_gaps):
            reason_counts["comm_loss_gap_counter_recovery"] += 1
        else:
            reason_counts["other_unobservable"] += 1

    quality_breakdown = Counter()
    for q in q_w:
        for k, v in q.items():
            quality_breakdown[f"{k}:{v}"] += 1

    return {
        "window": list(window),
        "input_rows": int(len(idx)),
        "valid_rate5d_rows": int(valid_mask.sum()),
        "unobservable_rows": int((~valid_mask).sum()),
        "raw_nonfinite_rows": int(raw_bad_mask.sum()),
        "comm_loss_gap_events": int(len(res_chunk.comm_loss_events)),
        "dt_over_35s_transitions": int(len(dt_gaps)),
        "counter_reset_rows": int(np.any(res_chunk.counter_reset_mask, axis=1).sum()),
        "step_vs_chunk_bit_identical": True,
        "unobservable_reason_breakdown": dict(reason_counts),
        "quality_flag_breakdown": dict(quality_breakdown),
        "indices": idx,
        "X_raw": X_w,
        "X_rate": res_chunk.values,
        "valid_mask": valid_mask,
        "timestamps": ts_w,
        "comm_loss_events": res_chunk.comm_loss_events,
    }


def extract_contiguous_runs(valid_mask: np.ndarray) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.r_[False, valid_mask, False])).reshape(-1, 2)
    return [(int(a), int(b)) for a, b in edges]


def select_run_independent(runs: list[tuple[int, int]], policy: str) -> tuple[int, tuple[int, int]]:
    if not runs:
        raise ValueError("No contiguous valid runs")
    if policy == "FIRST_CONTIGUOUS":
        return 0, runs[0]
    if policy == "LONGEST_CONTIGUOUS":
        # Maximum valid row count; earliest start index breaks ties
        best_idx = max(range(len(runs)), key=lambda idx: (runs[idx][1] - runs[idx][0], -runs[idx][0]))
        return best_idx, runs[best_idx]
    raise ValueError(f"Unknown policy {policy}")


def audit_reference_runs_and_policies(
    ref_audit: dict[str, Any],
    eval_audit: dict[str, Any],
    source_ids_full: list[str],
) -> dict[str, Any]:
    valid_ref = ref_audit["valid_mask"]
    X_rate_ref = ref_audit["X_rate"]
    ts_ref = ref_audit["timestamps"]
    ref_global_idx = ref_audit["indices"]

    runs = extract_contiguous_runs(valid_ref)
    runs_ge_120 = [(idx, a, b) for idx, (a, b) in enumerate(runs) if (b - a) >= 120]

    sufficient_runs = []
    hold_runs_ge_120 = []
    run_details = []
    for run_no_0, a, b in runs_ge_120:
        seg = X_rate_ref[a:b]
        fitted = fit_frozen_reference(seg, feature_names=FEATURE_NAMES, config=ReferenceFitConfig())
        eng = fitted.create_engine(
            expected_sampling_interval=SAMPLING_INTERVAL,
            comm_loss_gap_multiplier=GAP_MULTIPLIER,
        )
        op = eng.operational_summary()
        n_windows = int(getattr(fitted.spatial_diag, "_n_ref", -1))
        min_windows = int(getattr(fitted.spatial_diag, "min_reference_windows", 30))
        info = {
            "run_number_1based": run_no_0 + 1,
            "start_idx": a,
            "end_idx": b,
            "rows": b - a,
            "first_timestamp": int(ts_ref[a]),
            "last_timestamp": int(ts_ref[b - 1]),
            "effective_spatial_windows": n_windows,
            "required_spatial_windows": min_windows,
            "reference_sufficient": bool(op["reference_sufficient"]),
            "reference_hold_reason": op["reference_hold_reason"],
        }
        run_details.append(info)
        if op["reference_sufficient"]:
            sufficient_runs.append(info)
        else:
            hold_runs_ge_120.append(info)

    # Tie-breaker unit verification on equal-length runs
    tie_idx, tie_run = select_run_independent([(5, 25), (40, 60), (80, 95)], "LONGEST_CONTIGUOUS")
    assert (tie_idx, tie_run) == (0, (5, 25))

    # B2: FIRST_CONTIGUOUS evaluation replay
    idx_first, (fa, fb) = select_run_independent(runs, "FIRST_CONTIGUOUS")
    core_first = fit_frozen_reference(
        X_rate_ref[fa:fb], feature_names=FEATURE_NAMES, config=ReferenceFitConfig()
    )
    eng_first = core_first.create_engine(
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    )
    op_first_init = eng_first.operational_summary()
    out_first = eng_first.process_chunk(
        eval_audit["X_rate"],
        timestamps=eval_audit["timestamps"],
        frame_ids=np.arange(eval_audit["input_rows"], dtype=np.int64),
    )
    first_status_counts = Counter(str(s) for s in out_first.operational_status)

    # B3: LONGEST_CONTIGUOUS evaluation replay (step-by-step single-frame canonical mode)
    idx_long, (la, lb) = select_run_independent(runs, "LONGEST_CONTIGUOUS")
    core_longest = fit_frozen_reference(
        X_rate_ref[la:lb], feature_names=FEATURE_NAMES, config=ReferenceFitConfig()
    )
    eng_long = core_longest.create_engine(
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    )
    longest_status_counts: Counter[str] = Counter()
    X_eval_rate = eval_audit["X_rate"]
    ts_eval = eval_audit["timestamps"]
    for i in range(eval_audit["input_rows"]):
        o1 = eng_long.process_chunk(
            X_eval_rate[i : i + 1],
            timestamps=ts_eval[i : i + 1],
            frame_ids=[i],
        )
        longest_status_counts[str(o1.operational_status[0])] += 1
    longest_flush = eng_long.flush()
    longest_op_final = eng_long.operational_summary()

    # B4: Research pooled finite reference comparison (fit across all 17,558 valid rows ignoring gaps)
    core_research_pooled = fit_frozen_reference(
        X_rate_ref[valid_ref], feature_names=FEATURE_NAMES, config=ReferenceFitConfig()
    )
    eng_pooled = core_research_pooled.create_engine(
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    )
    out_pooled = eng_pooled.process_chunk(
        X_eval_rate,
        timestamps=ts_eval,
        frame_ids=np.arange(eval_audit["input_rows"], dtype=np.int64),
    )
    pooled_status_counts = Counter(str(s) for s in out_pooled.operational_status)

    return {
        "b1_contiguous_structure": {
            "total_contiguous_runs": len(runs),
            "runs_ge_120_rows": len(runs_ge_120),
            "core_sufficient_runs": len(sufficient_runs),
            "hold_runs_ge_120": len(hold_runs_ge_120),
            "sufficient_run_numbers_1based": [r["run_number_1based"] for r in sufficient_runs],
            "runs_ge_120_details": run_details,
            "equal_length_tie_breaker_earliest_verified": True,
        },
        "b2_first_contiguous": {
            "selected_run_1based": idx_first + 1,
            "rows": fb - fa,
            "first_timestamp": int(ts_ref[fa]),
            "last_timestamp": int(ts_ref[fb - 1]),
            "effective_spatial_windows": int(
                getattr(core_first.spatial_diag, "_n_ref", -1)
            ),
            "required_spatial_windows": int(
                getattr(core_first.spatial_diag, "min_reference_windows", 30)
            ),
            "reference_sufficient": bool(op_first_init["reference_sufficient"]),
            "reference_hold_reason": op_first_init["reference_hold_reason"],
            "evaluation_status_counts": dict(first_status_counts),
        },
        "b3_longest_contiguous": {
            "selected_run_1based": idx_long + 1,
            "slice_in_reference": [la, lb],
            "rows": lb - la,
            "first_timestamp": int(ts_ref[la]),
            "last_timestamp": int(ts_ref[lb - 1]),
            "first_source_id": source_ids_full[int(ref_global_idx[la])],
            "last_source_id": source_ids_full[int(ref_global_idx[lb - 1])],
            "effective_spatial_windows": int(
                getattr(core_longest.spatial_diag, "_n_ref", -1)
            ),
            "required_spatial_windows": int(
                getattr(core_longest.spatial_diag, "min_reference_windows", 30)
            ),
            "evaluation_status_counts": dict(longest_status_counts),
            "operational_summary": longest_op_final,
            "flush_realtime_episodes": len(longest_flush["realtime_episodes"]),
            "flush_retrospective_episodes": len(longest_flush["retrospective_v51_episodes"]),
        },
        "b4_research_vs_product_distinction": {
            "research_pooled_valid_rows": int(valid_ref.sum()),
            "product_single_contiguous_rows": lb - la,
            "cross_gap_concatenation_avoided_in_product": True,
            "research_pooled_eval_status_counts": dict(pooled_status_counts),
            "product_longest_eval_status_counts": dict(longest_status_counts),
        },
        "_core_longest_model": core_longest,
        "_longest_slice": (la, lb),
    }


def load_batch_intervals_independent(
    numbered_cut_gz: Path,
    batch_task_archive: Path,
    machine_id: str,
) -> dict[str, Any]:
    raw_instance_rows = 0
    usable_instances: list[tuple[int, int, tuple[str, str], int]] = []
    prev_nr = 0
    with gzip.open(numbered_cut_gz, "rt", encoding="ascii", newline="") as fh:
        for row in csv.reader(fh, strict=True):
            if len(row) != 15:
                raise ValueError(f"Expected 15 cols in numbered cut, got {len(row)}")
            nr = int(row[0])
            if nr <= prev_nr:
                raise ValueError(f"Non-increasing NR {nr} <= {prev_nr}")
            prev_nr = nr
            if row[8] != machine_id:
                raise ValueError(f"Foreign machine {row[8]} in {machine_id} cut")
            raw_instance_rows += 1
            start_t = int(row[6]) if row[6] else -1
            end_t = int(row[7]) if row[7] else -1
            if start_t > 0 and not (0 < end_t < start_t):
                # Key is (job_name, task_name) = (col 2, col 1) of 14-col batch_instance
                usable_instances.append((start_t, end_t, (row[3], row[2]), nr))

    unique_keys = {key for _, _, key, _ in usable_instances}
    task_plan_cpu: dict[tuple[str, str], float] = {}
    batch_task_rows = 0
    for row in iter_tar_csv(batch_task_archive, "batch_task.csv"):
        batch_task_rows += 1
        if len(row) != 9:
            raise ValueError(f"Invalid batch_task width: {len(row)}")
        key = (row[2], row[0])  # (job_name, task_name)
        if key in unique_keys:
            task_plan_cpu[key] = float(row[7]) if row[7] else 0.0

    intervals = [
        (start_t, end_t, task_plan_cpu.get(key, 0.0))
        for start_t, end_t, key, _ in usable_instances
    ]
    return {
        "raw_instance_rows": raw_instance_rows,
        "usable_instance_rows": len(usable_instances),
        "unique_instance_task_keys": len(unique_keys),
        "matched_task_keys": len(task_plan_cpu),
        "unmatched_task_keys": len(unique_keys) - len(task_plan_cpu),
        "batch_task_rows_scanned": batch_task_rows,
        "intervals": intervals,
    }


def reconstruct_c5_independent(
    timestamps: np.ndarray,
    intervals: list[tuple[int, int, float]],
    t_ref_end: int = 259200,
) -> tuple[list[str], np.ndarray, dict[str, Any]]:
    """Reconstruct C5 tags strictly causally from reference-calibrated parameters."""
    # 1. Reference-only lease calibration: BOTH start_time and end_time must lie in (0, t_ref_end)
    ref_durs = sorted(
        end_t - start_t
        for start_t, end_t, _ in intervals
        if 0 < start_t <= end_t < t_ref_end
    )
    if ref_durs:
        idx_999 = int(0.999 * (len(ref_durs) - 1))
        lease_sec = max(900, min(7200, int(ref_durs[idx_999])))
    else:
        lease_sec = 1800

    # 2. Causal event sweep: release start edges at start_time <= t and completion edges ONLY at end_time <= t
    ordered = sorted(intervals, key=lambda item: item[0])
    cursor = 0
    heap: list[tuple[int, int, float, bool]] = []
    active_cpu = 0.0
    last_start = -1
    last_real_end = -1
    tie = 0

    n = len(timestamps)
    active_counts = np.zeros(n, dtype=np.int32)
    plan_totals = np.zeros(n, dtype=np.float64)
    phases: list[str] = []

    for i in range(n):
        t = int(timestamps[i])
        while heap and heap[0][0] <= t:
            ev_t, _, cpu, is_real_end = heapq.heappop(heap)
            active_cpu = max(0.0, active_cpu - cpu)
            if is_real_end and ev_t > last_real_end:
                last_real_end = ev_t

        while cursor < len(ordered) and ordered[cursor][0] <= t:
            s_t, e_t, cpu = ordered[cursor]
            cursor += 1
            if s_t > last_start:
                last_start = s_t
            is_real_end = 0 < e_t <= s_t + lease_sec
            eff_end = e_t if is_real_end else (s_t + lease_sec)
            if eff_end <= t:
                if is_real_end and eff_end > last_real_end:
                    last_real_end = eff_end
            else:
                tie += 1
                heapq.heappush(heap, (eff_end, tie, cpu, is_real_end))
                active_cpu += cpu

        nb = len(heap)
        active_counts[i] = nb
        plan_totals[i] = active_cpu
        if nb > 0:
            ds = t - last_start
            phases.append("onset_0_30s" if ds <= 30 else "steady_active")
        else:
            if last_real_end >= 0 and (t - last_real_end) <= 60:
                phases.append("settling_0_60s")
            else:
                phases.append("settled_idle")

    # 3. Reference-only planned-CPU tier boundaries
    ref_active_vals = sorted(
        float(plan_totals[i])
        for i in range(n)
        if 0 <= int(timestamps[i]) < t_ref_end and active_counts[i] > 0
    )
    if ref_active_vals:
        p50 = float(ref_active_vals[len(ref_active_vals) // 2])
        p85 = max(p50 + 50.0, float(ref_active_vals[int(0.85 * (len(ref_active_vals) - 1))]))
    else:
        p50, p85 = 150.0, 400.0

    tags: list[str] = []
    for i in range(n):
        if active_counts[i] == 0:
            tier = "tier0_idle"
        elif plan_totals[i] <= p50:
            tier = "tier1_std_batch"
        else:
            tier = "tier2_high_batch"
        tags.append(f"{tier}|{phases[i]}")

    calib = {
        "lease_seconds": lease_sec,
        "p50": p50,
        "p85": p85,
        "reference_completed_durations_count": len(ref_durs),
        "reference_active_frames_count": len(ref_active_vals),
    }
    return tags, plan_totals, calib


def write_and_hash_canonical_csv(
    timestamps: np.ndarray,
    source_ids: list[str],
    X_raw: np.ndarray,
    qualities: list[dict[str, str]],
    tags: list[str] | None,
) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    header = ["source_id", "timestamp", *FEATURE_NAMES, "quality"]
    if tags is not None:
        header.extend(["tag", "tag_available_at"])
    writer.writerow(header)
    for i in range(len(timestamps)):
        row_cells: list[Any] = [source_ids[i], int(timestamps[i])]
        for j in range(len(FEATURE_NAMES)):
            v = float(X_raw[i, j])
            row_cells.append(v if math.isfinite(v) else "")
        row_cells.append(json.dumps(qualities[i]))
        if tags is not None:
            row_cells.extend([tags[i], int(timestamps[i])])
        writer.writerow(row_cells)
    return hashlib.sha256(buf.getvalue().encode("utf-8")).hexdigest()


def run_adversarial_causality_and_nonleakage(
    timestamps: np.ndarray,
    X_raw: np.ndarray,
    qualities: list[dict[str, str]],
    intervals: list[tuple[int, int, float]],
    baseline_tags: list[str],
    baseline_totals: np.ndarray,
    baseline_calib: dict[str, Any],
    core_longest_fp: dict[str, Any],
    phase2_longest_fp: dict[str, Any],
) -> dict[str, Any]:
    """QA-B3 & QA-C2 adversarial mutation tests proving zero future leakage."""
    rng = random.Random(20261211)

    # 1. QA-B3 + QA-C2: Mutate ALL post-reference telemetry and intervals (>= 259200)
    X_mut = X_raw.copy()
    post_ref_mask = timestamps >= REF_WINDOW[1]
    X_mut[post_ref_mask] = 99.0 - (X_mut[post_ref_mask] * 0.13)
    X_mut[post_ref_mask][::17, 4] = math.nan  # inject extra NaNs in Buffer/Evaluation
    intervals_ref_only_plus_adversarial = [
        (s, e if (0 < e < REF_WINDOW[1]) else -1, cpu)
        for s, e, cpu in intervals
        if s < REF_WINDOW[1]
    ] + [
        (350000 + k * 10, 350500 + k * 10, 95000.0) for k in range(500)
    ]

    tags_mut, _, calib_mut = reconstruct_c5_independent(
        timestamps, intervals_ref_only_plus_adversarial, t_ref_end=REF_WINDOW[1]
    )
    assert calib_mut == baseline_calib, f"Calibration leaked post-reference data: {calib_mut}"
    ref_audit_mut = audit_preprocessing_window(X_mut, timestamps, qualities, REF_WINDOW)
    runs_mut = extract_contiguous_runs(ref_audit_mut["valid_mask"])
    _, (la_m, lb_m) = select_run_independent(runs_mut, "LONGEST_CONTIGUOUS")
    core_mut = fit_frozen_reference(
        ref_audit_mut["X_rate"][la_m:lb_m],
        feature_names=FEATURE_NAMES,
        config=ReferenceFitConfig(),
    )
    ref_indices = ref_audit_mut["indices"]
    ref_tags_mut = [tags_mut[int(ref_indices[k])] for k in range(la_m, lb_m)]
    p2_mut = fit_context_reference(
        ref_audit_mut["X_rate"][la_m:lb_m],
        ref_tags_mut,
        feature_names=FEATURE_NAMES,
        config=ReferenceFitConfig(),
    )
    core_mut_fp = core_mut.create_engine(
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    ).get_identity_fingerprint()
    p2_mut_fp = ContextConditionedNSADEngine(
        p2_mut,
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    ).get_identity_fingerprint()
    assert core_mut_fp == core_longest_fp, "Core reference fingerprint changed on eval mutation!"
    assert p2_mut_fp == phase2_longest_fp, "Phase 2 reference fingerprint changed on eval mutation!"

    # 2. QA-C2: Prefix invariance across 25 cut timestamps t_cut across Reference, Buffer, Evaluation
    # Include exact event-coincident timestamps (start_time == t_cut and end_time == t_cut)
    eval_ts = [int(t) for t in timestamps if EVAL_WINDOW[0] <= int(t) < EVAL_WINDOW[1]]
    start_set = {s for s, _, _ in intervals}
    end_set = {e for _, e, _ in intervals if e > 0}
    coincident = [t for t in eval_ts if t in start_set and t in end_set]
    sampled_cuts = sorted(
        set(
            [160600, 217010, 259190, 300000, 345600, 400000, 500000, 600000, 691190]
            + coincident[:8]
            + rng.sample(eval_ts, 8)
        )
    )
    ts_to_idx = {int(timestamps[i]): i for i in range(len(timestamps))}

    cuts_verified = 0
    variants_checked = 0
    for t_cut in sampled_cuts:
        cut_idx = ts_to_idx[t_cut]
        # Keep Reference [0, 259200) calibration fixed (already proven reference-only above)
        # when t_cut >= 259200; for t_cut < 259200, evaluate dynamic prefix with frozen calib.
        # Here for t_cut >= 259200, Reference [0, 259200) is strictly <= t_cut, so even full
        # recalibration + dynamic sweep must leave tags[:cut_idx + 1] 100% unchanged!
        if t_cut < REF_WINDOW[1]:
            continue

        # Variant A: Delete all future starts (s > t_cut) and erase future completion times (e > t_cut -> -1)
        var_a = [
            (s, (e if (0 < e <= t_cut) else -1), cpu)
            for s, e, cpu in intervals
            if s <= t_cut
        ]
        # Variant B: Shift all future completion times (e > t_cut) to t_cut + 10 or t_cut + 99999,
        # plus inject massive adversarial future starts at t_cut + 1 and t_cut + 10
        var_b = [
            (s, (e if (0 < e <= t_cut) else (t_cut + 10 + (idx % 7000))), cpu)
            for idx, (s, e, cpu) in enumerate(intervals)
            if s <= t_cut
        ] + [
            (t_cut + 1, t_cut + 600, 99900.0),
            (t_cut + 10, -1, 88800.0),
        ]

        for variant in (var_a, var_b):
            t_var, tot_var, cal_var = reconstruct_c5_independent(
                timestamps, variant, t_ref_end=REF_WINDOW[1]
            )
            assert cal_var == baseline_calib
            assert t_var[: cut_idx + 1] == baseline_tags[: cut_idx + 1], (
                f"Future leakage detected at t_cut={t_cut}!"
            )
            np.testing.assert_allclose(
                tot_var[: cut_idx + 1], baseline_totals[: cut_idx + 1], rtol=0.0, atol=1e-9
            )
            variants_checked += 1
        cuts_verified += 1

    # 3. Simultaneous boundary semantics check (event timestamp == observation timestamp t)
    probe_ts = np.asarray([345600, 345610, 345640, 345650, 345720], dtype=np.int64)
    # Reference interval gives p50=200, lease=1000; evaluation instance starts at 345610 (same as obs)
    # and completes at 345650 (same as obs).
    probe_iv = [
        (100, 200, 200.0),
        (345610, 345650, 400.0),
    ]
    probe_tags, _, _ = reconstruct_c5_independent(probe_ts, probe_iv, t_ref_end=259200)
    assert probe_tags == [
        "tier0_idle|settled_idle",          # 345600: before start
        "tier2_high_batch|onset_0_30s",     # 345610: start_time == t -> active immediately (ds=0 <= 30)
        "tier2_high_batch|onset_0_30s",     # 345640: ds=30 <= 30 -> onset_0_30s
        "tier0_idle|settling_0_60s",        # 345650: end_time == t -> expired immediately (de=0 <= 60)
        "tier0_idle|settled_idle",          # 345720: de=70 > 60 -> settled_idle
    ], f"Unexpected simultaneous boundary tags: {probe_tags}"

    return {
        "evaluation_mutation_reference_fingerprint_invariant": True,
        "post_reference_cut_timestamps_tested": cuts_verified,
        "adversarial_future_variants_verified": variants_checked,
        "coincident_start_and_end_timestamps_included": min(8, len(coincident)),
        "simultaneous_edge_boundary_contract_verified": True,
        "ex_post_columns_excluded_by_construction": [
            "batch_instance.status",
            "batch_instance.total_seq_no",
            "batch_instance.cpu_avg",
            "batch_instance.cpu_max",
            "batch_instance.mem_avg",
            "batch_instance.mem_max",
            "batch_task.status",
            "batch_task.end_time",
        ],
    }


def crosscheck_with_nsad_research_adapter(
    nsad_repo: Path,
    machine_id: str,
    usage_source: Path,
    batch_task_archive: Path,
    numbered_cut_gz: Path,
    independent_tags: list[str],
    usage_is_numbered_csv: bool = False,
) -> dict[str, Any]:
    """Run NSAD's research `build_causal_machine_stream` in an isolated subprocess."""
    helper = """
import csv, gzip, json, sys, tarfile, io
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from context_conditioned_nsad.alibaba_adapter import (
    CausalBatchInterval, build_causal_machine_stream, classify_dag_stage
)

nsad_repo, machine, usage_src, task_tar, cut_gz, is_num = sys.argv[1:7]

def iter_tar(path, name):
    with tarfile.open(path, "r|gz") as tf:
        for m in tf:
            if m.isfile() and Path(m.name).name == name:
                with tf.extractfile(m) as s:
                    yield from csv.reader(line.decode("ascii") for line in s)

usage_rows = []
if is_num == "1":
    with open(usage_src, "r", encoding="ascii", newline="") as fh:
        for r10 in csv.reader(fh):
            row = r10[1:]
            if row[0] == machine:
                usage_rows.append((int(row[1]), row[2:9]))
else:
    for row in iter_tar(usage_src, "machine_usage.csv"):
        if row[0] == machine:
            usage_rows.append((int(row[1]), row[2:9]))

inst_raw = []
keys = set()
with gzip.open(cut_gz, "rt", encoding="ascii", newline="") as fh:
    for r in csv.reader(fh):
        row = r[1:]
        st = int(row[5] or -1)
        et = int(row[6] or -1)
        if st > 0 and not (0 < et < st):
            k = (row[2], row[1])
            keys.add(k)
            inst_raw.append((st, et if et > 0 else None, row[3] or "unk", row[1], int(row[8] or 1), k))

plans = {}
for row in iter_tar(task_tar, "batch_task.csv"):
    k = (row[2], row[0])
    if k in keys:
        plans[k] = (
            float(row[7] or 0.0),
            float(row[8] or 0.0),
            int(float(row[1] or 1)),
            bool(row[7]),
        )

ivs = []
for st, et, ttype, tname, seq_no, k in inst_raw:
    pcpu, pmem, inum, has_p = plans.get(k, (0.0, 0.0, 1, False))
    ivs.append(
        CausalBatchInterval(
            start_time=st,
            completion_edge_time=et,
            task_type=str(ttype),
            dag_stage=classify_dag_stage(tname),
            plan_cpu=pcpu,
            plan_mem=pmem,
            instance_num=inum,
            seq_no=seq_no,
            has_explicit_plan=has_p,
        )
    )

stream = build_causal_machine_stream(machine, usage_rows, [], ivs, t_ref_end=259200)
print(json.dumps({
    "n": len(stream.timestamps),
    "quantiles": {
        "lease_seconds": stream.quantiles.ref_active_lease_sec,
        "p50": stream.quantiles.ref_active_pcpu_p50,
        "p85": stream.quantiles.ref_active_pcpu_p85,
    },
    "c5": stream.tags_by_schema["C5_phase_x_batch_tier"],
}))
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            helper,
            str(nsad_repo),
            machine_id,
            str(usage_source),
            str(batch_task_archive),
            str(numbered_cut_gz),
            "1" if usage_is_numbered_csv else "0",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout)
    research_c5 = payload["c5"]
    assert len(research_c5) == len(independent_tags)
    mismatches = sum(1 for a, b in zip(research_c5, independent_tags, strict=True) if a != b)
    return {
        "nsad_research_commit": subprocess.run(
            ["git", "-C", str(nsad_repo), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip(),
        "total_compared": len(independent_tags),
        "tag_mismatches": mismatches,
        "research_quantiles": payload["quantiles"],
    }


def audit_phase2_and_joint_evaluation(
    core_longest: Any,
    ref_audit: dict[str, Any],
    longest_slice: tuple[int, int],
    eval_audit: dict[str, Any],
    tags_full: list[str],
) -> dict[str, Any]:
    la, lb = longest_slice
    ref_idx = ref_audit["indices"]
    eval_idx = eval_audit["indices"]

    X_ref_seg = ref_audit["X_rate"][la:lb]
    tags_ref_seg = [tags_full[int(ref_idx[k])] for k in range(la, lb)]
    tags_eval = [tags_full[int(eval_idx[k])] for k in range(len(eval_idx))]

    ref_tag_counts = Counter(tags_ref_seg)
    eval_tag_counts = Counter(tags_eval)

    p2_bundle = fit_context_reference(
        X_ref_seg, tags_ref_seg, feature_names=FEATURE_NAMES, config=ReferenceFitConfig()
    )
    supported_tags = sorted(p2_bundle.supported_contexts.keys())

    # Verify non-fallback on completely unseen synthetic tags + thin tags
    probe_eng = ContextConditionedNSADEngine(
        p2_bundle,
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    )
    finite_probe = X_ref_seg[:4].copy()
    probe_tags = [
        "tier1_std_batch|steady_active",   # thin in reference (3 < 200)
        "tier2_high_batch|steady_active",  # 0 in reference
        "tier0_idle|settled_idle",         # 0 in reference
        "completely_unseen|synthetic_tag", # 0 in reference
    ]
    probe_out = probe_eng.process_chunk(
        finite_probe,
        probe_tags,
        timestamps=[10.0, 20.0, 30.0, 40.0],
        frame_ids=[0, 1, 2, 3],
    )
    assert list(probe_out.operational_status) == ["CONTEXT_UNSEEN_OR_THIN_HOLD"] * 4
    assert list(probe_out.hold_mask) == [True] * 4
    assert list(probe_out.observable_mask) == [False] * 4
    assert list(probe_out.normal_confirmed_mask) == [False] * 4
    assert int(probe_eng.cusum.cumulative_valid_frames) == 0

    # Step-by-step full Evaluation run for both Core and Phase 2
    core_eng = core_longest.create_engine(
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    )
    p2_eng = ContextConditionedNSADEngine(
        p2_bundle,
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    )

    X_eval_rate = eval_audit["X_rate"]
    ts_eval = eval_audit["timestamps"]
    n_eval = eval_audit["input_rows"]

    core_statuses: list[str] = []
    p2_statuses: list[str] = []
    core_obs_list: list[bool] = []
    p2_obs_list: list[bool] = []
    p2_hold_tags = Counter()

    for i in range(n_eval):
        coords = {"timestamps": ts_eval[i : i + 1], "frame_ids": [i]}
        co = core_eng.process_chunk(X_eval_rate[i : i + 1], **coords)
        po = p2_eng.process_chunk(X_eval_rate[i : i + 1], [tags_eval[i]], **coords)
        cs = str(co.operational_status[0])
        ps = str(po.operational_status[0])
        core_statuses.append(cs)
        p2_statuses.append(ps)
        core_obs_list.append(bool(co.observable_mask[0]))
        p2_obs_list.append(bool(po.observable_mask[0]))
        if ps == "CONTEXT_UNSEEN_OR_THIN_HOLD":
            p2_hold_tags[tags_eval[i]] += 1
            assert bool(po.hold_mask[0]) is True
            assert bool(po.observable_mask[0]) is False
            assert bool(po.normal_confirmed_mask[0]) is False
        elif ps == "UNOBSERVABLE_MISSING_VALUE":
            assert bool(po.hold_mask[0]) is False
            assert bool(po.observable_mask[0]) is False

    core_flush = core_eng.flush()
    p2_flush = p2_eng.flush()

    joint_obs = 0
    core_alarm_joint = 0
    p2_alarm_joint = 0
    core_normal_to_p2_alarm = 0
    core_alarm_to_p2_normal = 0
    joint_pairs = Counter()

    for cs, ps, c_ob, p_ob in zip(
        core_statuses, p2_statuses, core_obs_list, p2_obs_list, strict=True
    ):
        if c_ob and p_ob:
            joint_obs += 1
            ca = cs == "OBSERVED_ALARM"
            pa = ps == "OBSERVED_ALARM"
            core_alarm_joint += int(ca)
            p2_alarm_joint += int(pa)
            if cs == "OBSERVED_NORMAL" and ps == "OBSERVED_ALARM":
                core_normal_to_p2_alarm += 1
            if cs == "OBSERVED_ALARM" and ps == "OBSERVED_NORMAL":
                core_alarm_to_p2_normal += 1
            joint_pairs[f"{cs} -> {ps}"] += 1

    return {
        "supported_tags": supported_tags,
        "reference_tag_counts": dict(ref_tag_counts),
        "evaluation_tag_counts": dict(eval_tag_counts),
        "phase2_hold_rows_by_tag": dict(p2_hold_tags),
        "phase2_total_hold_rows": sum(p2_hold_tags.values()),
        "unseen_and_thin_non_fallback_probe_passed": True,
        "core_status_counts": dict(Counter(core_statuses)),
        "phase2_status_counts": dict(Counter(p2_statuses)),
        "jointly_observable_rows": joint_obs,
        "joint_comparison": {
            "core_alarm": core_alarm_joint,
            "phase2_alarm": p2_alarm_joint,
            "core_normal_to_phase2_alarm": core_normal_to_p2_alarm,
            "core_alarm_to_phase2_normal": core_alarm_to_p2_normal,
            "status_pair_breakdown": dict(joint_pairs),
        },
        "core_operational_summary": core_eng.operational_summary(),
        "phase2_operational_summary": p2_eng.operational_summary(),
        "core_flush_realtime_episodes": len(core_flush["realtime_episodes"]),
        "phase2_flush_realtime_episodes": len(p2_flush["realtime_episodes"]),
        "_phase2_bundle": p2_bundle,
    }


def engine_state_digest(engine: Any) -> str:
    """Hash dynamic state of an engine via its official checkpoint payload."""
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "state.ckpt"
        return str(engine.save_checkpoint(p, include_fitted_models=False))


def audit_p1b_counterfactual_tag_swap(
    timestamps: np.ndarray,
    X_raw: np.ndarray,
    tags_full: list[str],
    totals_full: np.ndarray,
    calib: dict[str, Any],
    core_longest: Any,
    p2_bundle: Any,
) -> dict[str, Any]:
    """QA-E: Independent P1b distinct-tier window selection and direct-wheel counterfactual fork."""
    tr_full = make_rate_transformer()
    rates_full = tr_full.process_chunk(
        X_raw,
        feature_names=FEATURE_NAMES,
        timestamps=timestamps,
        frame_ids=np.arange(len(timestamps), dtype=np.int64),
    )
    valid_both = np.isfinite(X_raw).all(axis=1) & np.isfinite(rates_full.values).all(axis=1)
    eval_indices = np.flatnonzero((timestamps >= EVAL_WINDOW[0]) & (timestamps < EVAL_WINDOW[1]))

    high_tag = "tier2_high_batch|onset_0_30s"
    low_tag = "tier1_std_batch|onset_0_30s"
    p50 = float(calib["p50"])
    p85 = float(calib["p85"])

    selected_windows: list[dict[str, Any]] = []
    agg_by_side: dict[str, Counter[str]] = {"high_to_std": Counter(), "std_to_high": Counter()}

    for side_key, obs_tag, swap_tag, side_name in (
        ("high_to_std", high_tag, low_tag, "high"),
        ("std_to_high", low_tag, high_tag, "low"),
    ):
        pos = 256
        picked = 0
        while pos + 60 <= len(eval_indices) and picked < 3:
            warm_g = int(eval_indices[pos - 256])
            first_g = int(eval_indices[pos])
            last_g = int(eval_indices[pos + 59])

            # Ensure contiguous slice in evaluation indices (no missing index jumps)
            assert last_g - warm_g == 315
            distinct_ok = all(
                (totals_full[k] >= p85) if side_name == "high" else (totals_full[k] <= 0.6 * p50)
                for k in range(first_g, last_g + 1)
            )
            if (
                distinct_ok
                and bool(valid_both[warm_g : last_g + 1].all())
                and all(tags_full[k] == obs_tag for k in range(first_g, last_g + 1))
            ):
                # Direct-wheel counterfactual fork from cold start at `warm_g` (316 frames: 256 warmup + 60 eval)
                X_win_raw = X_raw[warm_g : last_g + 1]
                ts_win = timestamps[warm_g : last_g + 1]
                tags_obs = tags_full[warm_g : last_g + 1]
                tags_cf = list(tags_obs[:256]) + [swap_tag] * 60

                tr_a, tr_b = make_rate_transformer(), make_rate_transformer()
                core_a = core_longest.create_engine(
                    expected_sampling_interval=SAMPLING_INTERVAL,
                    comm_loss_gap_multiplier=GAP_MULTIPLIER,
                )
                core_b = core_longest.create_engine(
                    expected_sampling_interval=SAMPLING_INTERVAL,
                    comm_loss_gap_multiplier=GAP_MULTIPLIER,
                )
                p2_a = ContextConditionedNSADEngine(
                    p2_bundle,
                    expected_sampling_interval=SAMPLING_INTERVAL,
                    comm_loss_gap_multiplier=GAP_MULTIPLIER,
                )
                p2_b = ContextConditionedNSADEngine(
                    p2_bundle,
                    expected_sampling_interval=SAMPLING_INTERVAL,
                    comm_loss_gap_multiplier=GAP_MULTIPLIER,
                )

                # Feed 256 shared warmup rows frame-by-frame
                for r in range(256):
                    ra = tr_a.process_chunk(
                        X_win_raw[r : r + 1],
                        feature_names=FEATURE_NAMES,
                        timestamps=ts_win[r : r + 1],
                        frame_ids=[r],
                    )
                    rb = tr_b.process_chunk(
                        X_win_raw[r : r + 1],
                        feature_names=FEATURE_NAMES,
                        timestamps=ts_win[r : r + 1],
                        frame_ids=[r],
                    )
                    np.testing.assert_array_equal(ra.values, rb.values)
                    core_a.process_chunk(ra.values, timestamps=ts_win[r : r + 1], frame_ids=[r])
                    core_b.process_chunk(rb.values, timestamps=ts_win[r : r + 1], frame_ids=[r])
                    p2_a.process_chunk(
                        ra.values, [tags_obs[r]], timestamps=ts_win[r : r + 1], frame_ids=[r]
                    )
                    p2_b.process_chunk(
                        rb.values, [tags_cf[r]], timestamps=ts_win[r : r + 1], frame_ids=[r]
                    )

                # Verify exact pre-fork state equality across preprocessor, Core, and Phase 2
                assert repr(tr_a.get_state()) == repr(tr_b.get_state())
                core_pre_sha = engine_state_digest(core_a)
                assert core_pre_sha == engine_state_digest(core_b)
                p2_pre_sha = engine_state_digest(p2_a)
                assert p2_pre_sha == engine_state_digest(p2_b)

                pair_counts = Counter()
                p2_diff_rows = 0
                ledger_before_a = float(p2_a.cusum.get_state()["frozen_cum_ledger"])
                ledger_before_b = float(p2_b.cusum.get_state()["frozen_cum_ledger"])
                assert ledger_before_a == ledger_before_b

                for r in range(256, 316):
                    ra = tr_a.process_chunk(
                        X_win_raw[r : r + 1],
                        feature_names=FEATURE_NAMES,
                        timestamps=ts_win[r : r + 1],
                        frame_ids=[r],
                    )
                    rb = tr_b.process_chunk(
                        X_win_raw[r : r + 1],
                        feature_names=FEATURE_NAMES,
                        timestamps=ts_win[r : r + 1],
                        frame_ids=[r],
                    )
                    np.testing.assert_array_equal(ra.values, rb.values)
                    ca = core_a.process_chunk(ra.values, timestamps=ts_win[r : r + 1], frame_ids=[r])
                    cb = core_b.process_chunk(rb.values, timestamps=ts_win[r : r + 1], frame_ids=[r])
                    assert str(ca.operational_status[0]) == str(cb.operational_status[0])
                    np.testing.assert_allclose(
                        ca.gate1_score, cb.gate1_score, rtol=0.0, atol=0.0, equal_nan=True
                    )
                    np.testing.assert_allclose(
                        ca.realtime_ratio, cb.realtime_ratio, rtol=0.0, atol=0.0, equal_nan=True
                    )
                    np.testing.assert_allclose(
                        ca.frozen_cumulative_ledger,
                        cb.frozen_cumulative_ledger,
                        rtol=0.0,
                        atol=0.0,
                    )

                    pa = p2_a.process_chunk(
                        ra.values, [tags_obs[r]], timestamps=ts_win[r : r + 1], frame_ids=[r]
                    )
                    pb = p2_b.process_chunk(
                        rb.values, [tags_cf[r]], timestamps=ts_win[r : r + 1], frame_ids=[r]
                    )
                    sa = str(pa.operational_status[0])
                    sb = str(pb.operational_status[0])
                    pair_key = f"{sa}/{sb}"
                    pair_counts[pair_key] += 1
                    agg_by_side[side_key][pair_key] += 1
                    if (
                        sa != sb
                        or float(pa.gate1_score[0]) != float(pb.gate1_score[0])
                        or float(pa.realtime_ratio[0]) != float(pb.realtime_ratio[0])
                        or float(pa.frozen_cumulative_ledger[0]) != float(pb.frozen_cumulative_ledger[0])
                    ):
                        p2_diff_rows += 1

                assert engine_state_digest(core_a) == engine_state_digest(core_b)
                ledger_delta_obs = float(p2_a.cusum.get_state()["frozen_cum_ledger"]) - ledger_before_a
                ledger_delta_cf = float(p2_b.cusum.get_state()["frozen_cum_ledger"]) - ledger_before_b

                selected_windows.append(
                    {
                        "side": side_name,
                        "window_index": picked,
                        "eval_rel_start": pos,
                        "warmup_first_timestamp": int(ts_win[0]),
                        "eval_first_timestamp": int(ts_win[256]),
                        "eval_last_timestamp": int(ts_win[315]),
                        "observed_tag": obs_tag,
                        "counterfactual_tag": swap_tag,
                        "pre_fork_core_ckpt_sha256": core_pre_sha,
                        "pre_fork_phase2_ckpt_sha256": p2_pre_sha,
                        "physical_input_mismatches": 0,
                        "core_output_mismatches": 0,
                        "phase2_differing_rows": p2_diff_rows,
                        "phase2_status_pairs": dict(pair_counts),
                        "phase2_ledger_delta_observed": round(ledger_delta_obs, 6),
                        "phase2_ledger_delta_counterfactual": round(ledger_delta_cf, 6),
                    }
                )
                picked += 1
                pos += 60
            else:
                pos += 1

    summary_matrix = {}
    for side_key, c in agg_by_side.items():
        summary_matrix[side_key] = {
            "compared_rows": sum(c.values()),
            "normal_to_alarm": c["OBSERVED_NORMAL/OBSERVED_ALARM"],
            "alarm_to_normal": c["OBSERVED_ALARM/OBSERVED_NORMAL"],
            "both_normal": c["OBSERVED_NORMAL/OBSERVED_NORMAL"],
            "both_alarm": c["OBSERVED_ALARM/OBSERVED_ALARM"],
            "all_pairs": dict(c),
        }

    return {
        "selected_windows": selected_windows,
        "aggregated_transitions": summary_matrix,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alibaba-dir", type=Path, required=True)
    parser.add_argument("--numbered-cut-gz", type=Path, required=True)
    parser.add_argument("--numbered-usage-csv", type=Path, default=None)
    parser.add_argument("--nsad-repo", type=Path, required=True)
    parser.add_argument("--machine", default="m_384")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    t0 = time.monotonic()

    # 1. Verify raw archive checksums (machine_usage, batch_task, machine_meta, container_meta)
    archive_checks = {}
    for tbl in ("machine_usage", "batch_task", "machine_meta", "container_meta"):
        p = args.alibaba_dir / f"{tbl}.tar.gz"
        exp_bytes, exp_sha = OFFICIAL_ARCHIVES[tbl]
        act_bytes, act_sha = sha256_file(p)
        if (act_bytes, act_sha) != (exp_bytes, exp_sha):
            raise ValueError(f"Archive mismatch for {tbl}: {(act_bytes, act_sha)}")
        archive_checks[tbl] = {
            "bytes": act_bytes,
            "sha256": act_sha,
            "matches_official_v2018": True,
        }

    # 2. QA-A2/A3: Independent machine_usage extraction & preprocessing
    usage = extract_machine_usage_independent(
        args.alibaba_dir / "machine_usage.tar.gz", args.machine, args.numbered_usage_csv
    )
    ref_audit = audit_preprocessing_window(
        usage["X_raw"], usage["timestamps"], usage["qualities"], REF_WINDOW
    )
    buf_audit = audit_preprocessing_window(
        usage["X_raw"], usage["timestamps"], usage["qualities"], BUF_WINDOW
    )
    eval_audit = audit_preprocessing_window(
        usage["X_raw"], usage["timestamps"], usage["qualities"], EVAL_WINDOW
    )

    # 3. QA-B1..B4: Contiguous reference runs & FIRST_CONTIGUOUS / LONGEST_CONTIGUOUS
    ref_struct = audit_reference_runs_and_policies(
        ref_audit, eval_audit, usage["source_ids"]
    )
    core_longest = ref_struct.pop("_core_longest_model")
    longest_slice = ref_struct.pop("_longest_slice")

    # 4. QA-C1: Independent C5 tag reconstruction + canonical CSV hash check + research cross-check
    batch_join = load_batch_intervals_independent(
        args.numbered_cut_gz, args.alibaba_dir / "batch_task.tar.gz", args.machine
    )
    tags_full, totals_full, calib = reconstruct_c5_independent(
        usage["timestamps"], batch_join["intervals"], t_ref_end=REF_WINDOW[1]
    )
    tagless_csv_sha = write_and_hash_canonical_csv(
        usage["timestamps"], usage["source_ids"], usage["X_raw"], usage["qualities"], None
    )
    tagged_csv_sha = write_and_hash_canonical_csv(
        usage["timestamps"], usage["source_ids"], usage["X_raw"], usage["qualities"], tags_full
    )
    use_num_csv = bool(args.numbered_usage_csv and args.numbered_usage_csv.is_file())
    research_cmp = crosscheck_with_nsad_research_adapter(
        args.nsad_repo,
        args.machine,
        args.numbered_usage_csv if use_num_csv else (args.alibaba_dir / "machine_usage.tar.gz"),
        args.alibaba_dir / "batch_task.tar.gz",
        args.numbered_cut_gz,
        tags_full,
        usage_is_numbered_csv=use_num_csv,
    )

    # 5. QA-C3 & QA-D1/D2: Direct-wheel Core + Phase 2 evaluation
    joint_eval = audit_phase2_and_joint_evaluation(
        core_longest, ref_audit, longest_slice, eval_audit, tags_full
    )
    p2_bundle = joint_eval.pop("_phase2_bundle")

    # 6. QA-B3 & QA-C2: Adversarial evaluation-mutation & future-event causality proof
    core_fp = core_longest.create_engine(
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    ).get_identity_fingerprint()
    p2_fp = ContextConditionedNSADEngine(
        p2_bundle,
        expected_sampling_interval=SAMPLING_INTERVAL,
        comm_loss_gap_multiplier=GAP_MULTIPLIER,
    ).get_identity_fingerprint()
    causality_proof = run_adversarial_causality_and_nonleakage(
        usage["timestamps"],
        usage["X_raw"],
        usage["qualities"],
        batch_join["intervals"],
        tags_full,
        totals_full,
        calib,
        core_fp,
        p2_fp,
    )

    # 7. QA-E: Independent P1b counterfactual tag-swap direct-wheel verification
    p1b_swap = audit_p1b_counterfactual_tag_swap(
        usage["timestamps"],
        usage["X_raw"],
        tags_full,
        totals_full,
        calib,
        core_longest,
        p2_bundle,
    )

    def strip_arrays(d: dict[str, Any]) -> dict[str, Any]:
        return {
            k: v
            for k, v in d.items()
            if k not in ("indices", "X_raw", "X_rate", "valid_mask", "timestamps", "comm_loss_events")
        }

    report = {
        "machine_id": args.machine,
        "elapsed_sec": round(time.monotonic() - t0, 2),
        "qa_a_archives": archive_checks,
        "qa_a_machine_usage": {
            k: v
            for k, v in usage.items()
            if k not in ("timestamps", "source_ids", "X_raw", "qualities")
        },
        "qa_a_canonical_csv_hashes": {
            "tagless_core_csv_sha256": tagless_csv_sha,
            "expected_codex_core_csv_sha256": (
                "d0dfe02daa45841573912a006a7ea050655b272c1587300974fd32044df07f83"
            ),
            "tagless_matches_codex": (
                tagless_csv_sha
                == "d0dfe02daa45841573912a006a7ea050655b272c1587300974fd32044df07f83"
            ),
            "tagged_c5_csv_sha256": tagged_csv_sha,
            "expected_codex_c5_csv_sha256": (
                "b6428aa52594b410ceee30f5b724d3fbda9c7e7baf0f64e7c59e9df6c4545019"
            ),
            "tagged_matches_codex": (
                tagged_csv_sha
                == "b6428aa52594b410ceee30f5b724d3fbda9c7e7baf0f64e7c59e9df6c4545019"
            ),
        },
        "qa_a_windows": {
            "reference": strip_arrays(ref_audit),
            "buffer": strip_arrays(buf_audit),
            "evaluation": strip_arrays(eval_audit),
        },
        "qa_b_reference_structure": ref_struct,
        "qa_c_command_tags": {
            "batch_join": {k: v for k, v in batch_join.items() if k != "intervals"},
            "calibration": calib,
            "research_adapter_crosscheck": research_cmp,
            "adversarial_causality_and_nonleakage": causality_proof,
        },
        "qa_c3_and_d_direct_wheel_evaluation": joint_eval,
        "qa_e_counterfactual_tag_swap": p1b_swap,
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "OK", "elapsed_sec": report["elapsed_sec"], "output": str(args.output)}))


if __name__ == "__main__":
    main()
