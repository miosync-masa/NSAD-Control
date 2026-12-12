#!/usr/bin/env python3
"""Section 3 Independent Closure Audit Probe: F02 HMAC Clock-Index Storage,
Single-Query, Normal-Advance, and Save Overhead (`8f5822c` vs `aa53c50`).

Measures side-by-side across 3 alternating subprocess trials (`before_8f5822c` vs `after_aa53c50`)
on real `ext4` at full Alibaba `m_384` scale (`34,334` records / `68,385` valid clock coordinates):
  1. Clock index SQLite capacity (`Index.db` total bytes, isolated `clocks` table bytes,
     and exact per-coordinate byte delta from the 32-byte HMAC-SHA256 `proof BLOB`).
  2. Single-coordinate query latency (`Clock.locate(i)`: 10,000 random + 10,000 sequential
     queries in microseconds — `p50`, `p95`, `p99`, `mean`).
  3. Normal batch projection (`Index.add` across `1,073` batches / `34,334` records) and
     end-to-end `Session.advance` (`4,096` real `m_384` rows) throughput & latency delta.
  4. Save-time overhead:
       - Self-contained manual save `Clock.state()` full-scan SHA-256 check (`68,385` coords)
         and full `Session.save_checkpoint('manual')` wall-clock ms.
       - Incremental `auto` checkpoint `Index.reference()` (`O(1)` µs) and `Session._save_auto()` ms.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(float(s[idx]), 3)


def _sqlite_bytes(conn: Any) -> int:
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    return page_count * page_size


def _run_single_trial_worker(work_dir: Path, catalog: Path, trial_idx: int, label: str) -> dict[str, Any]:
    from nsad_control import blocks, history
    from nsad_control.session import RevisionCounter, Session

    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # ------------------------------------------------------------------
    # Part A: Full 34,334-record m_384 scale Index projection, SQLite storage,
    #         20,000 single-coordinate lookups, Clock.state(), and Index.reference()
    # ------------------------------------------------------------------
    # Generate realistic 34,334-record m_384 observation metadata matching exact m_384 valid counts
    # (34,296 Core valid frames, 34,089 Phase 2 valid frames, 37 missing, 207 Phase 2 HOLD, +1 end)
    total_rows = 34_333
    batches: list[tuple[int, str, list[dict[str, Any]], list[dict[str, Any]]]] = []
    core_v = 0
    p2_v = 0
    for b_num, start in enumerate(range(0, total_rows + 1, 32)):
        stop = min(total_rows + 1, start + 32)
        b_rows: list[dict[str, Any]] = []
        for r in range(start, stop):
            if r == total_rows:
                b_rows.append({"row": r, "seq": r, "kind": "end", "events": []})
                continue
            is_missing = (r % 928 == 17) and (r // 928 < 37)
            is_p2_hold = (not is_missing) and ((r % 165 == 41) and (r // 165 < 207))
            cv = None if is_missing else core_v
            pv = None if (is_missing or is_p2_hold) else p2_v
            if cv is not None:
                core_v += 1
            if pv is not None:
                p2_v += 1
            evs = [{"type": "decision"}] if (r % 400 == 199) else []
            b_rows.append(
                {
                    "row": r,
                    "seq": r,
                    "kind": "frame",
                    "frame_id": 34560 + r,
                    "timestamp": float(345600 + r * 10),
                    "core": {"valid_index": cv},
                    "phase2": {"valid_index": pv},
                    "events": evs,
                }
            )
        ctrls = [{"origin": "control", "index": b_num // 64, "row": start, "type": "speed"}] if b_num % 64 == 0 else []
        batches.append((b_num, f"{b_num:064x}", b_rows, ctrls))

    idx_obj = history.Index()
    has_proof_col = any(col[1] == "proof" for col in idx_obj.db.execute("PRAGMA table_info(clocks)").fetchall())

    t_add0 = time.perf_counter()
    for b_num, sha, b_rows, ctrls in batches:
        idx_obj.add(b_num, sha, b_rows, ctrls)
    index_add_total_ms = (time.perf_counter() - t_add0) * 1000.0

    total_coords = int(idx_obj.db.execute("SELECT COUNT(*) FROM clocks").fetchone()[0])
    full_index_db_bytes = _sqlite_bytes(idx_obj.db)

    # Measure isolated clocks-only SQLite DB bytes for exact per-coordinate table cost
    clocks_only_db = blocks.scratch()
    if has_proof_col:
        clocks_only_db.execute(
            "CREATE TABLE clocks(engine, idx INTEGER, fid, t, r, proof BLOB, PRIMARY KEY(engine,idx))"
        )
        rows_to_copy = idx_obj.db.execute("SELECT engine,idx,fid,t,r,proof FROM clocks").fetchall()
        clocks_only_db.executemany("INSERT INTO clocks VALUES(?,?,?,?,?,?)", rows_to_copy)
    else:
        clocks_only_db.execute("CREATE TABLE clocks(engine, idx INTEGER, fid, t, r, PRIMARY KEY(engine,idx))")
        rows_to_copy = idx_obj.db.execute("SELECT engine,idx,fid,t,r FROM clocks").fetchall()
        clocks_only_db.executemany("INSERT INTO clocks VALUES(?,?,?,?,?)", rows_to_copy)
    clocks_only_db.commit()
    clocks_only_bytes = _sqlite_bytes(clocks_only_db)
    clocks_only_db.close()

    # Single-coordinate lookup latency: 10,000 random + 10,000 sequential on phase2 Clock.locate()
    rng = random.Random(20261212 + trial_idx)
    p2_clock = idx_obj.clocks["phase2"]
    p2_len = len(p2_clock)
    rand_indices = [rng.randrange(p2_len) for _ in range(10_000)]
    seq_indices = [k % p2_len for k in range(10_000)]

    # Warm 200 queries
    for wi in rand_indices[:200]:
        p2_clock.locate(wi)

    rand_us: list[float] = []
    for q_idx in rand_indices:
        tq0 = time.perf_counter()
        res = p2_clock.locate(q_idx)
        rand_us.append((time.perf_counter() - tq0) * 1_000_000.0)
        assert res["valid_index"] == q_idx

    seq_us: list[float] = []
    for q_idx in seq_indices:
        tq0 = time.perf_counter()
        res = p2_clock.locate(q_idx)
        seq_us.append((time.perf_counter() - tq0) * 1_000_000.0)
        assert res["valid_index"] == q_idx

    # Clock.state() full verification cost (both engines = 68,385 coordinates, averaged over 5 runs)
    state_runs_ms: list[float] = []
    for _ in range(5):
        ts0 = time.perf_counter()
        s_core = idx_obj.clocks["core"].state()
        s_p2 = idx_obj.clocks["phase2"].state()
        state_runs_ms.append((time.perf_counter() - ts0) * 1000.0)
        assert len(s_core["rows"]) == core_v and len(s_p2["rows"]) == p2_v

    # Index.reference() O(1) incremental hash cost (used by auto saves, averaged over 1,000 calls)
    tr0 = time.perf_counter()
    for _ in range(1000):
        ref_d = idx_obj.reference()
        assert ref_d["phase2"]["count"] == p2_v
    ref_call_us = ((time.perf_counter() - tr0) * 1_000_000.0) / 1000.0

    idx_obj.db.close()

    # ------------------------------------------------------------------
    # Part B: Real Alibaba m_384 Session.advance (4,096 rows on real ext4) +
    #         manual save_checkpoint + _save_auto wall-clock measurement
    # ------------------------------------------------------------------
    st_dir = work_dir / f"real_m384_{label}_t{trial_idx}"
    if st_dir.exists():
        shutil.rmtree(st_dir)
    st_dir.mkdir(parents=True, exist_ok=True)
    lease = history.write_scope  # verify import
    _ = lease
    from nsad_control.checkpoints import ensure_seal_key
    from nsad_control.persistence import StorageLease, ensure_durable_dir, write_scope

    owner_lease = StorageLease.acquire_owner(st_dir, create_if_missing=True)
    try:
        canon_st = Path(owner_lease.canonical_path)
        revs = RevisionCounter(canon_st)
        with write_scope(canon_st, lease=owner_lease):
            revs.cleanup_temporaries()
            ensure_seal_key(canon_st)
            sess = Session.start("replay-m_384-longest", canon_st)
            sess.bind_revisions(revs)
            ensure_durable_dir(sess.session_dir, boundary=canon_st)
            sess.begin_history()

            adv_rows = 4096
            t_adv0 = time.perf_counter()
            rem = adv_rows
            while rem > 0:
                step_n = min(32, rem)
                sess.advance(step_n)
                rem -= step_n
            advance_elapsed_s = time.perf_counter() - t_adv0

            t_auto0 = time.perf_counter()
            sess._save_auto()
            auto_save_ms = (time.perf_counter() - t_auto0) * 1000.0

            t_man0 = time.perf_counter()
            manifest = sess.save_checkpoint("manual")
            manual_save_ms = (time.perf_counter() - t_man0) * 1000.0
            assert manifest["position"]["next_row"] == adv_rows

            if sess.history:
                sess.history.index.db.close()
    finally:
        owner_lease.release()

    return {
        "trial": trial_idx,
        "label": label,
        "has_hmac_proof_column": has_proof_col,
        "total_clock_coordinates": total_coords,
        "core_valid_coordinates": core_v,
        "phase2_valid_coordinates": p2_v,
        "full_index_db_bytes": full_index_db_bytes,
        "clocks_only_db_bytes": clocks_only_bytes,
        "clocks_only_bytes_per_coord": round(clocks_only_bytes / total_coords, 3),
        "index_add_34334_records_ms": round(index_add_total_ms, 3),
        "index_add_us_per_coord": round((index_add_total_ms * 1000.0) / total_coords, 3),
        "random_locate_us": {
            "mean": round(statistics.fmean(rand_us), 3),
            "p50": _percentile(rand_us, 50),
            "p95": _percentile(rand_us, 95),
            "p99": _percentile(rand_us, 99),
        },
        "sequential_locate_us": {
            "mean": round(statistics.fmean(seq_us), 3),
            "p50": _percentile(seq_us, 50),
            "p95": _percentile(seq_us, 95),
            "p99": _percentile(seq_us, 99),
        },
        "clock_state_68385_coords_median_ms": round(statistics.median(state_runs_ms), 3),
        "index_reference_auto_o1_us": round(ref_call_us, 3),
        "real_m384_4096_rows": {
            "advance_sec": round(advance_elapsed_s, 4),
            "advance_rows_per_sec": round(adv_rows / advance_elapsed_s, 2),
            "auto_save_ms": round(auto_save_ms, 3),
            "manual_save_ms": round(manual_save_ms, 3),
        },
    }


def _spawn_worker(codebase: Path, work_dir: Path, catalog: Path, trial_idx: int, label: str) -> dict[str, Any]:
    out_p = work_dir / f"hmac_perf_{label}_t{trial_idx}.json"
    env = {
        **os.environ,
        "PYTHONPATH": str(codebase / "backend"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NSAD_GATE1_PATH": "Standard",
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--internal-worker",
            "--work-dir",
            str(work_dir),
            "--catalog",
            str(catalog),
            "--trial-index",
            str(trial_idx),
            "--label",
            label,
            "--output",
            str(out_p),
        ],
        cwd=str(codebase),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"HMAC perf worker {label} trial {trial_idx} failed: {proc.stderr[-1500:]}")
    return json.loads(out_p.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--pre-worktree", type=Path, help="Path to 8f5822c worktree")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--internal-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--trial-index", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--label", type=str, default="after_aa53c50", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.internal_worker:
        res = _run_single_trial_worker(args.work_dir.resolve(), args.catalog.resolve(), args.trial_index, args.label)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return 0

    if args.pre_worktree is None:
        raise SystemExit("--pre-worktree is required")

    t0 = time.monotonic()
    work = args.work_dir.resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    before_trials: list[dict[str, Any]] = []
    after_trials: list[dict[str, Any]] = []
    # Alternating order across trials so thermal / cache drift cancels out
    for t_idx in range(args.trials):
        order = (
            [("before_8f5822c", args.pre_worktree.resolve(), before_trials), ("after_aa53c50", REPO_ROOT, after_trials)]
            if t_idx % 2 == 0
            else [
                ("after_aa53c50", REPO_ROOT, after_trials),
                ("before_8f5822c", args.pre_worktree.resolve(), before_trials),
            ]
        )
        for lbl, root_p, bucket in order:
            bucket.append(_spawn_worker(root_p, work, args.catalog.resolve(), t_idx, lbl))

    def med(items: list[dict[str, Any]], getter: Any) -> float:
        return round(float(statistics.median(getter(x) for x in items)), 3)

    b_clocks_b = int(before_trials[0]["clocks_only_db_bytes"])
    a_clocks_b = int(after_trials[0]["clocks_only_db_bytes"])
    b_full_b = int(before_trials[0]["full_index_db_bytes"])
    a_full_b = int(after_trials[0]["full_index_db_bytes"])
    n_coords = int(after_trials[0]["total_clock_coordinates"])

    delta_clocks_bytes = a_clocks_b - b_clocks_b
    delta_bytes_per_coord = round(delta_clocks_bytes / n_coords, 3)

    medians = {
        "total_clock_coordinates": n_coords,
        "clocks_only_db_bytes": {
            "before_8f5822c": b_clocks_b,
            "after_aa53c50": a_clocks_b,
            "delta_bytes": delta_clocks_bytes,
            "delta_bytes_per_coord": delta_bytes_per_coord,
        },
        "full_index_db_bytes": {
            "before_8f5822c": b_full_b,
            "after_aa53c50": a_full_b,
            "delta_bytes": a_full_b - b_full_b,
        },
        "single_random_locate_p50_us": {
            "before_8f5822c": med(before_trials, lambda x: x["random_locate_us"]["p50"]),
            "after_aa53c50": med(after_trials, lambda x: x["random_locate_us"]["p50"]),
        },
        "single_random_locate_p99_us": {
            "before_8f5822c": med(before_trials, lambda x: x["random_locate_us"]["p99"]),
            "after_aa53c50": med(after_trials, lambda x: x["random_locate_us"]["p99"]),
        },
        "single_sequential_locate_p50_us": {
            "before_8f5822c": med(before_trials, lambda x: x["sequential_locate_us"]["p50"]),
            "after_aa53c50": med(after_trials, lambda x: x["sequential_locate_us"]["p50"]),
        },
        "index_add_34334_records_ms": {
            "before_8f5822c": med(before_trials, lambda x: x["index_add_34334_records_ms"]),
            "after_aa53c50": med(after_trials, lambda x: x["index_add_34334_records_ms"]),
        },
        "clock_state_68385_coords_ms": {
            "before_8f5822c": med(before_trials, lambda x: x["clock_state_68385_coords_median_ms"]),
            "after_aa53c50": med(after_trials, lambda x: x["clock_state_68385_coords_median_ms"]),
        },
        "index_reference_auto_o1_us": {
            "before_8f5822c": med(before_trials, lambda x: x["index_reference_auto_o1_us"]),
            "after_aa53c50": med(after_trials, lambda x: x["index_reference_auto_o1_us"]),
        },
        "real_m384_4096_rows_advance_rows_per_sec": {
            "before_8f5822c": med(before_trials, lambda x: x["real_m384_4096_rows"]["advance_rows_per_sec"]),
            "after_aa53c50": med(after_trials, lambda x: x["real_m384_4096_rows"]["advance_rows_per_sec"]),
        },
        "real_m384_4096_rows_auto_save_ms": {
            "before_8f5822c": med(before_trials, lambda x: x["real_m384_4096_rows"]["auto_save_ms"]),
            "after_aa53c50": med(after_trials, lambda x: x["real_m384_4096_rows"]["auto_save_ms"]),
        },
        "real_m384_4096_rows_manual_save_ms": {
            "before_8f5822c": med(before_trials, lambda x: x["real_m384_4096_rows"]["manual_save_ms"]),
            "after_aa53c50": med(after_trials, lambda x: x["real_m384_4096_rows"]["manual_save_ms"]),
        },
    }

    checks = {
        "alternating_trials_completed": len(before_trials) >= 3 and len(after_trials) >= 3,
        "hmac_proof_column_verified_in_aa53c50": (
            all(not t["has_hmac_proof_column"] for t in before_trials)
            and all(t["has_hmac_proof_column"] for t in after_trials)
        ),
        "per_coord_storage_overhead_within_expected_sqlite_btree_envelope": 28.0 <= delta_bytes_per_coord <= 80.0,
        "single_query_p50_under_500us": medians["single_random_locate_p50_us"]["after_aa53c50"] < 500.0,
        "auto_save_clock_reference_remains_o1_under_100us": medians["index_reference_auto_o1_us"]["after_aa53c50"]
        < 100.0,
        "manual_clock_state_scan_under_2000ms_at_34k_rows": medians["clock_state_68385_coords_ms"]["after_aa53c50"]
        < 2000.0,
    }

    report = {
        "area": "CP3-S2-CLOSURE-F02-HMAC-PERF",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "trials_per_variant": args.trials,
        "all_passed": all(checks.values()),
        "checks": checks,
        "summary_medians": medians,
        "trials": {
            "before_8f5822c": before_trials,
            "after_aa53c50": after_trials,
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": report["area"],
                "all_passed": report["all_passed"],
                "delta_bytes_per_coord": delta_bytes_per_coord,
                "random_locate_p50_us_after": medians["single_random_locate_p50_us"]["after_aa53c50"],
                "clock_state_ms_after": medians["clock_state_68385_coords_ms"]["after_aa53c50"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
