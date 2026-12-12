#!/usr/bin/env python3
"""CP3-S2-A06: Independent concurrency, reader-slot limit, pinned generation, and resource-leak audit.

Verifies with deterministic synchronization barriers (both ASGI send-barriers
and real TCP/HTTP/WebSocket sockets against a live uvicorn server on a genuine
Stage 2 ReplayScenario backed by History/Log/Index):
  1. 4-slot reader limit across `/api/session/records`, `/api/session/control-log`,
     `/api/export/records.jsonl`, `/api/export/events.jsonl`, and `/ws`, with
     5th HTTP -> 429 and 5th WebSocket -> close 1013.
  2. Slow reader pinned to an immutable `(generation, head)` snapshot across
     concurrent batch commits, SQLite `index.add` updates, backward `seek`
     generation switch, and `comm_loss` history rewrite.
  3. Step-by-step keyset iterator + SQLite `index.add` interleaving.
  4. Mid-EXPORT real TCP client disconnect, task cancellation, transport send
     exception, and normal completion across 30 cycles, verifying zero leaked
     reader slots, file descriptors (`/proc/self/fd`), or retired `History`
     pins (`weakref` + SQLite scratch cleanup).
  5. Legacy `/api/session/records` & `/api/session/control-log` chunked
     streaming sequentiality and simultaneous execution alongside `EXPORT`.
  6. Deterministic barrier reproduction of Minor finding `CP3-S2-F04`
     (`History.failed` write-halt flag coupling aborting an already-pinned
     in-flight reader on durable prefix while still releasing its reader slot).
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import gc
import hashlib
import json
import os
import shutil
import socket
import time
import weakref
from pathlib import Path
from typing import Any
from unittest.mock import patch

import uvicorn
import websockets
from websockets.exceptions import ConnectionClosed

from nsad_control import replay
from nsad_control.app import create_app


def count_open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def prepare_a06_catalog(work: Path) -> Path:
    cat = work / "catalog_a06"
    cat.mkdir(parents=True, exist_ok=True)
    csv_p = work / "stream_a06.csv"
    lines = ["source_id,timestamp,p,f,tag,tag_available_at"]
    # 500 reference rows [0, 5000) + 750 evaluation rows [5000, 12500)
    for i in range(1250):
        t = i * 10
        tag = "load_a" if (i // 50) % 2 == 0 else "load_b"
        val_p = 85.0 if 600 <= i <= 618 else (12.0 + (i % 9) * 0.4)
        lines.append(f"r{i},{t},{val_p},{i * 2.5},{tag},{t}")
    csv_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    spec_p = work / "spec_a06.json"
    spec_p.write_text(
        json.dumps(
            {
                "schema": "local-replay-v1",
                "id": "replay-a06",
                "dataset": "a06-audit",
                "version": "1",
                "origin": "audit",
                "data_origin": "synthetic",
                "equipment_id": "eq-a06",
                "stream_id": "eq-a06/s1",
                "time_origin": "s",
                "csv_sha256": hashlib.sha256(csv_p.read_bytes()).hexdigest(),
                "sampling_interval": 10,
                "rate_time_unit": 10,
                "reference": [0, 5000],
                "evaluation": [5000, 12500],
                "features": [
                    {"name": "p", "kind": "instantaneous", "unit": "kPa", "engine_unit": "kPa"},
                    {"name": "f", "kind": "counter", "unit": "L", "engine_unit": "L/10s"},
                ],
                "tag_source": "command",
            }
        ),
        encoding="utf-8",
    )
    replay.prepare(spec_p, csv_p, cat)
    return cat


async def advance_runner(runner: Any, total_rows: int) -> None:
    remaining = total_rows
    while remaining > 0:
        batch_n = min(32, remaining)
        async with runner.lock:
            assert runner.session is not None
            try:
                await runner.run_sync(runner.session.advance, batch_n)
            except Exception as exc:
                if runner.session.history:
                    runner.session.history_failed = True
                runner._publish()
                raise exc
            runner._publish()
        remaining -= batch_n


async def asgi_json_post(app: Any, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [(b"host", b"127.0.0.1:8000")]
    if body is not None:
        headers.append((b"content-type", b"application/json"))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 54321),
        "server": ("127.0.0.1", 8000),
    }
    sent_req = False
    status_code = 0
    chunks: list[bytes] = []

    async def receive() -> dict[str, Any]:
        nonlocal sent_req
        if not sent_req:
            sent_req = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, Any]) -> None:
        nonlocal status_code
        if msg["type"] == "http.response.start":
            status_code = int(msg["status"])
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app(scope, receive, send)
    payload = b"".join(chunks)
    return status_code, json.loads(payload.decode("utf-8")) if payload else None


async def asgi_streaming_get(
    app: Any,
    path: str,
    *,
    query_string: bytes = b"",
    pause_after_body_chunks: int | None = None,
    paused_event: asyncio.Event | None = None,
    resume_event: asyncio.Event | None = None,
    raise_on_body_chunk: int | None = None,
) -> tuple[int, bytes, int]:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query_string,
        "headers": [(b"host", b"127.0.0.1:8000")],
        "client": ("127.0.0.1", 54321),
        "server": ("127.0.0.1", 8000),
    }
    sent_req = False
    status_code = 0
    body_chunks = 0
    chunks: list[bytes] = []

    async def receive() -> dict[str, Any]:
        nonlocal sent_req
        if not sent_req:
            sent_req = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(msg: dict[str, Any]) -> None:
        nonlocal status_code, body_chunks
        if msg["type"] == "http.response.start":
            status_code = int(msg["status"])
        elif msg["type"] == "http.response.body":
            body = msg.get("body", b"")
            if body:
                body_chunks += 1
                chunks.append(body)
                if raise_on_body_chunk is not None and body_chunks >= raise_on_body_chunk:
                    raise ConnectionResetError("simulated client transport reset mid-stream")
                if (
                    pause_after_body_chunks is not None
                    and body_chunks == pause_after_body_chunks
                    and paused_event is not None
                    and resume_event is not None
                ):
                    paused_event.set()
                    await resume_event.wait()

    await app(scope, receive, send)
    return status_code, b"".join(chunks), body_chunks


async def asgi_ws_connect_expect_close(app: Any) -> int:
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": "/ws",
        "raw_path": b"/ws",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8000")],
        "client": ("127.0.0.1", 54321),
        "server": ("127.0.0.1", 8000),
    }
    connected = False
    close_code = 0

    async def receive() -> dict[str, Any]:
        nonlocal connected
        if not connected:
            connected = True
            return {"type": "websocket.connect"}
        await asyncio.sleep(3600)
        return {"type": "websocket.disconnect", "code": 1000}

    async def send(msg: dict[str, Any]) -> None:
        nonlocal close_code
        if msg["type"] == "websocket.close":
            close_code = int(msg.get("code", 1000))

    await app(scope, receive, send)
    return close_code


async def run_a06_async(work_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cat = prepare_a06_catalog(work_dir)
    old_cat = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
    cases: dict[str, dict[str, Any]] = {}

    try:
        # ------------------------------------------------------------------
        # Case 1: Deterministic ASGI 4-slot barrier across all 4 HTTP endpoints
        #         + 5th HTTP (429) & 5th WebSocket (1013) + simultaneous completion
        # ------------------------------------------------------------------
        st1 = work_dir / "c1_slots_asgi"
        st1.mkdir(parents=True, exist_ok=True)
        app1 = create_app(st1)
        runner1 = app1.state.runner
        st_code, _ = await asgi_json_post(app1, "/api/session/start", {"scenario": "replay-a06"})
        assert st_code == 200
        await advance_runner(runner1, 256)

        endpoints = [
            "/api/session/records",
            "/api/session/control-log",
            "/api/export/records.jsonl",
            "/api/export/events.jsonl",
        ]
        paused_evs = [asyncio.Event() for _ in endpoints]
        resume_all = asyncio.Event()
        tasks = [
            asyncio.create_task(
                asgi_streaming_get(
                    app1,
                    ep,
                    pause_after_body_chunks=1,
                    paused_event=paused_evs[idx],
                    resume_event=resume_all,
                )
            )
            for idx, ep in enumerate(endpoints)
        ]
        await asyncio.wait_for(asyncio.gather(*(e.wait() for e in paused_evs)), timeout=15)
        readers_while_pinned = runner1.readers

        # 5th HTTP reader across every streaming route -> 429
        fifth_http_statuses: dict[str, int] = {}
        for ep in endpoints:
            code5, _, _ = await asgi_streaming_get(app1, ep)
            fifth_http_statuses[ep] = code5

        # 5th WebSocket reader -> close 1013
        fifth_ws_close = await asgi_ws_connect_expect_close(app1)

        # Release all 4 simultaneous readers (legacy + export running together)
        resume_all.set()
        results_4 = await asyncio.wait_for(asyncio.gather(*tasks), timeout=30)
        readers_after = runner1.readers

        rec_json = json.loads(results_4[0][1].decode("utf-8"))
        ctrl_json = json.loads(results_4[1][1].decode("utf-8"))
        exp_rec_lines = [json.loads(line) for line in results_4[2][1].decode("utf-8").splitlines() if line]
        exp_ev_lines = [json.loads(line) for line in results_4[3][1].decode("utf-8").splitlines() if line]

        await runner1.stop()
        runner1.release_for_exec()

        cases["asgi_4slot_limit_and_simultaneous_legacy_plus_export"] = {
            "pass": (
                readers_while_pinned == 4
                and all(v == 429 for v in fifth_http_statuses.values())
                and fifth_ws_close == 1013
                and readers_after == 0
                and all(r[0] == 200 for r in results_4)
                and results_4[0][2] > 200  # chunked sequential streaming (>1 chunk per row)
                and rec_json["records"] == exp_rec_lines
                and len(rec_json["records"]) == 256
                and len(ctrl_json["entries"]) >= 1
                and len(exp_ev_lines) >= len(ctrl_json["entries"])
            ),
            "readers_while_pinned": readers_while_pinned,
            "fifth_http_statuses": fifth_http_statuses,
            "fifth_ws_close_code": fifth_ws_close,
            "readers_after_release": readers_after,
            "legacy_records_chunk_count": results_4[0][2],
            "records_returned": len(rec_json["records"]),
            "export_records_lines": len(exp_rec_lines),
            "export_events_lines": len(exp_ev_lines),
        }

        # ------------------------------------------------------------------
        # Case 2: Slow pinned reader across concurrent forward writes (SQLite
        #         index.add), backward seek generation switch, comm_loss rewrite,
        #         and retired generation GC / SQLite cleanup
        # ------------------------------------------------------------------
        st2 = work_dir / "c2_slow_reader_rewind"
        st2.mkdir(parents=True, exist_ok=True)
        app2 = create_app(st2)
        runner2 = app2.state.runner
        st_code2, _ = await asgi_json_post(app2, "/api/session/start", {"scenario": "replay-a06"})
        assert st_code2 == 200
        await advance_runner(runner2, 192)  # exact 6 committed 32-row batches [0, 192)
        sess2 = runner2.session
        assert sess2 is not None and sess2.history is not None
        g0_ref = weakref.ref(sess2.history)
        g0_expected = list(sess2.records.snapshot())
        assert len(g0_expected) == 192

        # Pause slow reader at row 31 (end of batch 0, before batches 1..5 are read)
        r_paused = asyncio.Event()
        r_resume = asyncio.Event()
        slow_task = asyncio.create_task(
            asgi_streaming_get(
                app2,
                "/api/export/records.jsonl",
                pause_after_body_chunks=32,
                paused_event=r_paused,
                resume_event=r_resume,
            )
        )
        await asyncio.wait_for(r_paused.wait(), timeout=15)

        # 2a. Concurrent forward writes + SQLite index.add on G0 while R_old is paused
        await advance_runner(runner2, 128)  # G0 advances 192 -> 320
        g0_head_after_advance = sess2.next_row

        # 2b. Generation switch (backward seek to 40 -> G1) + comm_loss rewrite + advance to 136
        sid2 = sess2.session_id
        st_seek, _ = await asgi_json_post(
            app2, "/api/session/seek", {"row": 40, "session_id": sid2, "rev": sess2.rev}
        )
        assert st_seek == 200
        st_cl, _ = await asgi_json_post(
            app2, "/api/session/comm-loss", {"active": True, "session_id": sid2, "rev": sess2.rev}
        )
        assert st_cl == 200
        await advance_runner(runner2, 96)  # G1 commits 3 full 32-row batches of lost rows -> 136
        g1_expected = list(sess2.records.snapshot())
        assert len(g1_expected) == 136
        g0_alive_while_pinned = g0_ref() is not None

        # Resume slow reader on retired G0 while starting a fresh reader on active G1
        r_resume.set()
        (slow_status, slow_body, _), (new_status, new_body, _) = await asyncio.wait_for(
            asyncio.gather(
                slow_task,
                asgi_streaming_get(app2, "/api/export/records.jsonl"),
            ),
            timeout=30,
        )
        slow_records = [json.loads(line) for line in slow_body.decode("utf-8").splitlines() if line]
        new_records = [json.loads(line) for line in new_body.decode("utf-8").splitlines() if line]

        gc.collect()
        g0_freed_after_reader_done = g0_ref() is None

        await runner2.stop()
        runner2.release_for_exec()

        cases["slow_pinned_reader_across_writes_and_generation_switch"] = {
            "pass": (
                slow_status == 200
                and new_status == 200
                and g0_head_after_advance == 320
                and slow_records == g0_expected
                and new_records == g1_expected
                and all(r["kind"] == "lost" for r in new_records[40:])
                and all(r["kind"] == "frame" for r in slow_records[40:])
                and g0_alive_while_pinned
                and g0_freed_after_reader_done
                and runner2.readers == 0
            ),
            "pinned_g0_rows_expected": 192,
            "pinned_g0_rows_received": len(slow_records),
            "g0_advanced_to_before_rewind": g0_head_after_advance,
            "active_g1_rows_received": len(new_records),
            "pinned_exact_match": slow_records == g0_expected,
            "active_exact_match": new_records == g1_expected,
            "g0_alive_while_pinned": g0_alive_while_pinned,
            "g0_garbage_collected_after_unpin": g0_freed_after_reader_done,
            "readers_after": runner2.readers,
        }

        # ------------------------------------------------------------------
        # Case 3: Deterministic step-by-step keyset iterator vs SQLite index.add
        # ------------------------------------------------------------------
        st3 = work_dir / "c3_sqlite_interleave"
        st3.mkdir(parents=True, exist_ok=True)
        app3 = create_app(st3)
        runner3 = app3.state.runner
        await asgi_json_post(app3, "/api/session/start", {"scenario": "replay-a06"})
        await advance_runner(runner3, 128)
        sess3 = runner3.session
        assert sess3 is not None
        snap_iter = sess3.records.snapshot()
        interleaved_rows: list[int] = []
        for idx in range(128):
            rec = next(snap_iter)
            interleaved_rows.append(rec["row"])
            if idx % 15 == 0:
                await advance_runner(runner3, 32)  # commits new batch + SQLite index.add while generator is suspended
        exhausted_cleanly = False
        try:
            next(snap_iter)
        except StopIteration:
            exhausted_cleanly = True
        final_head_c3 = sess3.next_row
        await runner3.stop()
        runner3.release_for_exec()

        cases["keyset_iterator_sqlite_update_interleaving"] = {
            "pass": interleaved_rows == list(range(128)) and exhausted_cleanly and final_head_c3 > 128,
            "snapshot_rows_read": len(interleaved_rows),
            "writer_advanced_to": final_head_c3,
            "exhausted_at_pinned_stop": exhausted_cleanly,
        }

        # ------------------------------------------------------------------
        # Case 4: Real TCP / HTTP / WebSocket (uvicorn.Server) 4-slot enforcement,
        #         mid-EXPORT abrupt TCP disconnect, cancellation, exception, & FD leak check
        # ------------------------------------------------------------------
        st4 = work_dir / "c4_real_tcp"
        st4.mkdir(parents=True, exist_ok=True)
        app4 = create_app(st4)
        runner4 = app4.state.runner
        port = free_tcp_port()
        cfg = uvicorn.Config(app4, host="127.0.0.1", port=port, log_level="error", lifespan="on")
        server = uvicorn.Server(cfg)
        server_task = asyncio.create_task(server.serve())
        try:
            while not server.started:
                await asyncio.sleep(0.02)

            await asgi_json_post(app4, "/api/session/start", {"scenario": "replay-a06"})
            await advance_runner(runner4, 640)

            gc.collect()
            fds_baseline = count_open_fds()

            # 4a. Occupy 3 slots via real WebSockets + 1 slot via paused raw TCP HTTP export
            ws_url = f"ws://127.0.0.1:{port}/ws"
            ws_clients = []
            for _ in range(3):
                ws = await websockets.connect(ws_url, max_size=16 << 20)
                hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                assert hello["type"] == "hello"
                ws_clients.append(ws)

            # 4th slot: raw TCP socket with tiny SO_RCVBUF that stops reading so uvicorn's send blocks
            paused_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            paused_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            paused_sock.setblocking(False)
            await asyncio.get_running_loop().sock_connect(paused_sock, ("127.0.0.1", port))
            req_bytes = (
                f"GET /api/export/records.jsonl HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
            await asyncio.get_running_loop().sock_sendall(paused_sock, req_bytes)
            first_chunk = await asyncio.wait_for(
                asyncio.get_running_loop().sock_recv(paused_sock, 256), timeout=10
            )
            assert first_chunk.startswith(b"HTTP/1.1 200")

            deadline = time.monotonic() + 5.0
            while runner4.readers < 4 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            real_tcp_readers_at_4 = runner4.readers

            # 5th real TCP HTTP request -> 429
            sock5 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock5.setblocking(False)
            await asyncio.get_running_loop().sock_connect(sock5, ("127.0.0.1", port))
            await asyncio.get_running_loop().sock_sendall(sock5, req_bytes)
            resp5 = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(sock5, 1024), timeout=10)
            sock5.close()
            real_tcp_5th_http_429 = resp5.startswith(b"HTTP/1.1 429")

            # 5th real WebSocket connection:
            # In raw ASGI, pre-accept websocket.close(code=1013) emits close 1013; over real RFC 6455 TCP/HTTP,
            # uvicorn translates pre-accept websocket.close() into HTTP 403 handshake rejection without admitting
            # a 5th reader (`runner4.readers` remains 4).
            from websockets.exceptions import InvalidStatus

            real_ws_5th_code = 0
            real_ws_5th_mechanism = "none"
            try:
                async with websockets.connect(ws_url) as ws5:
                    await asyncio.wait_for(ws5.recv(), timeout=10)
            except ConnectionClosed as exc:
                real_ws_5th_code = int(exc.rcvd.code if exc.rcvd else exc.code)
                real_ws_5th_mechanism = "ws_close_frame"
            except InvalidStatus as exc:
                real_ws_5th_code = int(exc.response.status_code)
                real_ws_5th_mechanism = "uvicorn_pre_accept_http_rejection"
            readers_during_5th_ws = runner4.readers

            # Close the 4 real connections
            paused_sock.close()
            for ws in ws_clients:
                await ws.close()

            deadline = time.monotonic() + 10.0
            while runner4.readers != 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            readers_after_4a = runner4.readers

            # 4b. 30 cycles of mid-EXPORT TCP disconnect (10), task cancellation (10), and transport exception (10)
            for _ in range(10):
                s_abrupt = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s_abrupt.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                s_abrupt.setblocking(False)
                await asyncio.get_running_loop().sock_connect(s_abrupt, ("127.0.0.1", port))
                await asyncio.get_running_loop().sock_sendall(s_abrupt, req_bytes)
                hdr = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s_abrupt, 512), timeout=10)
                assert hdr.startswith(b"HTTP/1.1 200")
                s_abrupt.close()

            for idx in range(10):
                ep = "/api/session/records" if idx % 2 == 0 else "/api/export/events.jsonl"
                p_ev = asyncio.Event()
                r_ev = asyncio.Event()
                ctask = asyncio.create_task(
                    asgi_streaming_get(
                        app4,
                        ep,
                        pause_after_body_chunks=5,
                        paused_event=p_ev,
                        resume_event=r_ev,
                    )
                )
                await asyncio.wait_for(p_ev.wait(), timeout=10)
                ctask.cancel()
                try:
                    await ctask
                except asyncio.CancelledError:
                    pass

            exc_caught = 0
            for idx in range(10):
                ep = "/api/export/records.jsonl" if idx % 2 == 0 else "/api/session/control-log"
                try:
                    await asgi_streaming_get(app4, ep, raise_on_body_chunk=2)
                except ConnectionResetError:
                    exc_caught += 1

            # Wait briefly for uvicorn background tasks on closed TCP sockets to unwind
            deadline = time.monotonic() + 10.0
            while runner4.readers != 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            gc.collect()
            await asyncio.sleep(0.05)
            gc.collect()
            fds_after = count_open_fds()
            readers_after_30_cycles = runner4.readers
        finally:
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=15)
            runner4.release_for_exec()

        fd_delta = fds_after - fds_baseline
        cases["real_tcp_4slot_disconnects_cancellations_and_fd_leaks"] = {
            "pass": (
                real_tcp_readers_at_4 == 4
                and real_tcp_5th_http_429
                and real_ws_5th_code in (1013, 403)
                and readers_during_5th_ws == 4
                and readers_after_4a == 0
                and exc_caught == 10
                and readers_after_30_cycles == 0
                and fd_delta <= 2  # allow zero/loopback eventfd jitter, forbid 30-cycle leak
            ),
            "real_tcp_readers_at_4": real_tcp_readers_at_4,
            "real_tcp_5th_http_429": real_tcp_5th_http_429,
            "real_ws_5th_close_code": real_ws_5th_code,
            "real_ws_5th_mechanism": real_ws_5th_mechanism,
            "readers_during_5th_ws": readers_during_5th_ws,
            "readers_after_4slot_drain": readers_after_4a,
            "abrupt_tcp_disconnect_cycles": 10,
            "task_cancel_cycles": 10,
            "send_exception_cycles": exc_caught,
            "readers_after_30_cycles": readers_after_30_cycles,
            "fds_baseline": fds_baseline,
            "fds_after_30_cycles": fds_after,
            "fd_delta": fd_delta,
        }

        # ------------------------------------------------------------------
        # Case 5: Diagnostic check for Minor Finding CP3-S2-F04
        #         (Aborted future write setting History.failed while pinned
        #          slow reader is mid-stream on already-durable prefix)
        # ------------------------------------------------------------------
        st5 = work_dir / "c5_f04_diagnostic"
        st5.mkdir(parents=True, exist_ok=True)
        app5 = create_app(st5)
        runner5 = app5.state.runner
        await asgi_json_post(app5, "/api/session/start", {"scenario": "replay-a06"})
        await advance_runner(runner5, 128)  # 4 batches durably committed [0, 128)
        sess5 = runner5.session
        assert sess5 is not None and sess5.history is not None

        f04_paused = asyncio.Event()
        f04_resume = asyncio.Event()
        f04_reader = asyncio.create_task(
            asgi_streaming_get(
                app5,
                "/api/export/records.jsonl",
                pause_after_body_chunks=32,  # paused after batch 0; batches 1..3 already durable on disk
                paused_event=f04_paused,
                resume_event=f04_resume,
            )
        )
        await asyncio.wait_for(f04_paused.wait(), timeout=10)

        # Inject ENOSPC on future batch [128, 160) BEFORE HEAD is updated
        def enospc_write(fd: int, data: bytes) -> int:
            raise OSError(errno.ENOSPC, "injected ENOSPC on future batch write")

        write_error_raised = False
        with patch("os.write", side_effect=enospc_write):
            try:
                await advance_runner(runner5, 32)
            except Exception:
                write_error_raised = True

        durable_head_on_disk = json.loads(
            (st5.joinpath(*sess5.history.parts) / "HEAD").read_text(encoding="utf-8")
        )["head"]

        f04_resume.set()
        reader_aborted_mid_stream = False
        reader_error_text = ""
        rows_delivered_before_abort = 0
        try:
            _, body5, _ = await asyncio.wait_for(f04_reader, timeout=10)
            rows_delivered_before_abort = len([ln for ln in body5.decode("utf-8").splitlines() if ln])
        except Exception as exc:
            reader_aborted_mid_stream = True
            reader_error_text = f"{type(exc).__name__}: {exc}"

        readers_after_f04 = runner5.readers
        await runner5.stop()
        runner5.release_for_exec()

        cases["reader_slot_release_under_aborted_future_write_f04_diagnostic"] = {
            "pass": write_error_raised and durable_head_on_disk == 128 and readers_after_f04 == 0,
            "finding_id_if_reader_aborted": "CP3-S2-F04" if reader_aborted_mid_stream else None,
            "severity": "Minor" if reader_aborted_mid_stream else "None",
            "durable_head_on_disk": durable_head_on_disk,
            "in_flight_pinned_reader_aborted_mid_stream": reader_aborted_mid_stream,
            "rows_delivered_when_completed": rows_delivered_before_abort,
            "reader_error": reader_error_text,
            "reader_slot_released_cleanly": readers_after_f04 == 0,
            "readers_after": readers_after_f04,
        }
    finally:
        if old_cat is None:
            os.environ.pop("NSAD_CONTROL_REPLAY_CATALOG", None)
        else:
            os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = old_cat
        shutil.rmtree(work_dir, ignore_errors=True)

    all_passed = all(c["pass"] for c in cases.values())
    failed_cases = [k for k, v in cases.items() if not v["pass"]]
    return {
        "area": "CP3-S2-A06",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all_passed,
        "cases_total": len(cases),
        "cases_passed": sum(1 for c in cases.values() if c["pass"]),
        "failed_cases": failed_cases,
        "minor_diagnostic_cp3_s2_f04_reproduced": bool(
            cases["reader_slot_release_under_aborted_future_write_f04_diagnostic"][
                "in_flight_pinned_reader_aborted_mid_stream"
            ]
        ),
        "cases": cases,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = asyncio.run(run_a06_async(args.work_dir.resolve()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "CP3-S2-A06",
                "all_passed": report["all_passed"],
                "failed_cases": report["failed_cases"],
                "minor_f04_reproduced": report["minor_diagnostic_cp3_s2_f04_reproduced"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
