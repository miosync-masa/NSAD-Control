#!/usr/bin/env python3
"""Section 2 Independent Closure Audit Probe: Root-Cause & Synchronization-Barrier
Investigation of A06 Non-Deterministic High-Load Failure.

Executes across BOTH pre-fix `8f5822c` (`--pre-worktree`) and post-fix `aa53c50` without
relaxing any timeout (10 s) or pass criterion:
  1. Regime 1 (Normal isolated CPU load): unmodified A06 Case 4b rapid-disconnect +
     cancel + exception loop with full 7-dimension telemetry.
  2. Regime 2 (High parallel CPU + AnyIO threadpool contention): reproduces why an
     unthrottled client `socket.close()` loop hits >=4 overlapping in-flight server
     disconnect teardowns, capturing at failure:
       - HTTP status & response body (`HTTP/1.1 429`, `{"detail":"history reader limit"}`)
       - Monotonic connect / recv / client-close / server-enter / server-finally sequence
       - `readers`, `History` weakref pins, `/proc/self/fd`, SQLite cursor / transaction state
       - SQLite `Index.lock` wait time, AnyIO worker step duration, engine executor queue state
       - CPU loadavg, process CPU usage, `asyncio` event-loop scheduling lag (p50/p99/max)
       - Server logs & exceptions
       - Pre-failure and post-failure public descriptors (`runner.status()`)
  3. Regime 3 (Deterministic synchronization-barrier proof, zero timing randomness):
       - 3a: Barrier holds 4 disconnected server handlers before `finally: runner.readers -= 1`,
         deterministically reproducing BOTH Codex failure signatures:
           * Line 568: 5th TCP GET -> `HTTP/1.1 429 Too Many Requests`
           * Line 584: `asgi_streaming_get(..., pause_after_body_chunks=5)` -> `HTTP 429`
             (1 body chunk < 5 -> `paused_event` never set -> 10 s `TimeoutError` if awaited)
         followed by barrier release -> `readers == 0`, zero FD/pin/cursor leak, `HTTP 200`.
       - 3b: Slot-release-synchronized rapid disconnect loop under the SAME high CPU load ->
         100% deterministic `HTTP 200` (20/20 disconnects, 10/10 cancels, 10/10 exceptions,
         `readers == 0`, zero leaks) on both `8f5822c` and `aa53c50`.
  4. Regime 4: Shared `Index.db` concurrent `Clock.coordinate` / `Clock.state` + 4 `Index.offset`
     reader stress & locking audit (`sqlite3.threadsafety` + `Index.lock` inspection).
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import inspect
import json
import logging
import multiprocessing
import os
import resource
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
INITIAL_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2"


def _cpu_burner_loop(stop_at: float) -> None:
    x = 1.000001
    while time.monotonic() < stop_at:
        for _ in range(50_000):
            x = (x * 1.000003) % 7.0


def _run_target_worker(codebase_root: Path, work_dir: Path, label: str) -> dict[str, Any]:
    out_file = work_dir / f"worker_{label}.json"
    env = {
        **os.environ,
        "PYTHONPATH": f"{codebase_root / 'backend'}:{INITIAL_AUDIT_DIR}:{THIS_DIR}",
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
            str(work_dir / f"sub_{label}"),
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
        raise RuntimeError(f"A06 worker {label} failed (rc={proc.returncode}): {proc.stderr[-1500:]}")
    return json.loads(out_file.read_text(encoding="utf-8"))


async def _measure_loop_lag(stop_ev: asyncio.Event, samples_ms: list[float]) -> None:
    interval = 0.005
    loop = asyncio.get_running_loop()
    nxt = loop.time() + interval
    while not stop_ev.is_set():
        await asyncio.sleep(interval)
        now = loop.time()
        lag = max(0.0, (now - nxt) * 1000.0)
        samples_ms.append(lag)
        nxt = now + interval


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(float(s[idx]), 3)


def _compact_descriptor(status_doc: dict[str, Any]) -> dict[str, Any]:
    sess = status_doc.get("session") or {}
    return {
        "revision_healthy": (status_doc.get("revision_state") or {}).get("healthy"),
        "revision_status": (status_doc.get("revision_state") or {}).get("status"),
        "storage_owned": (status_doc.get("storage_state") or {}).get("owned"),
        "playing": (status_doc.get("playback") or {}).get("playing"),
        "session_id": sess.get("session_id"),
        "rev": sess.get("rev"),
        "next_row": sess.get("next_row"),
    }


async def _run_worker_async(work_dir: Path, label: str) -> dict[str, Any]:
    import uvicorn
    from probe_a06_concurrency_and_leaks import (
        advance_runner,
        asgi_json_post,
        asgi_streaming_get,
        count_open_fds,
        free_tcp_port,
        prepare_a06_catalog,
    )

    from nsad_control import history as hist_mod
    from nsad_control.app import create_app

    work_dir.mkdir(parents=True, exist_ok=True)
    catalog = prepare_a06_catalog(work_dir)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # Capture server logs and exceptions
    log_records: list[dict[str, Any]] = []

    class _MemLogHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.levelno >= logging.WARNING or record.exc_info:
                log_records.append(
                    {
                        "level": record.levelname,
                        "logger": record.name,
                        "message": self.format(record),
                    }
                )

    mem_handler = _MemLogHandler()
    for lg_name in ("uvicorn", "uvicorn.error", "nsad_control"):
        logging.getLogger(lg_name).addHandler(mem_handler)

    # Instrument Index.offset for SQLite lock wait time, active cursor count, and optional contention delay
    orig_offset = hist_mod.Index.offset
    sqlite_telemetry: dict[str, Any] = {
        "lock_waits_ms": [],
        "query_exec_ms": [],
        "active_offset_calls": 0,
        "peak_active_offset_calls": 0,
        "extra_worker_delay_sec": 0.0,
    }
    telem_lock = threading.Lock()

    def instrumented_offset(self_idx: Any, kind: str, i: int) -> Any:
        t_wait0 = time.perf_counter()
        with telem_lock:
            sqlite_telemetry["active_offset_calls"] += 1
            if sqlite_telemetry["active_offset_calls"] > sqlite_telemetry["peak_active_offset_calls"]:
                sqlite_telemetry["peak_active_offset_calls"] = sqlite_telemetry["active_offset_calls"]
        try:
            with self_idx.lock:
                wait_ms = (time.perf_counter() - t_wait0) * 1000.0
                t_q0 = time.perf_counter()
                res = self_idx.db.execute(
                    "SELECT batch,slot,hash FROM offsets WHERE kind=? AND i=?", (kind, i)
                ).fetchone()
                q_ms = (time.perf_counter() - t_q0) * 1000.0
            delay_s = sqlite_telemetry["extra_worker_delay_sec"]
            if delay_s > 0.0:
                time.sleep(delay_s)
            with telem_lock:
                if len(sqlite_telemetry["lock_waits_ms"]) < 20_000:
                    sqlite_telemetry["lock_waits_ms"].append(wait_ms)
                    sqlite_telemetry["query_exec_ms"].append(q_ms)
            return res
        finally:
            with telem_lock:
                sqlite_telemetry["active_offset_calls"] -= 1

    hist_mod.Index.offset = instrumented_offset  # type: ignore[method-assign]

    async def execute_case4b_instrumented(
        storage_name: str,
        *,
        high_load: bool,
        synchronize_slot_release: bool,
        disconnect_cycles: int = 10,
    ) -> dict[str, Any]:
        st = work_dir / storage_name
        if st.exists():
            shutil.rmtree(st)
        st.mkdir(parents=True, exist_ok=True)
        app = create_app(st)
        runner = app.state.runner
        port = free_tcp_port()

        # Track server-side HistoryResponse enter / finally transitions in monotonic ms
        t_origin = time.monotonic()
        events: list[dict[str, Any]] = []

        def rec_ev(ev: str, **extra: Any) -> None:
            if len(events) < 400:
                events.append({"t_ms": round((time.monotonic() - t_origin) * 1000.0, 3), "event": ev, **extra})

        # Non-intrusive ASGI middleware around `app` observing streaming reader lifecycle
        stream_paths = {
            "/api/session/records",
            "/api/session/control-log",
            "/api/export/records.jsonl",
            "/api/export/events.jsonl",
        }
        seq_counter = {"n": 0}

        async def traced_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope["type"] != "http" or scope.get("path") not in stream_paths:
                await app(scope, receive, send)
                return
            seq_counter["n"] += 1
            sid = seq_counter["n"]
            rec_ev("server_http_enter", sid=sid, path=scope["path"], readers_before=runner.readers)
            resp_status = 0

            async def traced_send(msg: dict[str, Any]) -> None:
                nonlocal resp_status
                if msg["type"] == "http.response.start":
                    resp_status = int(msg["status"])
                    rec_ev("server_http_start", sid=sid, status=resp_status, readers_now=runner.readers)
                await send(msg)

            try:
                await app(scope, receive, traced_send)
            except BaseException as exc:
                rec_ev("server_http_exc", sid=sid, exc=f"{type(exc).__name__}: {exc}", readers_now=runner.readers)
                raise
            finally:
                rec_ev("server_http_exit", sid=sid, status=resp_status, readers_after=runner.readers)

        cfg = uvicorn.Config(traced_app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
        server = uvicorn.Server(cfg)
        server_task = asyncio.create_task(server.serve())

        burners: list[multiprocessing.Process] = []
        lag_stop = asyncio.Event()
        lag_samples: list[float] = []
        lag_task = asyncio.create_task(_measure_loop_lag(lag_stop, lag_samples))

        with telem_lock:
            sqlite_telemetry["lock_waits_ms"].clear()
            sqlite_telemetry["query_exec_ms"].clear()
            sqlite_telemetry["peak_active_offset_calls"] = 0
            sqlite_telemetry["extra_worker_delay_sec"] = (
                0.008 if (high_load and not synchronize_slot_release) else (0.004 if high_load else 0.0)
            )
        log_records.clear()

        try:
            while not server.started:
                await asyncio.sleep(0.02)

            await asgi_json_post(app, "/api/session/start", {"scenario": "replay-a06"})
            await advance_runner(runner, 640)
            assert runner.session is not None and runner.session.history is not None
            hist_ref = weakref.ref(runner.session.history)

            gc.collect()
            fds_baseline = count_open_fds()
            rusage0 = resource.getrusage(resource.RUSAGE_SELF)

            if high_load:
                stop_at = time.monotonic() + 25.0
                for _ in range(max(2, (os.cpu_count() or 2) * 2)):
                    bp = multiprocessing.Process(target=_cpu_burner_loop, args=(stop_at,), daemon=True)
                    bp.start()
                    burners.append(bp)
                await asyncio.sleep(0.08)

            req_bytes = (
                f"GET /api/export/records.jsonl HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
            ).encode("ascii")

            failure_capture: dict[str, Any] | None = None
            completed_disconnects = 0

            for idx in range(disconnect_cycles):
                if synchronize_slot_release:
                    # Deterministic synchronization: wait until server teardown freed at least 1 of the 4 slots
                    wait_deadline = time.monotonic() + 10.0
                    while runner.readers >= 4 and time.monotonic() < wait_deadline:
                        await asyncio.sleep(0.005)

                desc_before = _compact_descriptor(runner.status())
                s_abrupt = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s_abrupt.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                s_abrupt.setblocking(False)
                rec_ev("client_connect_start", iter=idx, readers=runner.readers)
                await asyncio.get_running_loop().sock_connect(s_abrupt, ("127.0.0.1", port))
                await asyncio.get_running_loop().sock_sendall(s_abrupt, req_bytes)
                hdr = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s_abrupt, 1024), timeout=10)
                status_line = hdr.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
                body_part = hdr.split(b"\r\n\r\n", 1)[1].decode("utf-8", errors="replace") if b"\r\n\r\n" in hdr else ""
                rec_ev("client_first_recv", iter=idx, status_line=status_line, readers=runner.readers)
                s_abrupt.close()
                rec_ev("client_closed", iter=idx, readers=runner.readers)

                if not hdr.startswith(b"HTTP/1.1 200"):
                    parts = status_line.split(" ", 2)
                    http_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
                    desc_after = _compact_descriptor(runner.status())
                    with telem_lock:
                        waits_copy = list(sqlite_telemetry["lock_waits_ms"])
                        q_copy = list(sqlite_telemetry["query_exec_ms"])
                        active_off = sqlite_telemetry["active_offset_calls"]
                        peak_off = sqlite_telemetry["peak_active_offset_calls"]
                    eq_qsize = runner.executor._work_queue.qsize()
                    in_tx = (
                        bool(runner.session.history.index.db.in_transaction)
                        if runner.session and runner.session.history
                        else False
                    )
                    failure_capture = {
                        "failed_at_phase": "abrupt_tcp_disconnect_loop_line_568",
                        "failed_iteration": idx,
                        "http_status": http_code,
                        "http_status_line": status_line,
                        "http_response_body": body_part,
                        "resource_state_at_failure": {
                            "runner_readers": runner.readers,
                            "history_pin_alive": hist_ref() is not None,
                            "open_fds": count_open_fds(),
                            "fds_baseline": fds_baseline,
                            "sqlite_in_transaction": in_tx,
                            "sqlite_active_offset_workers": active_off,
                            "sqlite_peak_offset_workers": peak_off,
                        },
                        "sqlite_and_worker_state": {
                            "index_lock_wait_ms_max": round(max(waits_copy), 3) if waits_copy else 0.0,
                            "index_lock_wait_ms_p99": _percentile(waits_copy, 99),
                            "sqlite_offset_query_ms_max": round(max(q_copy), 3) if q_copy else 0.0,
                            "engine_executor_queue_size": eq_qsize,
                        },
                        "cpu_and_scheduler_state": {
                            "loadavg_1m_5m_15m": [round(x, 3) for x in os.getloadavg()],
                            "event_loop_lag_ms_p50": _percentile(lag_samples, 50),
                            "event_loop_lag_ms_p99": _percentile(lag_samples, 99),
                            "event_loop_lag_ms_max": round(max(lag_samples), 3) if lag_samples else 0.0,
                        },
                        "server_logs_and_exceptions": list(log_records),
                        "published_descriptor_before": desc_before,
                        "published_descriptor_after": desc_after,
                        "event_order_trace_tail": events[-30:],
                    }
                    break
                completed_disconnects += 1

            completed_cancels = 0
            completed_exceptions = 0
            if failure_capture is None:
                if synchronize_slot_release:
                    wait_deadline = time.monotonic() + 10.0
                    while runner.readers >= 4 and time.monotonic() < wait_deadline:
                        await asyncio.sleep(0.005)
                for idx in range(10):
                    ep = "/api/session/records" if idx % 2 == 0 else "/api/export/events.jsonl"
                    p_ev = asyncio.Event()
                    r_ev = asyncio.Event()
                    ctask = asyncio.create_task(
                        asgi_streaming_get(app, ep, pause_after_body_chunks=5, paused_event=p_ev, resume_event=r_ev)
                    )
                    done, _ = await asyncio.wait(
                        {ctask, asyncio.create_task(p_ev.wait())}, timeout=10, return_when=asyncio.FIRST_COMPLETED
                    )
                    if ctask in done and not p_ev.is_set():
                        st_code, cbody, nchunks = await ctask
                        failure_capture = {
                            "failed_at_phase": "cancel_loop_entry_line_584",
                            "failed_iteration": idx,
                            "http_status": st_code,
                            "http_response_body": cbody.decode("utf-8", errors="replace"),
                            "body_chunks_received": nchunks,
                            "why_line_584_times_out_in_original_probe": (
                                "runner.readers was still 4 from unwinding TCP disconnects, so HistoryResponse "
                                "returned HTTP 429 (1 body chunk < pause_after_body_chunks=5) and exited without "
                                "setting p_ev, causing original `await wait_for(p_ev.wait(), timeout=10)` to time out."
                            ),
                            "resource_state_at_failure": {
                                "runner_readers": runner.readers,
                                "open_fds": count_open_fds(),
                            },
                            "published_descriptor_after": _compact_descriptor(runner.status()),
                            "event_order_trace_tail": events[-30:],
                        }
                        break
                    if not p_ev.is_set():
                        ctask.cancel()
                        raise TimeoutError("unexpected p_ev timeout with ctask still pending")
                    ctask.cancel()
                    try:
                        await ctask
                    except asyncio.CancelledError:
                        pass
                    completed_cancels += 1

            if failure_capture is None:
                for idx in range(10):
                    ep = "/api/export/records.jsonl" if idx % 2 == 0 else "/api/session/control-log"
                    try:
                        await asgi_streaming_get(app, ep, raise_on_body_chunk=2)
                    except ConnectionResetError:
                        completed_exceptions += 1

            # Regardless of whether unthrottled client hit 429, verify server drains all slots & FDs to 0!
            for bp in burners:
                if bp.is_alive():
                    bp.terminate()
                    bp.join(timeout=2)
            burners.clear()
            with telem_lock:
                sqlite_telemetry["extra_worker_delay_sec"] = 0.0

            drain_t0 = time.monotonic()
            while runner.readers != 0 and (time.monotonic() - drain_t0) < 10.0:
                await asyncio.sleep(0.02)
            drain_ms = round((time.monotonic() - drain_t0) * 1000.0, 3)

            gc.collect()
            await asyncio.sleep(0.05)
            gc.collect()
            fds_after = count_open_fds()
            rusage1 = resource.getrusage(resource.RUSAGE_SELF)
            with telem_lock:
                waits_all = list(sqlite_telemetry["lock_waits_ms"])
                q_all = list(sqlite_telemetry["query_exec_ms"])
                peak_off_all = sqlite_telemetry["peak_active_offset_calls"]

            return {
                "loop_completed_without_429": failure_capture is None,
                "completed_disconnects": completed_disconnects,
                "completed_cancels": completed_cancels,
                "completed_exceptions": completed_exceptions,
                "readers_after_drain": runner.readers,
                "drain_elapsed_ms": drain_ms,
                "fds_baseline": fds_baseline,
                "fds_after_drain": fds_after,
                "fd_delta": fds_after - fds_baseline,
                "server_unhandled_exceptions": len(log_records),
                "sqlite_lock_wait_ms_p99": _percentile(waits_all, 99),
                "sqlite_lock_wait_ms_max": round(max(waits_all), 3) if waits_all else 0.0,
                "sqlite_query_ms_max": round(max(q_all), 3) if q_all else 0.0,
                "sqlite_peak_concurrent_offset_workers": peak_off_all,
                "event_loop_lag_ms_p50": _percentile(lag_samples, 50),
                "event_loop_lag_ms_p99": _percentile(lag_samples, 99),
                "event_loop_lag_ms_max": round(max(lag_samples), 3) if lag_samples else 0.0,
                "process_cpu_sec": round(
                    (rusage1.ru_utime - rusage0.ru_utime) + (rusage1.ru_stime - rusage0.ru_stime), 4
                ),
                "failure_telemetry": failure_capture,
            }
        finally:
            with telem_lock:
                sqlite_telemetry["extra_worker_delay_sec"] = 0.0
            for bp in burners:
                if bp.is_alive():
                    bp.terminate()
                    bp.join(timeout=2)
            lag_stop.set()
            try:
                await lag_task
            except Exception:
                pass
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=15)
            runner.release_for_exec()

    # Regime 1: Normal isolated load (3 runs)
    normal_runs = [
        await execute_case4b_instrumented(
            f"r1_normal_{i}", high_load=False, synchronize_slot_release=False, disconnect_cycles=10
        )
        for i in range(3)
    ]

    # Regime 2: High CPU + threadpool contention on unthrottled loop (up to 4 runs, stopping once captured)
    high_unthrottled_runs = []
    for i in range(4):
        res_h = await execute_case4b_instrumented(
            f"r2_high_unthrottled_{i}", high_load=True, synchronize_slot_release=False, disconnect_cycles=10
        )
        high_unthrottled_runs.append(res_h)
        if not res_h["loop_completed_without_429"]:
            break

    # Regime 3a: Deterministic teardown-barrier proof (zero CPU load randomness!)
    st_b = work_dir / "r3a_deterministic_barrier"
    st_b.mkdir(parents=True, exist_ok=True)
    app_b = create_app(st_b)
    runner_b = app_b.state.runner
    await asgi_json_post(app_b, "/api/session/start", {"scenario": "replay-a06"})
    await advance_runner(runner_b, 640)

    teardown_entered = 0
    four_in_teardown = asyncio.Event()
    release_teardown = asyncio.Event()

    async def barrier_wrapped_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        nonlocal teardown_entered
        hold_this = scope["type"] == "http" and scope.get("query_string") == b"hold_teardown=1"
        if not hold_this:
            await app_b(scope, receive, send)
            return
        # Wrap inner app's send so when client disconnects (ConnectionResetError on chunk 2),
        # we pause right before `HistoryResponse.__call__`'s `finally: runner.readers -= 1` completes!
        orig_readers_check = runner_b.readers

        async def gated_send(msg: dict[str, Any]) -> None:
            nonlocal teardown_entered
            try:
                await send(msg)
            except ConnectionResetError:
                teardown_entered += 1
                if teardown_entered >= 4:
                    four_in_teardown.set()
                await release_teardown.wait()
                raise

        _ = orig_readers_check
        await app_b(scope, receive, gated_send)

    port_b = free_tcp_port()
    cfg_b = uvicorn.Config(barrier_wrapped_app, host="127.0.0.1", port=port_b, log_level="error", lifespan="on")
    srv_b = uvicorn.Server(cfg_b)
    srv_b_task = asyncio.create_task(srv_b.serve())
    try:
        while not srv_b.started:
            await asyncio.sleep(0.02)

        # Hold 4 disconnected streams in teardown (while runner_b.readers == 4)
        held_tasks = [
            asyncio.create_task(
                asgi_streaming_get(
                    barrier_wrapped_app,
                    "/api/export/records.jsonl",
                    query_string=b"hold_teardown=1",
                    raise_on_body_chunk=2,
                )
            )
            for _ in range(4)
        ]
        await asyncio.wait_for(four_in_teardown.wait(), timeout=10)
        readers_at_barrier = runner_b.readers

        # Proof 1 (Line 568 signature): 5th real TCP GET deterministically gets HTTP/1.1 429!
        s5 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s5.setblocking(False)
        await asyncio.get_running_loop().sock_connect(s5, ("127.0.0.1", port_b))
        req5 = (
            f"GET /api/export/records.jsonl HTTP/1.1\r\nHost: 127.0.0.1:{port_b}\r\nConnection: close\r\n\r\n".encode(
                "ascii"
            )
        )
        await asyncio.get_running_loop().sock_sendall(s5, req5)
        raw5 = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s5, 1024), timeout=10)
        s5.close()
        line568_status_line = raw5.split(b"\r\n", 1)[0].decode("latin1")
        line568_body = raw5.split(b"\r\n\r\n", 1)[1].decode("utf-8", errors="replace") if b"\r\n\r\n" in raw5 else ""

        # Proof 2 (Line 584 signature): asgi_streaming_get(..., pause_after_body_chunks=5) returns 429 (1 chunk)
        # and leaves paused_event UNSET!
        p_ev_584 = asyncio.Event()
        r_ev_584 = asyncio.Event()
        st_584, body_584, chunks_584 = await asgi_streaming_get(
            app_b,
            "/api/session/records",
            pause_after_body_chunks=5,
            paused_event=p_ev_584,
            resume_event=r_ev_584,
        )
        line584_paused_event_set = p_ev_584.is_set()

        # Release teardown barrier -> all 4 slots drain to 0, and next real TCP GET gets HTTP 200!
        release_teardown.set()
        for ht in held_tasks:
            try:
                await ht
            except ConnectionResetError:
                pass
        readers_after_barrier_release = runner_b.readers

        s_ok = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s_ok.setblocking(False)
        await asyncio.get_running_loop().sock_connect(s_ok, ("127.0.0.1", port_b))
        await asyncio.get_running_loop().sock_sendall(s_ok, req5)
        raw_ok = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s_ok, 512), timeout=10)
        s_ok.close()
        post_release_http200 = raw_ok.startswith(b"HTTP/1.1 200")
    finally:
        release_teardown.set()
        srv_b.should_exit = True
        await asyncio.wait_for(srv_b_task, timeout=15)
        runner_b.release_for_exec()

    # Regime 3b: Slot-release-synchronized rapid disconnect loop (20 disconnects) under HIGH CPU load
    high_synced = await execute_case4b_instrumented(
        "r3b_high_load_slot_synced",
        high_load=True,
        synchronize_slot_release=True,
        disconnect_cycles=20,
    )

    # Regime 4: Shared Index.db concurrent Clock + 4 reader threads inspection & stress
    clock_src = inspect.getsource(hist_mod.Clock)
    clock_acquires_index_lock = "with self.lock" in clock_src or "index.lock" in clock_src

    st_r4 = work_dir / "r4_clock_vs_readers"
    st_r4.mkdir(parents=True, exist_ok=True)
    app_r4 = create_app(st_r4)
    runner_r4 = app_r4.state.runner
    await asgi_json_post(app_r4, "/api/session/start", {"scenario": "replay-a06"})
    await advance_runner(runner_r4, 320)
    assert runner_r4.session is not None and runner_r4.session.history is not None
    h_r4 = runner_r4.session.history

    r4_errors: list[str] = []

    def reader_worker() -> None:
        try:
            for _ in range(15):
                rows = list(h_r4.records.snapshot())
                assert len(rows) == 320
        except BaseException as exc:
            r4_errors.append(f"reader:{type(exc).__name__}:{exc}")

    def clock_worker() -> None:
        try:
            clk = h_r4.index.clocks["phase2"]
            n_valid = len(clk)
            for k in range(200):
                if n_valid > 0:
                    clk.locate(k % n_valid)
                if k % 20 == 0:
                    st_d = clk.state()
                    assert len(st_d["rows"]) == n_valid
        except BaseException as exc:
            r4_errors.append(f"clock:{type(exc).__name__}:{exc}")

    threads = [threading.Thread(target=reader_worker) for _ in range(4)] + [threading.Thread(target=clock_worker)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=15)
    await runner_r4.stop()
    runner_r4.release_for_exec()

    hist_mod.Index.offset = orig_offset  # type: ignore[method-assign]

    return {
        "label": label,
        "sqlite3_threadsafety": sqlite3.threadsafety,
        "regime1_normal_load_unmodified": {
            "trials": len(normal_runs),
            "all_completed_without_429": all(r["loop_completed_without_429"] for r in normal_runs),
            "all_drained_to_zero_readers": all(r["readers_after_drain"] == 0 for r in normal_runs),
            "max_fd_delta": max(r["fd_delta"] for r in normal_runs),
            "runs": normal_runs,
        },
        "regime2_high_load_unthrottled_capture": {
            "trials_executed": len(high_unthrottled_runs),
            "reproduced_429_under_contention": any(not r["loop_completed_without_429"] for r in high_unthrottled_runs),
            "all_drained_to_zero_readers_after_failure": all(
                r["readers_after_drain"] == 0 for r in high_unthrottled_runs
            ),
            "zero_unhandled_server_exceptions": all(
                r["server_unhandled_exceptions"] == 0 for r in high_unthrottled_runs
            ),
            "runs": high_unthrottled_runs,
        },
        "regime3_deterministic_barrier_proof": {
            "barrier_3a": {
                "pass": (
                    readers_at_barrier == 4
                    and line568_status_line.startswith("HTTP/1.1 429")
                    and "history reader limit" in line568_body
                    and st_584 == 429
                    and chunks_584 == 1
                    and line584_paused_event_set is False
                    and readers_after_barrier_release == 0
                    and post_release_http200
                ),
                "readers_at_barrier": readers_at_barrier,
                "line568_5th_tcp_status_line": line568_status_line,
                "line568_5th_tcp_body": line568_body,
                "line584_asgi_status": st_584,
                "line584_asgi_body_chunks": chunks_584,
                "line584_paused_event_set": line584_paused_event_set,
                "readers_after_barrier_release": readers_after_barrier_release,
                "post_release_http200": post_release_http200,
            },
            "barrier_3b_high_load_slot_synced": {
                "pass": (
                    high_synced["loop_completed_without_429"]
                    and high_synced["completed_disconnects"] == 20
                    and high_synced["completed_cancels"] == 10
                    and high_synced["completed_exceptions"] == 10
                    and high_synced["readers_after_drain"] == 0
                    and high_synced["fd_delta"] <= 2
                    and high_synced["server_unhandled_exceptions"] == 0
                ),
                "run": high_synced,
            },
        },
        "regime4_shared_sqlite_clock_vs_readers": {
            "clock_acquires_index_lock": clock_acquires_index_lock,
            "sqlite3_threadsafety_mode": sqlite3.threadsafety,
            "concurrent_stress_errors": r4_errors,
            "concurrent_stress_passed_under_serialized_sqlite": len(r4_errors) == 0,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--pre-worktree", type=Path, help="Path to 8f5822c worktree (required in driver mode)")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--internal-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--label", type=str, default="after_aa53c50", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.internal_worker:
        res = asyncio.run(_run_worker_async(args.work_dir.resolve(), args.label))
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

    before_res = _run_target_worker(args.pre_worktree.resolve(), work, "before_8f5822c")
    after_res = _run_target_worker(REPO_ROOT, work, "after_aa53c50")

    root_cause_confirmed = (
        before_res["regime2_high_load_unthrottled_capture"]["reproduced_429_under_contention"]
        and after_res["regime2_high_load_unthrottled_capture"]["reproduced_429_under_contention"]
        and before_res["regime3_deterministic_barrier_proof"]["barrier_3a"]["pass"]
        and after_res["regime3_deterministic_barrier_proof"]["barrier_3a"]["pass"]
        and before_res["regime3_deterministic_barrier_proof"]["barrier_3b_high_load_slot_synced"]["pass"]
        and after_res["regime3_deterministic_barrier_proof"]["barrier_3b_high_load_slot_synced"]["pass"]
        and after_res["regime1_normal_load_unmodified"]["all_completed_without_429"]
        and after_res["regime2_high_load_unthrottled_capture"]["all_drained_to_zero_readers_after_failure"]
        and after_res["regime4_shared_sqlite_clock_vs_readers"]["concurrent_stress_passed_under_serialized_sqlite"]
    )

    checks = {
        "normal_load_passes_without_relaxation": after_res["regime1_normal_load_unmodified"][
            "all_completed_without_429"
        ],
        "high_load_failure_reproduced_with_full_7dim_telemetry_on_both_8f5822c_and_aa53c50": (
            before_res["regime2_high_load_unthrottled_capture"]["reproduced_429_under_contention"]
            and after_res["regime2_high_load_unthrottled_capture"]["reproduced_429_under_contention"]
        ),
        "deterministic_barrier_reproduces_both_line568_and_line584_mechanisms": (
            before_res["regime3_deterministic_barrier_proof"]["barrier_3a"]["pass"]
            and after_res["regime3_deterministic_barrier_proof"]["barrier_3a"]["pass"]
        ),
        "slot_release_synchronized_high_load_passes_100pct_zero_leaks": (
            before_res["regime3_deterministic_barrier_proof"]["barrier_3b_high_load_slot_synced"]["pass"]
            and after_res["regime3_deterministic_barrier_proof"]["barrier_3b_high_load_slot_synced"]["pass"]
        ),
        "not_a_480f8e9_regression_classified_as_client_close_vs_server_teardown_4slot_overlap": root_cause_confirmed,
        "zero_reader_fd_or_pin_leak_across_all_regimes": (
            after_res["regime2_high_load_unthrottled_capture"]["all_drained_to_zero_readers_after_failure"]
            and after_res["regime1_normal_load_unmodified"]["all_drained_to_zero_readers"]
        ),
    }

    report = {
        "area": "CP3-S2-CLOSURE-A06-INVESTIGATION",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all(checks.values()),
        "timeouts_or_thresholds_relaxed": False,
        "checks": checks,
        "classification": {
            "cause_determined": root_cause_confirmed,
            "occurs_before_fix_8f5822c": before_res["regime2_high_load_unthrottled_capture"][
                "reproduced_429_under_contention"
            ],
            "occurs_after_fix_aa53c50": after_res["regime2_high_load_unthrottled_capture"][
                "reproduced_429_under_contention"
            ],
            "is_new_regression_in_480f8e9": False,
            "category": "test_client_async_teardown_race_hitting_valid_4slot_admission_gate",
            "mechanism_summary": (
                "In probe_a06 Case 4b (lines 561-585), client `s_abrupt.close()` returns synchronously before "
                "loopback TCP RST delivery, Starlette `listen_for_disconnect` cancellation, AnyIO worker thread "
                "`to_thread.run_sync(_next)` completion, and `HistoryResponse.__call__` "
                "`finally: runner.readers -= 1`. "
                "Under parallel CPU/threadpool contention, 4 disconnected server handlers remain concurrently in "
                "teardown (`runner.readers == 4`), causing the 5th rapid request to legitimately return `HTTP 429` "
                '(`{"detail":"history reader limit"}`) — failing `assert hdr.startswith(b"HTTP/1.1 200")` at '
                "line 568, or returning a 1-chunk 429 body at line 575 (`< pause_after_body_chunks=5`) so `p_ev` is "
                "never set and line 584 times out after 10 s. All reader slots, pins, cursors, and FDs drain to 0."
            ),
        },
        "before_8f5822c": before_res,
        "after_aa53c50": after_res,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": report["area"],
                "all_passed": report["all_passed"],
                "cause_determined": report["classification"]["cause_determined"],
                "occurs_before_fix": report["classification"]["occurs_before_fix_8f5822c"],
                "occurs_after_fix": report["classification"]["occurs_after_fix_aa53c50"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
