#!/usr/bin/env python3
"""CP3-S2-A05: Independent bounded-memory and performance benchmark vs P2 main.

Executes alternating fresh-process measurements comparing P2 baseline (`main`
cf7c224) and Stage 2 (`8f5822c`) on identical CPU, real ext4 storage, and
1-thread BLAS settings, strictly separating:
  1. Direct service-layer replay (`34,334` records on `replay-m_384-longest`),
     container-bound inspection, random reads, streaming export, cold index
     rebuild, and midpoint (`17,166`) save + separate-process cold restore.
  2. Real HTTP + WebSocket-attached `MAX` playback (`uvicorn` + `/ws` client).
  3. Multi-scale steady-state RSS slope (`N = 2,000 / 6,000 / 18,000`) and
     `I-19` tag-envelope (`U_max`, `L_max`) guarantee vs non-guarantee checks.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SINGLE_THREAD_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "BLIS_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
}


def read_proc_mem_kb(pid: int | None = None) -> dict[str, int]:
    target = f"/proc/{pid}/status" if pid is not None else "/proc/self/status"
    out = {"VmRSS_kB": 0, "VmHWM_kB": 0, "VmSize_kB": 0}
    with open(target, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                out["VmRSS_kB"] = int(line.split()[1])
            elif line.startswith("VmHWM:"):
                out["VmHWM_kB"] = int(line.split()[1])
            elif line.startswith("VmSize:"):
                out["VmSize_kB"] = int(line.split()[1])
    return out


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def summarize_ms_values(ms: list[float]) -> dict[str, float]:
    if not ms:
        return {"count": 0, "mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
    return {
        "count": len(ms),
        "mean_ms": round(statistics.fmean(ms), 4),
        "p50_ms": round(percentile(ms, 0.50), 4),
        "p95_ms": round(percentile(ms, 0.95), 4),
        "p99_ms": round(percentile(ms, 0.99), 4),
        "max_ms": round(max(ms), 4),
    }


def summarize_sec_to_ms(values_sec: list[float]) -> dict[str, float]:
    return summarize_ms_values([v * 1000.0 for v in values_sec])


def linear_slope_bytes_per_row(samples: list[dict[str, int]], min_row: int) -> dict[str, float]:
    pts = [(float(s["row"]), float(s["VmRSS_kB"]) * 1024.0) for s in samples if s["row"] >= min_row]
    if len(pts) < 2:
        return {"min_row": min_row, "points": len(pts), "bytes_per_row": 0.0, "kib_per_1k_rows": 0.0}
    mx = statistics.fmean(p[0] for p in pts)
    my = statistics.fmean(p[1] for p in pts)
    num = sum((x - mx) * (y - my) for x, y in pts)
    den = sum((x - mx) ** 2 for x, _ in pts)
    slope = num / den if den > 0 else 0.0
    return {
        "min_row": min_row,
        "points": len(pts),
        "bytes_per_row": round(slope, 4),
        "kib_per_1k_rows": round(slope * 1000.0 / 1024.0, 4),
    }


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def dir_file_sizes(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    if not path.exists():
        return out
    for p in sorted(path.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(path))] = p.stat().st_size
    return out


# ---------------------------------------------------------------------------
# Subprocess workers (isolated allocator per trial / codebase)
# ---------------------------------------------------------------------------


def _worker_direct_trial(args: argparse.Namespace) -> int:
    backend_root = args.backend_root.resolve()
    sys.path.insert(0, str(backend_root))
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(args.catalog.resolve())
    os.environ["NSAD_CONTROL_STORAGE"] = str(args.storage.resolve())

    from nsad_control.runner import Runner  # type: ignore[import-not-found]

    variant = args.variant
    replay_id = args.replay_id
    storage = args.storage.resolve()
    if storage.exists():
        shutil.rmtree(storage)
    storage.mkdir(parents=True, exist_ok=True)

    mem_boot = read_proc_mem_kb()
    t_init0 = time.perf_counter()
    runner = Runner(storage)
    asyncio.run(runner.start_session(replay_id))
    t_init_sec = time.perf_counter() - t_init0

    session = runner.session
    assert session is not None

    core_lat_ms: list[float] = []
    phase2_lat_ms: list[float] = []
    commit_times: list[float] = []

    is_stage2 = getattr(session, "history", None) is not None
    if is_stage2:
        orig_commit = session.history.commit

        def timed_commit(meta: dict[str, Any]) -> Any:
            t0 = time.perf_counter()
            res = orig_commit(meta)
            commit_times.append(time.perf_counter() - t0)
            return res

        session.history.commit = timed_commit  # type: ignore[method-assign]

    rss_samples: list[dict[str, int]] = [{"row": 0, **read_proc_mem_kb()}]
    midpoint_row = 17166
    midpoint_save_info: dict[str, Any] = {}

    t_run0 = time.perf_counter()
    next_sample = 2000
    saved_mid = False
    while not session.finished:
        rem_to_mid = (midpoint_row - session.next_row) if (not saved_mid and session.next_row < midpoint_row) else 32
        rem_to_sample = (next_sample - session.next_row) if session.next_row < next_sample else 32
        step_n = max(1, min(32, rem_to_mid, rem_to_sample))
        produced = session.advance(step_n)
        for rec in produced:
            if rec.get("kind") == "frame" and "latency_ms" in rec:
                core_lat_ms.append(float(rec["latency_ms"]["core"]))
                if "phase2" in rec["latency_ms"]:
                    phase2_lat_ms.append(float(rec["latency_ms"]["phase2"]))
        if not saved_mid and session.next_row == midpoint_row:
            mem_before_save = read_proc_mem_kb()
            ts0 = time.perf_counter()
            cp_entry = asyncio.run(runner.save_checkpoint(session.session_id, session.rev))
            save_sec = time.perf_counter() - ts0
            mem_after_save = read_proc_mem_kb()
            cp_id = cp_entry["checkpoint_id"]
            cp_files = dir_file_sizes(storage / "checkpoints" / cp_id)
            midpoint_save_info = {
                "checkpoint_id": cp_id,
                "row": session.next_row,
                "save_sec": round(save_sec, 4),
                "total_bytes": sum(cp_files.values()),
                "files_bytes": cp_files,
                "rss_before_kB": mem_before_save["VmRSS_kB"],
                "rss_after_kB": mem_after_save["VmRSS_kB"],
                "hwm_after_kB": mem_after_save["VmHWM_kB"],
            }
            saved_mid = True
        if session.next_row >= next_sample:
            rss_samples.append({"row": len(session.records), **read_proc_mem_kb()})
            next_sample += 2000

    total_wall_sec = time.perf_counter() - t_run0 - midpoint_save_info.get("save_sec", 0.0)
    total_records = len(session.records)
    rss_samples.append({"row": total_records, **read_proc_mem_kb()})
    mem_end = read_proc_mem_kb()

    # Auto checkpoint breakdown: inspect latest auto checkpoint (e.g., 00034200)
    auto_root = session.session_dir / "auto"
    auto_marks = sorted(p for p in auto_root.iterdir() if p.is_dir()) if auto_root.is_dir() else []
    latest_auto = auto_marks[-1] if auto_marks else auto_root
    auto_files = dir_file_sizes(latest_auto)
    auto_adapter_bytes = auto_files.get("adapter.json", 0)
    auto_fixed_host_bytes = sum(v for k, v in auto_files.items() if k != "adapter.json")

    core_eng = session.host.engines["core"]
    p2_eng = session.host.engines["phase2"]
    core_state_bytes = int(core_eng.state_memory_bytes())
    p2_state_bytes = int(p2_eng.state_memory_bytes())
    container_info: dict[str, Any] = {
        "is_stage2": is_stage2,
        "core_engine_state_memory_bytes": core_state_bytes,
        "phase2_engine_state_memory_bytes": p2_state_bytes,
        "published_checkpoints_count": len(runner.checkpoints),
        "auto_marks_count": len(auto_marks),
        "latest_auto_mark": latest_auto.name if auto_marks else None,
        "auto_checkpoint_total_bytes": sum(auto_files.values()),
        "auto_adapter_json_bytes": auto_adapter_bytes,
        "auto_fixed_host_bytes": auto_fixed_host_bytes,
        "auto_files_bytes": auto_files,
    }

    if is_stage2:
        from nsad_control.history import DiskMap, Plan  # type: ignore[import-not-found]

        hist = session.history
        blocks = session.trace.values.blocks
        b_cache_sz = blocks.db.execute("PRAGMA cache_size").fetchone()[0]
        b_temp_store = blocks.db.execute("PRAGMA temp_store").fetchone()[0]
        b_mmap_sz = blocks.db.execute("PRAGMA mmap_size").fetchone()[0]
        b_pages = blocks.db.execute("PRAGMA page_count").fetchone()[0]
        b_psize = blocks.db.execute("PRAGMA page_size").fetchone()[0]

        h_cache_sz = hist.index.db.execute("PRAGMA cache_size").fetchone()[0]
        h_temp_store = hist.index.db.execute("PRAGMA temp_store").fetchone()[0]
        h_mmap_sz = hist.index.db.execute("PRAGMA mmap_size").fetchone()[0]
        h_pages = hist.index.db.execute("PRAGMA page_count").fetchone()[0]
        h_psize = hist.index.db.execute("PRAGMA page_size").fetchone()[0]
        clocks_rows = hist.index.db.execute("SELECT COUNT(*) FROM clocks").fetchone()[0]
        events_rows = hist.index.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        offsets_rows = hist.index.db.execute("SELECT COUNT(*) FROM offsets").fetchone()[0]
        gen_dir = storage.joinpath(*hist.parts)
        seg_files = list(gen_dir.glob("*.jsonl"))

        container_info.update(
            {
                "input_blocks": {
                    "length": blocks.length,
                    "cache_rows": len(blocks.cache),
                    "cache_rows_cap": 256,
                    "pragma_cache_size": b_cache_sz,
                    "pragma_temp_store": b_temp_store,
                    "pragma_mmap_size": b_mmap_sz,
                    "sqlite_bytes": int(b_pages * b_psize),
                    "envelope": blocks.envelope(),
                },
                "history": {
                    "cache_batches": len(hist.cache),
                    "cache_batches_cap": 32,
                    "bytes_cached": hist.bytes_cached,
                    "bytes_cached_cap": 16 << 20,
                    "pending_records": len(hist.pending["records"]),
                    "pending_control": len(hist.pending["control"]),
                    "auto_checkpoints_is_disk_map": isinstance(session.auto_checkpoints, DiskMap),
                    "outages_is_sqlite_plan": isinstance(session.outages, Plan),
                    "pragma_cache_size": h_cache_sz,
                    "pragma_temp_store": h_temp_store,
                    "pragma_mmap_size": h_mmap_sz,
                    "index_sqlite_bytes": int(h_pages * h_psize),
                    "clocks_table_rows": int(clocks_rows),
                    "events_table_rows": int(events_rows),
                    "offsets_table_rows": int(offsets_rows),
                    "segment_files_count": len(seg_files),
                    "segment_total_bytes": sum(f.stat().st_size for f in seg_files),
                    "generation": hist.parts[-1],
                    "session_id": session.session_id,
                },
            }
        )
    else:
        container_info.update(
            {
                "in_memory_records_len": len(session.records),
                "in_memory_control_log_len": len(session.control_log),
            }
        )

    # Random 1-row and 256-row page read latencies
    rng = random.Random(20261212)
    one_row_times: list[float] = []
    page_times: list[float] = []
    for _ in range(100):
        idx = rng.randrange(0, total_records)
        t0 = time.perf_counter()
        if is_stage2:
            rec = next(session.records.snapshot(idx, idx + 1))
        else:
            rec = session.records[idx]
        one_row_times.append(time.perf_counter() - t0)
        assert rec["row"] == idx

    for _ in range(100):
        idx = rng.randrange(0, max(1, total_records - 256))
        t0 = time.perf_counter()
        if is_stage2:
            page = list(session.records.snapshot(idx, idx + 256))
        else:
            page = list(session.records[idx : idx + 256])
        page_times.append(time.perf_counter() - t0)
        assert len(page) == 256 and page[0]["row"] == idx

    # Streaming EXPORT measurement (iterating snapshot chunks without materializing list in RAM)
    from nsad_control.jsonsafe import dumps  # type: ignore[import-not-found]

    mem_before_export = read_proc_mem_kb()
    t_exp0 = time.perf_counter()
    rec_lines = 0
    rec_bytes = 0
    rec_peak_rss = mem_before_export["VmRSS_kB"]
    rec_iter = session.records.snapshot() if is_stage2 else iter(session.records)
    for r in rec_iter:
        line = dumps(r) + "\n"
        rec_lines += 1
        rec_bytes += len(line.encode("utf-8"))
        if rec_lines % 4096 == 0:
            rec_peak_rss = max(rec_peak_rss, read_proc_mem_kb()["VmRSS_kB"])
    ev_lines = 0
    ev_bytes = 0
    rec_iter2 = session.records.snapshot() if is_stage2 else iter(session.records)
    ctrl_iter = session.control_log.snapshot() if is_stage2 else iter(session.control_log)
    for r in rec_iter2:
        for ev in r["events"]:
            line = (
                dumps(
                    {
                        "returned_at": {
                            "row": r["row"],
                            "frame_id": r.get("frame_id"),
                            "timestamp": r.get("timestamp"),
                            "wall_utc": r["returned_wall_utc"],
                        },
                        "epoch_id": r["epoch_id"],
                        "data_origin": r["origin"],
                        **ev,
                    }
                )
                + "\n"
            )
            ev_lines += 1
            ev_bytes += len(line.encode("utf-8"))
    for c in ctrl_iter:
        line = dumps(c) + "\n"
        ev_lines += 1
        ev_bytes += len(line.encode("utf-8"))
    export_sec = time.perf_counter() - t_exp0
    mem_after_export = read_proc_mem_kb()
    rec_peak_rss = max(rec_peak_rss, mem_after_export["VmRSS_kB"])

    asyncio.run(runner.stop())
    runner.release_for_exec()

    out = {
        "variant": variant,
        "replay_id": replay_id,
        "init_sec": round(t_init_sec, 4),
        "total_records": total_records,
        "direct_wall_sec": round(total_wall_sec, 4),
        "direct_rows_per_sec": round(total_records / total_wall_sec, 2),
        "mem_boot_kB": mem_boot,
        "mem_end_kB": mem_end,
        "rss_samples": rss_samples,
        "rss_slope_from_4k": linear_slope_bytes_per_row(rss_samples, 4000),
        "rss_slope_from_10k": linear_slope_bytes_per_row(rss_samples, 10000),
        "core_step_ms": summarize_ms_values(core_lat_ms),
        "phase2_step_ms": summarize_ms_values(phase2_lat_ms),
        "history_commit_ms": summarize_sec_to_ms(commit_times),
        "random_1row_read_ms": summarize_sec_to_ms(one_row_times),
        "random_256row_page_read_ms": summarize_sec_to_ms(page_times),
        "streaming_export": {
            "wall_sec": round(export_sec, 4),
            "records_lines": rec_lines,
            "records_bytes": rec_bytes,
            "events_lines": ev_lines,
            "events_bytes": ev_bytes,
            "rss_before_kB": mem_before_export["VmRSS_kB"],
            "rss_after_kB": mem_after_export["VmRSS_kB"],
            "rss_delta_kB": mem_after_export["VmRSS_kB"] - mem_before_export["VmRSS_kB"],
            "peak_rss_during_export_kB": rec_peak_rss,
        },
        "midpoint_save": midpoint_save_info,
        "containers": container_info,
    }
    args.worker_output.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return 0


def _worker_cold_restore(args: argparse.Namespace) -> int:
    backend_root = args.backend_root.resolve()
    sys.path.insert(0, str(backend_root))
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(args.catalog.resolve())
    os.environ["NSAD_CONTROL_STORAGE"] = str(args.storage.resolve())

    from nsad_control.runner import Runner  # type: ignore[import-not-found]

    mem_boot = read_proc_mem_kb()
    t0 = time.perf_counter()
    runner = Runner(args.storage.resolve())
    t_restore0 = time.perf_counter()
    status = asyncio.run(runner.restore(args.checkpoint_id))
    restore_sec = time.perf_counter() - t_restore0
    total_sec = time.perf_counter() - t0
    restored_row = int(runner.session.next_row) if runner.session is not None else int(status["session"]["head"])
    mem_after = read_proc_mem_kb()
    asyncio.run(runner.stop())
    runner.release_for_exec()

    out = {
        "checkpoint_id": args.checkpoint_id,
        "restored_next_row": restored_row,
        "restore_sec": round(restore_sec, 4),
        "boot_plus_restore_sec": round(total_sec, 4),
        "mem_boot_kB": mem_boot,
        "mem_after_kB": mem_after,
    }
    args.worker_output.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return 0


def _worker_cold_recover(args: argparse.Namespace) -> int:
    backend_root = args.backend_root.resolve()
    sys.path.insert(0, str(backend_root))
    os.environ["NSAD_CONTROL_STORAGE"] = str(args.storage.resolve())

    from nsad_control.history import History  # type: ignore[import-not-found]

    mem_boot = read_proc_mem_kb()
    t0 = time.perf_counter()
    hist = History.recover(args.storage.resolve(), args.session_id, args.generation)
    recover_sec = time.perf_counter() - t0
    mem_after = read_proc_mem_kb()
    head = hist.frontier["head"]
    controls = hist.frontier["controls"]
    hist.index.db.close()

    out = {
        "session_id": args.session_id,
        "generation": args.generation,
        "recovered_head": head,
        "recovered_controls": controls,
        "recover_sec": round(recover_sec, 4),
        "mem_boot_kB": mem_boot,
        "mem_after_kB": mem_after,
    }
    args.worker_output.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return 0


def _worker_multiscale_and_envelope(args: argparse.Namespace) -> int:
    backend_root = args.backend_root.resolve()
    sys.path.insert(0, str(backend_root))
    work = args.storage.resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    cat = work / "cat"
    cat.mkdir(parents=True, exist_ok=True)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)

    from nsad_control import replay  # type: ignore[import-not-found]
    from nsad_control.runner import Runner  # type: ignore[import-not-found]

    is_stage2 = args.variant == "stage2"

    def build_and_install(
        replay_id: str,
        eval_rows: int,
        eval_tags_fn: Any,
        ref_tags: tuple[str, str] = ("tag_alpha", "tag_beta"),
    ) -> None:
        rng = random.Random(42)
        csv_path = work / f"{replay_id}.csv"
        lines = ["source_id,timestamp,p,f,tag,tag_available_at"]
        # Reference [0, 5000): 500 rows (250 per ref tag >= 200 min_context_ref_frames)
        for i in range(500):
            ts = i * 10
            tag = ref_tags[i % 2]
            base = 25.0 if (i % 2 == 0) else 65.0
            val_p = round(base + rng.uniform(-1.5, 1.5), 4)
            lines.append(f"ref_{i},{ts},{val_p},{round(i * 2.5, 4)},{tag},{ts}")
        # Evaluation [6000, 6000 + eval_rows * 10)
        eval_end = 6000 + eval_rows * 10
        for j in range(eval_rows):
            ts = 6000 + j * 10
            tag = eval_tags_fn(j)
            base = 25.0 if (j % 2 == 0) else 65.0
            val_p = round(base + rng.uniform(-1.5, 1.5), 4)
            lines.append(f"eval_{j},{ts},{val_p},{round((600 + j) * 2.5, 4)},{tag},{ts}")
        csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        spec_path = work / f"{replay_id}_spec.json"
        spec_path.write_text(
            json.dumps(
                {
                    "schema": "local-replay-v1",
                    "id": replay_id,
                    "dataset": "a05-audit",
                    "version": "1",
                    "origin": "audit",
                    "data_origin": "synthetic",
                    "equipment_id": "eq-a05",
                    "stream_id": "eq-a05/s1",
                    "time_origin": "s",
                    "csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                    "sampling_interval": 10,
                    "rate_time_unit": 10,
                    "reference": [0, 5000],
                    "evaluation": [6000, eval_end],
                    "features": [
                        {"name": "p", "kind": "instantaneous", "unit": "kPa", "engine_unit": "kPa"},
                        {"name": "f", "kind": "counter", "unit": "L", "engine_unit": "L/10s"},
                    ],
                    "tag_source": "command",
                }
            ),
            encoding="utf-8",
        )
        replay.prepare(spec_path, csv_path, cat)

    if args.mode == "multiscale":
        n_rows = int(args.scale_rows)
        os.environ["NSAD_CONTROL_U_MAX"] = "64"
        os.environ["NSAD_CONTROL_L_MAX"] = "64"
        tags_16 = [f"ctx_tag_{k:02d}_fixedwidth_32bytes___" for k in range(16)]
        rid = f"replay-scale-{n_rows}"
        build_and_install(rid, n_rows, lambda j: tags_16[j % 16], ref_tags=(tags_16[0], tags_16[1]))

        st = work / f"run_{n_rows}"
        st.mkdir(parents=True, exist_ok=True)
        os.environ["NSAD_CONTROL_STORAGE"] = str(st)
        runner = Runner(st)
        asyncio.run(runner.start_session(rid))
        sess = runner.session
        assert sess is not None
        samples: list[dict[str, int]] = [{"row": 0, **read_proc_mem_kb()}]
        t0 = time.perf_counter()
        next_s = 1000
        while not sess.finished:
            sess.advance(min(32, max(1, next_s - sess.next_row)))
            if sess.next_row >= next_s:
                samples.append({"row": len(sess.records), **read_proc_mem_kb()})
                next_s += 1000
        wall_sec = time.perf_counter() - t0
        samples.append({"row": len(sess.records), **read_proc_mem_kb()})
        env = sess.trace.values.blocks.envelope() if is_stage2 else None
        asyncio.run(runner.stop())
        runner.release_for_exec()
        out = {
            "variant": args.variant,
            "scale_rows": n_rows,
            "total_records": len(sess.records),
            "wall_sec": round(wall_sec, 4),
            "rows_per_sec": round(len(sess.records) / wall_sec, 2),
            "rss_at_1k_kB": next((s["VmRSS_kB"] for s in samples if s["row"] >= 1000), 0),
            "rss_end_kB": samples[-1]["VmRSS_kB"],
            "hwm_end_kB": samples[-1]["VmHWM_kB"],
            "slope_from_1k": linear_slope_bytes_per_row(samples, 1000),
            "envelope": env,
            "samples": samples,
        }
        args.worker_output.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        return 0

    # args.mode == "envelope": test I-19 cases on Stage 2
    assert is_stage2
    cases: dict[str, Any] = {}

    def run_env_case(
        name: str,
        u_max_env: str,
        l_max_env: str,
        eval_rows: int,
        expected_tags: list[str],
    ) -> dict[str, Any]:
        os.environ["NSAD_CONTROL_U_MAX"] = u_max_env
        os.environ["NSAD_CONTROL_L_MAX"] = l_max_env
        rid = f"replay-env-{name}"
        build_and_install(
            rid,
            eval_rows,
            lambda j: expected_tags[j],
            ref_tags=(expected_tags[0], expected_tags[1]),
        )
        st = work / f"st_{name}"
        st.mkdir(parents=True, exist_ok=True)
        os.environ["NSAD_CONTROL_STORAGE"] = str(st)
        runner = Runner(st)
        asyncio.run(runner.start_session(rid))
        sess = runner.session
        assert sess is not None
        while not sess.finished:
            sess.advance(32)
        recs = list(sess.records.snapshot())
        obs_tags = [r["tag"] for r in recs if r["kind"] == "frame"]
        exact_tags_preserved = obs_tags == expected_tags
        env = sess.trace.values.blocks.envelope()
        meta_env = (runner.meta or {}).get("input_envelope")
        p2_eng = sess.host.engines["phase2"]
        p2_state_mem = int(p2_eng.state_memory_bytes())
        p2_summary = p2_eng.operational_summary()
        unseen_dict = p2_summary.get("unseen_tag_counts", {})
        hold_rows = sum(
            1
            for r in recs
            if r["kind"] == "frame"
            and r["phase2"]["hold"] is True
            and r["phase2"]["status"] == "CONTEXT_UNSEEN_OR_THIN_HOLD"
        )
        asyncio.run(runner.stop())
        runner.release_for_exec()
        return {
            "u_max_env": u_max_env,
            "l_max_env": l_max_env,
            "eval_rows": eval_rows,
            "canonical_records": len(recs),
            "exact_tags_preserved_no_drop_no_rename": exact_tags_preserved,
            "blocks_envelope": env,
            "meta_input_envelope": meta_env,
            "phase2_state_memory_bytes": p2_state_mem,
            "phase2_unseen_tag_counts_keys": len(unseen_dict),
            "phase2_hold_rows": hold_rows,
        }

    # 1. within: U=64, L=64
    tags_within = [f"t{k:02d}_" + ("x" * 60) for k in range(64)]  # exact 64 UTF-8 bytes
    eval_within = [tags_within[j % 64] for j in range(256)]
    c1 = run_env_case("within-u64-l64", "64", "64", 256, eval_within)
    c1["pass"] = (
        c1["blocks_envelope"]["tag_envelope"] == "within"
        and c1["blocks_envelope"]["tag_count"] == 64
        and c1["blocks_envelope"]["max_utf8_bytes"] == 64
        and c1["exact_tags_preserved_no_drop_no_rename"]
        and c1["canonical_records"] == 257
    )
    cases["within_u64_l64"] = c1

    # 2. outside U: U=65, L=16
    tags_u65 = [f"tag_u65_{k:03d}_____" for k in range(65)]
    eval_u65 = [tags_u65[j % 65] for j in range(260)]
    c2 = run_env_case("outside-u65", "64", "64", 260, eval_u65)
    c2["pass"] = (
        c2["blocks_envelope"]["tag_envelope"] == "outside"
        and c2["blocks_envelope"]["tag_count"] == 65
        and c2["exact_tags_preserved_no_drop_no_rename"]
        and c2["canonical_records"] == 261
    )
    cases["outside_u65"] = c2

    # 3. outside L: U=4, L=65
    tags_l65 = [f"tl{k}_" + ("y" * 61) for k in range(4)]  # 65 UTF-8 bytes
    eval_l65 = [tags_l65[j % 4] for j in range(128)]
    c3 = run_env_case("outside-l65", "64", "64", 128, eval_l65)
    c3["pass"] = (
        c3["blocks_envelope"]["tag_envelope"] == "outside"
        and c3["blocks_envelope"]["max_utf8_bytes"] == 65
        and c3["exact_tags_preserved_no_drop_no_rename"]
        and c3["canonical_records"] == 129
    )
    cases["outside_l65"] = c3

    # 4. outside unbounded novel unseen tags: 2 supported + 1500 unique unseen tags
    eval_novel = ["tag_sup_a", "tag_sup_b"] + [f"unseen_novel_tag_{k:05d}" for k in range(1500)]
    c4 = run_env_case("outside-novel-1500", "64", "64", len(eval_novel), eval_novel)
    c4["pass"] = (
        c4["blocks_envelope"]["tag_envelope"] == "outside"
        and c4["blocks_envelope"]["tag_count"] == 1502
        and c4["exact_tags_preserved_no_drop_no_rename"]
        and c4["phase2_unseen_tag_counts_keys"] == 1500
        and c4["phase2_hold_rows"] == 1500
    )
    cases["outside_novel_1500_tags"] = c4

    # 5. unspecified: U_MAX=0, L_MAX=0
    eval_unspec = [f"tag_unspec_{j % 8}" for j in range(128)]
    c5 = run_env_case("unspecified-env", "0", "0", 128, eval_unspec)
    c5["pass"] = (
        c5["blocks_envelope"]["tag_envelope"] == "unspecified"
        and c5["exact_tags_preserved_no_drop_no_rename"]
        and c5["canonical_records"] == 129
    )
    cases["unspecified_envelope"] = c5

    args.worker_output.write_text(json.dumps(cases, indent=2) + "\n", encoding="utf-8")
    return 0


# ---------------------------------------------------------------------------
# WebSocket MAX playback trial (real uvicorn server + real TCP WebSocket client)
# ---------------------------------------------------------------------------


async def _ws_max_client(port: int, replay_id: str) -> dict[str, Any]:
    import websockets  # type: ignore[import-not-found]

    base = f"http://127.0.0.1:{port}"

    def post_json(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))

    deadline = time.monotonic() + 30.0
    while True:
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=2) as resp:
                if resp.status == 200:
                    break
        except Exception as err:
            if time.monotonic() >= deadline:
                raise TimeoutError("uvicorn server failed to become ready") from err
            await asyncio.sleep(0.05)

    started = post_json("/api/session/start", {"scenario": replay_id})
    sid = started["session"]["session_id"]
    rev = started["session"]["rev"]

    ws_url = f"ws://127.0.0.1:{port}/ws"
    received_rows = 0
    finished_status = False
    t_play0 = 0.0

    async with websockets.connect(ws_url, max_size=64 << 20) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
        assert hello["type"] == "hello"
        t_play0 = time.perf_counter()
        post_json("/api/session/play", {"speed": 0, "session_id": sid, "rev": rev})
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=180))
            mtype = msg.get("type")
            if mtype == "records":
                recs = msg["records"]
                assert msg["start"] == received_rows, f"WS gap: expected {received_rows}, got {msg['start']}"
                assert recs[0]["row"] == received_rows
                received_rows += len(recs)
            elif mtype == "status":
                sess = msg.get("session") or {}
                if sess.get("finished") and received_rows >= 34334:
                    finished_status = True
                    break
            if received_rows >= 34334 and finished_status:
                break
        wall_sec = time.perf_counter() - t_play0

    # Measure fresh-client full WebSocket resync after 34,334 rows are committed
    t_resync0 = time.perf_counter()
    resync_rows = 0
    async with websockets.connect(ws_url, max_size=64 << 20) as ws2:
        while resync_rows < 34334:
            msg = json.loads(await asyncio.wait_for(ws2.recv(), timeout=180))
            if msg.get("type") == "records":
                assert msg["start"] == resync_rows
                resync_rows += len(msg["records"])
    resync_sec = time.perf_counter() - t_resync0

    return {
        "session_id": sid,
        "ws_max_wall_sec": round(wall_sec, 4),
        "ws_max_rows_per_sec": round(received_rows / wall_sec, 2),
        "ws_received_records": received_rows,
        "fresh_ws_full_resync_sec": round(resync_sec, 4),
        "fresh_ws_resync_records": resync_rows,
    }


def run_ws_max_trial(
    python_exe: Path,
    backend_root: Path,
    variant: str,
    catalog: Path,
    storage: Path,
    replay_id: str,
) -> dict[str, Any]:
    if storage.exists():
        shutil.rmtree(storage)
    storage.mkdir(parents=True, exist_ok=True)
    port = free_tcp_port()
    env = {
        **os.environ,
        **SINGLE_THREAD_ENV,
        "PYTHONPATH": str(backend_root),
        "NSAD_CONTROL_REPLAY_CATALOG": str(catalog),
        "NSAD_CONTROL_STORAGE": str(storage),
    }
    proc = subprocess.Popen(
        [
            str(python_exe),
            "-m",
            "uvicorn",
            "nsad_control.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        ws_metrics = asyncio.run(_ws_max_client(port, replay_id))
        server_mem = read_proc_mem_kb(proc.pid)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    return {
        "variant": variant,
        **ws_metrics,
        "server_mem_end_kB": server_mem,
    }


# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------


def run_subworker(cmd_args: list[str], extra_env: dict[str, str] | None = None) -> None:
    env = {**os.environ, **SINGLE_THREAD_ENV}
    if extra_env:
        env.update(extra_env)
    subprocess.run(cmd_args, env=env, check=True)


def run_a05(
    catalog: Path,
    work_dir: Path,
    p2_worktree: Path,
    replay_id: str,
    trials: int,
    *,
    phase: str = "all",
    only_trial: int | None = None,
    only_variant: str | None = None,
    resume: bool = False,
) -> dict[str, Any] | None:
    t0 = time.monotonic()
    keep_work = resume or (phase != "all")
    if not keep_work and work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    python_exe = Path(sys.executable)
    s2_backend = REPO_ROOT / "backend"
    p2_backend = p2_worktree / "backend"
    this_script = Path(__file__).resolve()

    trial_indices = [only_trial] if only_trial is not None else list(range(trials))
    all_variants = (("p2_main", p2_backend), ("stage2", s2_backend))
    active_variants = tuple((v, b) for v, b in all_variants if only_variant in (None, v))

    try:
        # 1. Alternating Direct Service-Layer Trials (P2_i then Stage2_i)
        if phase in ("all", "direct"):
            for trial_idx in trial_indices:
                for variant, backend_dir in active_variants:
                    st = work_dir / f"direct_{variant}_t{trial_idx}"
                    w_out = work_dir / f"direct_{variant}_t{trial_idx}.json"
                    r_out = work_dir / f"restore_{variant}_t{trial_idx}.json"
                    rec_out = work_dir / f"recover_stage2_t{trial_idx}.json"
                    need_all = not (
                        resume
                        and w_out.is_file()
                        and r_out.is_file()
                        and (variant != "stage2" or rec_out.is_file())
                    )
                    if need_all:
                        if not (resume and w_out.is_file() and st.is_dir()):
                            run_subworker(
                                [
                                    str(python_exe),
                                    str(this_script),
                                    "--internal-worker",
                                    "direct",
                                    "--variant",
                                    variant,
                                    "--backend-root",
                                    str(backend_dir),
                                    "--catalog",
                                    str(catalog),
                                    "--storage",
                                    str(st),
                                    "--replay-id",
                                    replay_id,
                                    "--worker-output",
                                    str(w_out),
                                ]
                            )
                        trial_data = json.loads(w_out.read_text(encoding="utf-8"))
                        cp_id = trial_data["midpoint_save"]["checkpoint_id"]
                        if not (resume and r_out.is_file()):
                            run_subworker(
                                [
                                    str(python_exe),
                                    str(this_script),
                                    "--internal-worker",
                                    "cold-restore",
                                    "--variant",
                                    variant,
                                    "--backend-root",
                                    str(backend_dir),
                                    "--catalog",
                                    str(catalog),
                                    "--storage",
                                    str(st),
                                    "--checkpoint-id",
                                    cp_id,
                                    "--worker-output",
                                    str(r_out),
                                ]
                            )
                        if variant == "stage2" and not (resume and rec_out.is_file()):
                            h_info = trial_data["containers"]["history"]
                            run_subworker(
                                [
                                    str(python_exe),
                                    str(this_script),
                                    "--internal-worker",
                                    "cold-recover",
                                    "--variant",
                                    "stage2",
                                    "--backend-root",
                                    str(s2_backend),
                                    "--storage",
                                    str(st),
                                    "--session-id",
                                    h_info["session_id"],
                                    "--generation",
                                    h_info["generation"],
                                    "--worker-output",
                                    str(rec_out),
                                ]
                            )
                        shutil.rmtree(st, ignore_errors=True)

        # 2. Alternating Real HTTP + WebSocket-attached MAX trials
        if phase in ("all", "ws"):
            for trial_idx in trial_indices:
                for variant, backend_dir in active_variants:
                    ws_out = work_dir / f"ws_{variant}_t{trial_idx}.json"
                    if not (resume and ws_out.is_file()):
                        st = work_dir / f"ws_{variant}_t{trial_idx}"
                        ws_res = run_ws_max_trial(python_exe, backend_dir, variant, catalog, st, replay_id)
                        ws_res["trial"] = trial_idx
                        ws_out.write_text(json.dumps(ws_res, indent=2) + "\n", encoding="utf-8")
                        shutil.rmtree(st, ignore_errors=True)

        # 3. Multi-scale steady-state RSS slope (N = 2,000 / 6,000 / 18,000) & 4. I-19 Envelope
        if phase in ("all", "multiscale"):
            for scale_n in (2000, 6000, 18000):
                for variant, backend_dir in (("p2_main", p2_backend), ("stage2", s2_backend)):
                    st = work_dir / f"scale_{variant}_{scale_n}"
                    m_out = work_dir / f"scale_{variant}_{scale_n}.json"
                    if not (resume and m_out.is_file()):
                        run_subworker(
                            [
                                str(python_exe),
                                str(this_script),
                                "--internal-worker",
                                "multiscale",
                                "--mode",
                                "multiscale",
                                "--variant",
                                variant,
                                "--backend-root",
                                str(backend_dir),
                                "--storage",
                                str(st),
                                "--scale-rows",
                                str(scale_n),
                                "--worker-output",
                                str(m_out),
                            ]
                        )
                        shutil.rmtree(st, ignore_errors=True)

            env_st = work_dir / "envelope_suite"
            env_out = work_dir / "envelope_suite.json"
            if not (resume and env_out.is_file()):
                run_subworker(
                    [
                        str(python_exe),
                        str(this_script),
                        "--internal-worker",
                        "multiscale",
                        "--mode",
                        "envelope",
                        "--variant",
                        "stage2",
                        "--backend-root",
                        str(s2_backend),
                        "--storage",
                        str(env_st),
                        "--worker-output",
                        str(env_out),
                    ]
                )
                shutil.rmtree(env_st, ignore_errors=True)

        if phase not in ("all", "finalize"):
            return None

        # Assemble final aggregated report from all completed trials
        direct_trials: dict[str, list[dict[str, Any]]] = {"p2_main": [], "stage2": []}
        cold_restore_trials: dict[str, list[dict[str, Any]]] = {"p2_main": [], "stage2": []}
        cold_recover_trials: list[dict[str, Any]] = []
        ws_trials: dict[str, list[dict[str, Any]]] = {"p2_main": [], "stage2": []}
        multiscale: dict[str, list[dict[str, Any]]] = {"p2_main": [], "stage2": []}

        for trial_idx in range(trials):
            for variant in ("p2_main", "stage2"):
                td = json.loads((work_dir / f"direct_{variant}_t{trial_idx}.json").read_text(encoding="utf-8"))
                td["trial"] = trial_idx
                direct_trials[variant].append(td)

                rd = json.loads((work_dir / f"restore_{variant}_t{trial_idx}.json").read_text(encoding="utf-8"))
                rd["trial"] = trial_idx
                cold_restore_trials[variant].append(rd)

                wd = json.loads((work_dir / f"ws_{variant}_t{trial_idx}.json").read_text(encoding="utf-8"))
                wd["trial"] = trial_idx
                ws_trials[variant].append(wd)

            recd = json.loads((work_dir / f"recover_stage2_t{trial_idx}.json").read_text(encoding="utf-8"))
            recd["trial"] = trial_idx
            cold_recover_trials.append(recd)

        for scale_n in (2000, 6000, 18000):
            for variant in ("p2_main", "stage2"):
                md = json.loads((work_dir / f"scale_{variant}_{scale_n}.json").read_text(encoding="utf-8"))
                multiscale[variant].append(md)

        envelope_cases = json.loads((work_dir / "envelope_suite.json").read_text(encoding="utf-8"))
    finally:
        if phase in ("all", "finalize"):
            shutil.rmtree(work_dir, ignore_errors=True)

    def median_of(items: list[dict[str, Any]], getter: Any) -> float:
        return round(float(statistics.median(getter(x) for x in items)), 4)

    p2_end_rss_med = median_of(direct_trials["p2_main"], lambda x: x["mem_end_kB"]["VmRSS_kB"])
    s2_end_rss_med = median_of(direct_trials["stage2"], lambda x: x["mem_end_kB"]["VmRSS_kB"])
    p2_hwm_med = median_of(direct_trials["p2_main"], lambda x: x["mem_end_kB"]["VmHWM_kB"])
    s2_hwm_med = median_of(direct_trials["stage2"], lambda x: x["mem_end_kB"]["VmHWM_kB"])
    p2_slope10k_med = median_of(direct_trials["p2_main"], lambda x: x["rss_slope_from_10k"]["bytes_per_row"])
    s2_slope10k_med = median_of(direct_trials["stage2"], lambda x: x["rss_slope_from_10k"]["bytes_per_row"])
    p2_rps_med = median_of(direct_trials["p2_main"], lambda x: x["direct_rows_per_sec"])
    s2_rps_med = median_of(direct_trials["stage2"], lambda x: x["direct_rows_per_sec"])

    s2_c = direct_trials["stage2"][0]["containers"]
    p2_c = direct_trials["p2_main"][0]["containers"]

    container_bounds_ok = all(
        t["containers"]["input_blocks"]["cache_rows"] <= 256
        and t["containers"]["input_blocks"]["pragma_cache_size"] == -4096
        and t["containers"]["input_blocks"]["pragma_temp_store"] == 1
        and t["containers"]["input_blocks"]["pragma_mmap_size"] == 0
        and t["containers"]["history"]["cache_batches"] <= 32
        and t["containers"]["history"]["bytes_cached"] <= (16 << 20)
        and t["containers"]["history"]["auto_checkpoints_is_disk_map"] is True
        and t["containers"]["history"]["outages_is_sqlite_plan"] is True
        and t["containers"]["history"]["pragma_cache_size"] == -4096
        and t["containers"]["history"]["pragma_temp_store"] == 1
        and t["containers"]["history"]["pragma_mmap_size"] == 0
        for t in direct_trials["stage2"]
    )

    multiscale_s2_end = [m["rss_end_kB"] for m in multiscale["stage2"]]
    multiscale_p2_end = [m["rss_end_kB"] for m in multiscale["p2_main"]]
    envelope_all_passed = all(c["pass"] for c in envelope_cases.values())
    ws_all_34334 = all(
        t["ws_received_records"] == 34334 and t["fresh_ws_resync_records"] == 34334
        for v in ("p2_main", "stage2")
        for t in ws_trials[v]
    )

    checks = {
        "container_bounds_respected": container_bounds_ok,
        "stage2_reduces_end_rss_vs_p2": s2_end_rss_med < p2_end_rss_med,
        "stage2_reduces_hwm_vs_p2": s2_hwm_med < p2_hwm_med,
        "stage2_reduces_rss_slope_vs_p2": s2_slope10k_med < p2_slope10k_med,
        "auto_adapter_compact_vs_p2": s2_c["auto_adapter_json_bytes"] < 200_000
        and p2_c["auto_adapter_json_bytes"] > 1_000_000,
        "multiscale_stage2_bounded_vs_p2": (multiscale_s2_end[-1] - multiscale_s2_end[0])
        < (multiscale_p2_end[-1] - multiscale_p2_end[0]),
        "i19_envelope_and_no_filtering": envelope_all_passed,
        "ws_max_and_resync_complete": ws_all_34334,
    }
    all_passed = all(checks.values())

    return {
        "area": "CP3-S2-A05",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "trials_per_variant": trials,
        "execution_order": "strictly_alternating_fresh_subprocesses (p2_main_0, stage2_0, p2_main_1, stage2_1, ...)",
        "all_passed": all_passed,
        "checks": checks,
        "summary_medians": {
            "direct_end_rss_kB": {
                "p2_main": p2_end_rss_med,
                "stage2": s2_end_rss_med,
                "delta_kB": round(s2_end_rss_med - p2_end_rss_med, 2),
            },
            "direct_hwm_kB": {
                "p2_main": p2_hwm_med,
                "stage2": s2_hwm_med,
                "delta_kB": round(s2_hwm_med - p2_hwm_med, 2),
            },
            "direct_rss_slope_10k_to_end_bytes_per_row": {
                "p2_main": p2_slope10k_med,
                "stage2": s2_slope10k_med,
            },
            "direct_rows_per_sec": {
                "p2_main": p2_rps_med,
                "stage2": s2_rps_med,
            },
            "ws_max_rows_per_sec": {
                "p2_main": median_of(ws_trials["p2_main"], lambda x: x["ws_max_rows_per_sec"]),
                "stage2": median_of(ws_trials["stage2"], lambda x: x["ws_max_rows_per_sec"]),
            },
            "ws_server_end_rss_kB": {
                "p2_main": median_of(ws_trials["p2_main"], lambda x: x["server_mem_end_kB"]["VmRSS_kB"]),
                "stage2": median_of(ws_trials["stage2"], lambda x: x["server_mem_end_kB"]["VmRSS_kB"]),
            },
            "fresh_ws_full_resync_sec": {
                "p2_main": median_of(ws_trials["p2_main"], lambda x: x["fresh_ws_full_resync_sec"]),
                "stage2": median_of(ws_trials["stage2"], lambda x: x["fresh_ws_full_resync_sec"]),
            },
            "auto_adapter_json_bytes": {
                "p2_main": p2_c["auto_adapter_json_bytes"],
                "stage2": s2_c["auto_adapter_json_bytes"],
            },
            "auto_fixed_host_bytes": {
                "p2_main": p2_c["auto_fixed_host_bytes"],
                "stage2": s2_c["auto_fixed_host_bytes"],
            },
            "midpoint_17166_save_sec": {
                "p2_main": median_of(direct_trials["p2_main"], lambda x: x["midpoint_save"]["save_sec"]),
                "stage2": median_of(direct_trials["stage2"], lambda x: x["midpoint_save"]["save_sec"]),
            },
            "midpoint_17166_checkpoint_bytes": {
                "p2_main": direct_trials["p2_main"][0]["midpoint_save"]["total_bytes"],
                "stage2": direct_trials["stage2"][0]["midpoint_save"]["total_bytes"],
            },
            "midpoint_17166_cold_restore_sec": {
                "p2_main": median_of(cold_restore_trials["p2_main"], lambda x: x["restore_sec"]),
                "stage2": median_of(cold_restore_trials["stage2"], lambda x: x["restore_sec"]),
            },
            "stage2_cold_index_recover_34334_sec": median_of(cold_recover_trials, lambda x: x["recover_sec"]),
        },
        "direct_trials": direct_trials,
        "cold_restore_trials": cold_restore_trials,
        "stage2_cold_recover_trials": cold_recover_trials,
        "ws_max_trials": ws_trials,
        "multiscale_trials": multiscale,
        "i19_tag_envelope_cases": envelope_cases,
        "deferred_stage_notes": {
            "manual_checkpoint_timeline_jsonl": (
                "Manual checkpoint timeline.jsonl remains full-history in Stage 2 (~57.5 MB at row 17,166); "
                "bounded/streaming manual checkpoint format is scheduled for Stage 4."
            ),
            "sqlite_derived_index_footprint": (
                "Derived SQLite index (offsets/events/clocks) uses bounded page cache (-4096 KiB, temp_store=FILE, "
                "mmap_size=0) in RAM while on-disk size scales O(N) with committed rows (~5.3 MB at 34,334 rows)."
            ),
            "legacy_ws_cold_resync_slice_reads": (
                "Legacy /ws full-history resync calls Log.__getitem__(slice), issuing 1-row History.read() calls "
                "outside the 32-batch cache; Stage 3 /ws/v2 bounded tail sync replaces full-history browser bootstrap."
            ),
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--p2-worktree", type=Path)
    parser.add_argument("--replay-id", default="replay-m_384-longest")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--phase", choices=("all", "direct", "ws", "multiscale", "finalize"), default="all")
    parser.add_argument("--only-trial", type=int, default=None)
    parser.add_argument("--only-variant", choices=("p2_main", "stage2"), default=None)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output", type=Path)

    parser.add_argument("--internal-worker", choices=("direct", "cold-restore", "cold-recover", "multiscale"))
    parser.add_argument("--mode", choices=("multiscale", "envelope"), default="multiscale")
    parser.add_argument("--variant", choices=("p2_main", "stage2"))
    parser.add_argument("--backend-root", type=Path)
    parser.add_argument("--storage", type=Path)
    parser.add_argument("--checkpoint-id")
    parser.add_argument("--session-id")
    parser.add_argument("--generation")
    parser.add_argument("--scale-rows", type=int, default=2000)
    parser.add_argument("--worker-output", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.internal_worker == "direct":
        return _worker_direct_trial(args)
    if args.internal_worker == "cold-restore":
        return _worker_cold_restore(args)
    if args.internal_worker == "cold-recover":
        return _worker_cold_recover(args)
    if args.internal_worker == "multiscale":
        return _worker_multiscale_and_envelope(args)

    if args.catalog is None or args.work_dir is None or args.p2_worktree is None:
        raise SystemExit("--catalog, --work-dir, and --p2-worktree are required")
    if args.phase in ("all", "finalize") and args.output is None:
        raise SystemExit("--output is required when --phase is all or finalize")

    report = run_a05(
        args.catalog.resolve(),
        args.work_dir.resolve(),
        args.p2_worktree.resolve(),
        args.replay_id,
        args.trials,
        phase=args.phase,
        only_trial=args.only_trial,
        only_variant=args.only_variant,
        resume=args.resume,
    )
    if report is None:
        print(
            json.dumps(
                {
                    "area": "CP3-S2-A05",
                    "phase_completed": args.phase,
                    "only_trial": args.only_trial,
                    "only_variant": args.only_variant,
                    "work_dir": str(args.work_dir.resolve()),
                },
                ensure_ascii=False,
            )
        )
        return 0
    assert args.output is not None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "CP3-S2-A05",
                "all_passed": report["all_passed"],
                "summary_medians": report["summary_medians"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
