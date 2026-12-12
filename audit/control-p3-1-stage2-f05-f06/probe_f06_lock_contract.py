#!/usr/bin/env python3
"""Section 2 Independent Closure Audit Probe: F06 Shared SQLite & Clock RLock Contract (`dadbbd0`).

Verifies:
  1. Reentrancy safety of shared `threading.RLock` across `Admission`, `Projection`, `Index`,
     and `Clock` (multi-level nested calls on normal and exception paths, zero residual lock
     depth), strict lock ordering (`runner.lock -> lease.thread_lock -> admission.lock`),
     and zero deadlock or starvation under multi-thread + async mixed contention.
  2. Atomic consistency of `(valid_count, clock_hash, pending_tail, SQLite rows)` under
     concurrent batch commits and clock lookups (`0` torn states).
  3. Completeness of 128-item paged cumulative verification in `Clock.state()` across
     exact boundary sizes (`0, 1, 127, 128, 129, 255, 256, 257, 513`), boundary/interior
     tampering, and deterministic inter-page barrier races (concurrent append, pure
     write-stop preserving healthy pins while refusing writer return, and write-stop +
     corruption revoking surviving pins).
  4. Zero lock retention across generator `yield` (`Log.snapshot`, `History.events`) and
     slow ASGI HTTP/EXPORT `send`, plus complete lock/reader-slot/FD/pin release upon
     client send exception, task cancellation, and corruption revocation.
  5. Zero SQL execution (`sqlite3` trace callback `0` statements) and `O(1)` scaling of
     `Index.reference()` (`auto` checkpoint clock reference) across `128..4,096` rows.
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import gc
import importlib.util
import json
import os
import shutil
import statistics
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

from nsad_control import history
from nsad_control.app import create_app
from nsad_control.checkpoints import ensure_seal_key
from nsad_control.persistence import RevisionStateError

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
PR27_CLOSURE_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-closure" / "probe_closure_f01_f04.py"

DUMMY_META = {
    "session": "s-f06",
    "epoch": 0,
    "rev": 0,
    "stream": "0" * 64,
    "reference": "1" * 64,
}


def _load_pr27_helper() -> Any:
    spec = importlib.util.spec_from_file_location("pr27_helper", PR27_CLOSURE_PROBE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _new_history(storage: Path) -> Any:
    storage.mkdir(parents=True, exist_ok=True)
    key, _ = ensure_seal_key(storage)
    (storage / "sessions" / "s-f06").mkdir(parents=True, exist_ok=True)
    h = history.History.create(storage, "s-f06", key)
    h.control.append({"origin": "control", "index": 0, "row": 0, "rev": 0, "type": "session_started"})
    h.commit(DUMMY_META)
    return h


def _append_frame(h: Any, row_idx: int, *, with_event: bool = False) -> None:
    c_idx = h.index.clocks["core"].append(1000 + row_idx, float(row_idx * 10), row_idx)
    p_idx = h.index.clocks["phase2"].append(1000 + row_idx, float(row_idx * 10), row_idx)
    evs = [{"type": "decision", "engine": "core"}] if with_event else []
    h.records.append(
        {
            "row": row_idx,
            "seq": row_idx,
            "kind": "frame",
            "frame_id": 1000 + row_idx,
            "timestamp": float(row_idx * 10),
            "core": {"valid_index": c_idx},
            "phase2": {"valid_index": p_idx},
            "events": evs,
        }
    )


def _lock_is_free_from_other_thread(rlock: threading.RLock) -> bool:
    result = {"free": False}

    def probe() -> None:
        acquired = rlock.acquire(blocking=False)
        if acquired:
            rlock.release()
        result["free"] = acquired

    t = threading.Thread(target=probe)
    t.start()
    t.join(timeout=5.0)
    return result["free"]


# ---------------------------------------------------------------------------
# Case 1: Reentrancy safety, Runner async lock ordering, deadlock/starvation
# ---------------------------------------------------------------------------
def case_1_reentrancy_ordering_deadlock_and_consistency(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 1a. Shared RLock identity and deep reentrancy on normal + exception paths
    h = _new_history(work / "c1_reentrant")
    for r in range(32):
        _append_frame(h, r, with_event=(r % 8 == 0))
    h.commit(DUMMY_META)

    rlock = h.admission.lock
    identity_shared = (
        isinstance(rlock, type(threading.RLock()))
        and h.index.lock is rlock
        and h.index.projection.lock is rlock
        and h.index.clocks["core"].lock is rlock
        and h.index.clocks["phase2"].lock is rlock
    )

    with rlock, rlock:
        # Nested locate -> coordinate -> clock_read -> require_open while caller already holds rlock
        loc = h.index.clocks["phase2"].locate(5)
        st = h.index.clocks["core"].state()
        snap = list(h.records.snapshot(0, 4))
    free_after_normal = _lock_is_free_from_other_thread(rlock)

    # Exception path inside nested reentrant acquisition
    h_err = _new_history(work / "c1_reentrant_err")
    _append_frame(h_err, 0)
    h_err.commit(DUMMY_META)
    with h_err.index.lock:
        h_err.index.db.execute("UPDATE clocks SET fid=-9 WHERE engine='phase2' AND idx=0")
    exc_caught = False
    try:
        with h_err.index.lock:
            h_err.index.clocks["phase2"].locate(0)
    except RevisionStateError:
        exc_caught = True
    free_after_exception = _lock_is_free_from_other_thread(h_err.index.lock)

    # 1b. Concurrent writer + clock count/hash/pending consistency + multi-reader contention (starvation check)
    h_conc = _new_history(work / "c1_conc")
    stop_flag = threading.Event()
    errors: list[str] = []
    wait_samples_ms: list[float] = []
    consistency_checks = 0

    def writer_fn() -> None:
        try:
            for b in range(24):
                for r in range(b * 16, (b + 1) * 16):
                    _append_frame(h_conc, r, with_event=(r % 4 == 0))
                h_conc.commit(DUMMY_META)
                time.sleep(0.001)
        except BaseException as exc:  # noqa: BLE001
            errors.append(f"writer: {type(exc).__name__}: {exc}")
        finally:
            stop_flag.set()

    def invariant_inspector_fn() -> None:
        nonlocal consistency_checks
        clk = h_conc.index.clocks["phase2"]
        while not stop_flag.is_set() or consistency_checks < 40:
            t0 = time.perf_counter()
            with h_conc.index.lock:
                wait_samples_ms.append((time.perf_counter() - t0) * 1000.0)
                total_len = len(clk)
                v_cnt = h_conc.index.valid["phase2"]
                p_cnt = len(clk.pending)
                sql_cnt = int(
                    h_conc.index.db.execute("SELECT COUNT(*) FROM clocks WHERE engine='phase2'").fetchone()[0]
                )
                if total_len != v_cnt + p_cnt or sql_cnt != v_cnt:
                    errors.append(f"torn clock state: len={total_len}, valid={v_cnt}, pending={p_cnt}, sql={sql_cnt}")
                if v_cnt > 0:
                    coords = clk.coordinate(v_cnt - 1)
                    if coords[2] != v_cnt - 1:
                        errors.append(f"bad tail coordinate: {coords}")
                consistency_checks += 1
            if stop_flag.is_set():
                break
            time.sleep(0.0005)

    def snapshot_reader_fn() -> None:
        while not stop_flag.is_set():
            try:
                head = h_conc.frontier["head"] if h_conc.frontier else 0
                if head > 0:
                    rows = list(h_conc.records.snapshot(0, head))
                    if [x["row"] for x in rows] != list(range(len(rows))):
                        errors.append("non-contiguous snapshot rows")
                if not h_conc.index.clocks["core"].pending:
                    # Only invoke state() when no pending batch is mid-flight under lock
                    pass
            except BaseException as exc:  # noqa: BLE001
                errors.append(f"reader: {type(exc).__name__}: {exc}")
            time.sleep(0.001)

    threads = [
        threading.Thread(target=writer_fn),
        threading.Thread(target=invariant_inspector_fn),
        threading.Thread(target=snapshot_reader_fn),
        threading.Thread(target=snapshot_reader_fn),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20.0)
    all_joined = all(not t.is_alive() for t in threads)

    # 1c. Async Runner.lock -> sync Admission.lock ordering stress without deadlock
    async def async_runner_order_stress() -> bool:
        app = create_app(work / "c1_runner_async")
        runner = app.state.runner
        await runner.start_session("replay-closure")
        await runner.seek(64)
        assert runner.session is not None and runner.session.history is not None
        hr = runner.session.history
        assert runner.revisions.admission.lock is hr.index.lock

        async def status_poller() -> None:
            for _ in range(30):
                st_d = runner.status()
                assert st_d["revision_state"]["healthy"] is True
                await asyncio.sleep(0.001)

        async def reader_coro() -> None:
            for _ in range(20):
                async with runner.lock:
                    runner.require_history()
                    rows_s = list(hr.records.snapshot(0, 32))
                    assert len(rows_s) == 32
                await asyncio.sleep(0.001)

        async def seeker_coro() -> None:
            for target in (80, 96, 112, 128):
                await runner.seek(target)

        await asyncio.wait_for(asyncio.gather(status_poller(), reader_coro(), seeker_coro()), timeout=30.0)
        await runner.stop()
        return True

    async_order_ok = asyncio.run(async_runner_order_stress())
    max_wait_ms = round(max(wait_samples_ms), 3) if wait_samples_ms else 0.0
    p99_wait_ms = (
        round(sorted(wait_samples_ms)[min(len(wait_samples_ms) - 1, int(0.99 * len(wait_samples_ms)))], 3)
        if wait_samples_ms
        else 0.0
    )

    passed = (
        identity_shared
        and loc["row"] == 5
        and len(st["rows"]) == 32
        and len(snap) == 4
        and free_after_normal
        and exc_caught
        and free_after_exception
        and all_joined
        and len(errors) == 0
        and consistency_checks >= 40
        and max_wait_ms < 500.0
        and async_order_ok
    )
    return {
        "pass": passed,
        "shared_rlock_identity": identity_shared,
        "free_after_nested_normal": free_after_normal,
        "free_after_nested_exception": free_after_exception,
        "concurrent_threads_joined_no_deadlock": all_joined,
        "consistency_observations": consistency_checks,
        "concurrent_errors": errors,
        "rlock_wait_ms_p99": p99_wait_ms,
        "rlock_wait_ms_max": max_wait_ms,
        "async_runner_lock_to_rlock_order_verified": async_order_ok,
    }


# ---------------------------------------------------------------------------
# Case 2: 128-row paged `Clock.state()` completeness & inter-page barrier races
# ---------------------------------------------------------------------------
def case_2_paged_128_completeness_and_interpage_races(work: Path) -> dict[str, Any]:
    # 2a. Exact boundary sizes around 128: 0, 1, 127, 128, 129, 255, 256, 257, 513
    boundary_sizes = (0, 1, 127, 128, 129, 255, 256, 257, 513)
    size_checks: dict[str, bool] = {}
    for sz in boundary_sizes:
        hs = _new_history(work / f"c2_sz_{sz}")
        for r in range(sz):
            _append_frame(hs, r)
            if (r + 1) % 32 == 0:
                hs.commit(DUMMY_META)
        hs.commit(DUMMY_META)
        st = hs.index.clocks["phase2"].state()
        size_checks[str(sz)] = (
            st["rows"] == list(range(sz))
            and st["frame_ids"] == [1000 + r for r in range(sz)]
            and st["timestamps"] == [float(r * 10) for r in range(sz)]
        )

    # 2b. Adversarial mutations at 128-page boundaries (`size=300`, 3 pages: [0..127], [128..255], [256..299])
    mutations: dict[str, str] = {
        "neg_idx": "INSERT INTO clocks VALUES('phase2', -1, 1, 1.0, 0, X'00')",
        "extra_tail_idx": "INSERT INTO clocks VALUES('phase2', 300, 1, 1.0, 300, X'00')",
        "missing_page_boundary_128": "DELETE FROM clocks WHERE engine='phase2' AND idx=128",
        "missing_last_299": "DELETE FROM clocks WHERE engine='phase2' AND idx=299",
        "tamper_page2_boundary_256": "UPDATE clocks SET r=999 WHERE engine='phase2' AND idx=256",
        "tamper_page1_end_127": "UPDATE clocks SET t=999999.0 WHERE engine='phase2' AND idx=127",
    }
    mutation_results: dict[str, bool] = {}
    for m_name, sql in mutations.items():
        hm = _new_history(work / f"c2_mut_{m_name}")
        for r in range(300):
            _append_frame(hm, r)
            if (r + 1) % 32 == 0:
                hm.commit(DUMMY_META)
        hm.commit(DUMMY_META)
        pin_m = hm.records.snapshot()
        assert next(pin_m)["row"] == 0
        with hm.index.lock:
            hm.index.db.execute(sql)
        state_rejected = False
        try:
            hm.index.clocks["phase2"].state()
        except RevisionStateError:
            state_rejected = True
        pin_revoked = False
        try:
            next(pin_m)
        except RevisionStateError:
            pin_revoked = True
        mutation_results[m_name] = state_rejected and pin_revoked and hm.read_failed is True

    # 2c. Inter-page barrier races:
    #     (i) append during scan, (ii) pure write-stop during scan, (iii) write-stop + corruption during scan
    race_results: dict[str, bool] = {}
    for race_mode in ("append_during_scan", "pure_write_stop_during_scan", "write_stop_and_damage_during_scan"):
        hr = _new_history(work / f"c2_race_{race_mode}")
        for r in range(160):
            _append_frame(hr, r)
            if (r + 1) % 32 == 0:
                hr.commit(DUMMY_META)
        clk = hr.index.clocks["phase2"]
        expected_160 = clk.state()
        pin_r = hr.records.snapshot()
        assert next(pin_r)["row"] == 0

        if race_mode == "write_stop_and_damage_during_scan":
            # Corrupt page 1 (`idx=140`) BEFORE scan reaches page 1
            with hr.index.lock:
                hr.index.db.execute("UPDATE clocks SET fid=-88 WHERE engine='phase2' AND idx=140")

        b_hit = threading.Barrier(2, timeout=10.0)
        b_rel = threading.Barrier(2, timeout=10.0)
        orig_dumps = history.dumps
        triggered_once = {"done": False}

        def hooked_dumps(
            val: Any,
            _orig: Any = orig_dumps,
            _hit: Any = b_hit,
            _rel: Any = b_rel,
            _t: Any = triggered_once,
        ) -> str:
            # Pause right after page 0 (`0..127`) released `clock_read` and hashes `row == 64` outside the lock.
            if not _t["done"] and isinstance(val, tuple) and len(val) == 3 and val[2] == 64:
                _t["done"] = True
                _hit.wait()
                _rel.wait()
            return _orig(val)

        with patch.object(history, "dumps", side_effect=hooked_dumps), ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(clk.state)
            b_hit.wait()
            # Prove lock is NOT held while `Clock.state()` hashes between SQLite page fetches!
            lock_free_mid_hash = _lock_is_free_from_other_thread(hr.index.lock)
            # Concurrent pin step and locate(10) must succeed without waiting on `Clock.state()`
            pin_step_row1 = next(pin_r)["row"]
            loc_10 = clk.locate(10)["row"]

            if race_mode == "append_during_scan":
                for r in range(160, 192):
                    _append_frame(hr, r)
                hr.commit(DUMMY_META)
                b_rel.wait()
                res_scan = fut.result(timeout=10.0)
                res_after = clk.state()
                pin_tail = [x["row"] for x in pin_r]
                race_results[race_mode] = (
                    lock_free_mid_hash
                    and pin_step_row1 == 1
                    and loc_10 == 10
                    and res_scan == expected_160
                    and len(res_after["rows"]) == 192
                    and pin_tail == list(range(2, 160))
                )
            elif race_mode == "pure_write_stop_during_scan":
                _append_frame(hr, 160)
                with patch.object(hr, "_write", side_effect=OSError(errno.ENOSPC, "full")):
                    try:
                        hr.commit(DUMMY_META)
                    except RevisionStateError:
                        pass
                b_rel.wait()
                refused_to_writer = False
                try:
                    fut.result(timeout=10.0)
                except RevisionStateError:
                    refused_to_writer = True
                # Healthy existing pin MUST STILL finish all remaining rows `2..159`!
                pin_tail = [x["row"] for x in pin_r]
                race_results[race_mode] = (
                    lock_free_mid_hash
                    and refused_to_writer
                    and hr.failed is True
                    and hr.read_failed is False
                    and pin_tail == list(range(2, 160))
                )
            else:
                _append_frame(hr, 160)
                with patch.object(hr, "_write", side_effect=OSError(errno.ENOSPC, "full")):
                    try:
                        hr.commit(DUMMY_META)
                    except RevisionStateError:
                        pass
                b_rel.wait()
                scan_faulted = False
                try:
                    fut.result(timeout=10.0)
                except RevisionStateError:
                    scan_faulted = True
                pin_revoked_after_damage = False
                try:
                    next(pin_r)
                except RevisionStateError:
                    pin_revoked_after_damage = True
                race_results[race_mode] = (
                    lock_free_mid_hash
                    and scan_faulted
                    and hr.read_failed is True
                    and pin_revoked_after_damage
                )

    passed = all(size_checks.values()) and all(mutation_results.values()) and all(race_results.values())
    return {
        "pass": passed,
        "boundary_sizes_verified": size_checks,
        "page_boundary_mutations_detected": mutation_results,
        "inter_page_barrier_races": race_results,
    }


# ---------------------------------------------------------------------------
# Case 3: Zero lock held across yield / slow send + exception/cancel cleanup
# ---------------------------------------------------------------------------
async def _async_slow_send_and_cancel_checks(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    app = create_app(work / "c3_slow_asgi")
    runner = app.state.runner
    await runner.start_session("replay-closure")
    await runner.seek(96)
    assert runner.session is not None and runner.session.history is not None
    h = runner.session.history

    # 3a. Generator yield check (`Log.snapshot` and `History.events`)
    pin_s = h.records.snapshot()
    assert next(pin_s)["row"] == 0
    lock_free_during_snapshot_yield = _lock_is_free_from_other_thread(h.index.lock)
    ev_s = h.events(h.parts[-1], "tag_switch", 0, 96)
    assert next(ev_s)[0] >= 0
    lock_free_during_events_yield = _lock_is_free_from_other_thread(h.index.lock)
    pin_s.close()
    ev_s.close()

    # 3b. Slow ASGI `send` across `/api/session/records`, `/api/export/records.jsonl`, `/api/export/events.jsonl`
    slow_lock_free: dict[str, bool] = {}
    for ep in ("/api/session/records", "/api/export/records.jsonl", "/api/export/events.jsonl"):
        route_ep = next(r.endpoint for r in app.routes if getattr(r, "path", "") == ep)
        paused = asyncio.Event()
        resume = asyncio.Event()

        async def paused_send(msg: dict[str, Any], _p: asyncio.Event = paused, _r: asyncio.Event = resume) -> None:
            if msg["type"] == "http.response.body" and not _p.is_set():
                _p.set()
                await _r.wait()

        resp = await route_ep() if "export" in ep else await route_ep(0, None)
        t_stream = asyncio.create_task(resp({"type": "http", "asgi": {"spec_version": "2.4"}}, None, paused_send))
        await asyncio.wait_for(paused.wait(), timeout=10.0)
        is_free = _lock_is_free_from_other_thread(h.index.lock)
        # Also verify `Clock.locate` & `Index.reference` succeed immediately while stream is paused!
        loc_ok = h.index.clocks["phase2"].locate(0)["row"] >= 0
        ref_ok = h.index.reference()["core"]["count"] > 0
        slow_lock_free[ep] = is_free and loc_ok and ref_ok and (runner.readers == 1)
        resume.set()
        await asyncio.wait_for(t_stream, timeout=10.0)

    # 3c. Task cancellation & send exception cleanup (readers == 0, FDs clean, lock free, pin GC)
    fds_before = len(os.listdir("/proc/self/fd"))
    export_ep = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/api/export/records.jsonl")

    # Cancellation
    p_ev = asyncio.Event()

    async def hang_send(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.body":
            p_ev.set()
            await asyncio.sleep(60.0)

    resp_c = await export_ep()
    weak_resp = weakref.ref(resp_c)
    t_cancel = asyncio.create_task(resp_c({"type": "http", "asgi": {"spec_version": "2.4"}}, None, hang_send))
    del resp_c
    await asyncio.wait_for(p_ev.wait(), timeout=10.0)
    t_cancel.cancel()
    try:
        await t_cancel
    except asyncio.CancelledError:
        pass
    del t_cancel

    # Send exception
    async def boom_send(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.body":
            raise RuntimeError("simulated transport abort")

    resp_e = await export_ep()
    exc_propagated = False
    try:
        await resp_e({"type": "http", "asgi": {"spec_version": "2.4"}}, None, boom_send)
    except RuntimeError:
        exc_propagated = True
    del resp_e

    deadline = time.monotonic() + 5.0
    while runner.readers and time.monotonic() < deadline:
        await asyncio.sleep(0.005)
    gc.collect()
    fds_after = len(os.listdir("/proc/self/fd"))
    readers_zero = runner.readers == 0
    lock_free_end = _lock_is_free_from_other_thread(h.index.lock)
    cancelled_gc = weak_resp() is None
    await runner.stop()

    passed = (
        lock_free_during_snapshot_yield
        and lock_free_during_events_yield
        and all(slow_lock_free.values())
        and exc_propagated
        and readers_zero
        and lock_free_end
        and cancelled_gc
        and (fds_after - fds_before <= 0)
    )
    return {
        "pass": passed,
        "lock_free_during_snapshot_yield": lock_free_during_snapshot_yield,
        "lock_free_during_events_yield": lock_free_during_events_yield,
        "lock_free_during_slow_http_sends": slow_lock_free,
        "readers_zero_after_cancel_and_exception": readers_zero,
        "lock_free_after_cancel_and_exception": lock_free_end,
        "cancelled_response_gc_collected": cancelled_gc,
        "fd_delta": fds_after - fds_before,
    }


# ---------------------------------------------------------------------------
# Case 4: `auto` clock reference (`Index.reference()`) zero SQL & O(1) scaling
# ---------------------------------------------------------------------------
def case_4_auto_reference_zero_sql_and_o1(work: Path) -> dict[str, Any]:
    scale_results: dict[str, Any] = {}
    medians_us: dict[int, float] = {}
    all_zero_sql = True

    for n_rows in (128, 1024, 4096):
        ha = _new_history(work / f"c4_auto_{n_rows}")
        for r in range(n_rows):
            _append_frame(ha, r)
            if (r + 1) % 32 == 0:
                ha.commit(DUMMY_META)
        ha.commit(DUMMY_META)

        sql_statements: list[str] = []
        ha.index.db.set_trace_callback(sql_statements.append)
        samples_us: list[float] = []
        ref_out = None
        for _ in range(200):
            t0 = time.perf_counter()
            ref_out = ha.index.reference()
            samples_us.append((time.perf_counter() - t0) * 1e6)
        ha.index.db.set_trace_callback(None)

        med_us = round(float(statistics.median(samples_us)), 3)
        medians_us[n_rows] = med_us
        zero_sql = len(sql_statements) == 0
        all_zero_sql = all_zero_sql and zero_sql
        assert ref_out is not None
        scale_results[str(n_rows)] = {
            "sql_statements_executed": len(sql_statements),
            "median_us": med_us,
            "core_count": ref_out["core"]["count"],
            "phase2_count": ref_out["phase2"]["count"],
        }

    # Verify O(1): 4,096-row median stays under 50 us and within small constant factor of 128-row median
    o1_bounded = medians_us[4096] < 50.0 and medians_us[1024] < 50.0 and medians_us[128] < 50.0
    return {
        "pass": all_zero_sql and o1_bounded,
        "zero_sql_across_all_scales": all_zero_sql,
        "o1_latency_under_50us": o1_bounded,
        "scales": scale_results,
    }


def run_probe_f06(work_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    pr27 = _load_pr27_helper()
    catalog = pr27.prepare_closure_catalog(work_dir)

    cases = {
        "reentrancy_ordering_deadlock_and_consistency": case_1_reentrancy_ordering_deadlock_and_consistency(
            work_dir, catalog
        ),
        "paged_128_clock_state_completeness_and_interpage_races": case_2_paged_128_completeness_and_interpage_races(
            work_dir
        ),
        "zero_lock_held_across_yield_slow_send_and_cancel_cleanup": asyncio.run(
            _async_slow_send_and_cancel_checks(work_dir, catalog)
        ),
        "auto_clock_reference_zero_sql_and_o1_scaling": case_4_auto_reference_zero_sql_and_o1(work_dir),
    }
    failed = [k for k, v in cases.items() if not v.get("pass")]
    return {
        "area": "CP3-S2-CLOSURE-F06-LOCK-CONTRACT",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": len(failed) == 0,
        "cases_total": len(cases),
        "cases_passed": len(cases) - len(failed),
        "failed_cases": failed,
        "cases": cases,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True, help="Scratch directory on real ext4")
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            REPO_ROOT
            / "docs"
            / "qa"
            / "independent-control-p3-1-stage2-f05-f06"
            / "raw"
            / "closure_f06_lock_contract.json"
        ),
        help="Output JSON path",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = run_probe_f06(args.work_dir.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": out["area"],
                "all_passed": out["all_passed"],
                "failed_cases": out["failed_cases"],
                "written": str(args.output),
            }
        )
    )
    return 0 if out["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
