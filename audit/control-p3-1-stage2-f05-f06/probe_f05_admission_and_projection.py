#!/usr/bin/env python3
"""Section 1 Independent Closure Audit Probe: F05 Admission & Projection Audit (`aa53c50` vs `dadbbd0`).

Verifies:
  1. Unmodified PR #27 (`a195825`) `f04_expanded_closure_matrix` counterexample fails on
     `aa53c50` (`--pre-worktree`) and passes on `dadbbd0` (SHA-256 verified).
  2. Immediate mid-stream revocation of existing pins (`records.snapshot`, `control.snapshot`,
     `History.events`, suspended HTTP `/api/session/records` & EXPORT streams, and active
     WebSocket `/ws` `1011`) upon `Clock.state`, `Clock.coordinate`, and `sqlite3.Error`
     corruption detection, while pure write-stop lets healthy existing pins finish.
  3. Separation of Runner-wide `Admission` vs per-generation `Projection`, linearized
     atomicity of `Admission.stop` vs `Log.snapshot`, monotonic accumulation of stop
     reasons (write-stop followed by corruption revoking surviving pins), old-generation
     (`G0`) vs current-generation (`G1`) pin isolation across backward `seek`, non-bypass
     of uncommitted RAM `Clock.locate`, zero disk writes after `OWNERSHIP_LOST`, and
     preservation of diagnostic status endpoints (`health`, `system`, `session`,
     `checkpoints`, and no-session diagnostic `/ws`).
  4. Post-stop refusal of new HTTP, EXPORT, WS, and internal pins across all stop reasons,
     BOTH after status polling AND directly on unpolled disk transitions (`発番不信`
     missing/corrupted/rolled-back `state/revision.json` and `所有権喪失` moved storage
     root over real TCP Uvicorn without a prior `GET /api/session` poll).
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import gc
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nsad_control.app import create_app
from nsad_control.persistence import PersistenceIndeterminateError, RevisionStateError

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
PR27_CLOSURE_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-closure" / "probe_closure_f01_f04.py"
EXPECTED_PR27_F01_F04_SHA256 = "da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43"


def _load_pr27_probe() -> Any:
    actual = hashlib.sha256(PR27_CLOSURE_PROBE.read_bytes()).hexdigest()
    if actual != EXPECTED_PR27_F01_F04_SHA256:
        raise RuntimeError(f"PR #27 probe SHA-256 mismatch: {actual} != {EXPECTED_PR27_F01_F04_SHA256}")
    spec = importlib.util.spec_from_file_location("pr27_closure_f01_f04", PR27_CLOSURE_PROBE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tree_snapshot(root: Path) -> list[tuple[Any, ...]]:
    if not root.exists() and not root.is_symlink():
        return []
    entries: list[tuple[Any, ...]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        st_d = os.lstat(dp)
        rel_d = str(dp.relative_to(root))
        entries.append((rel_d, "dir", st_d.st_mode, st_d.st_ino))
        dirnames.sort()
        for fn in sorted(filenames):
            fp = dp / fn
            st = os.lstat(fp)
            rel_f = str(fp.relative_to(root))
            sha = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.is_file() and not fp.is_symlink() else ""
            entries.append((rel_f, "file", st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino, sha))
    return sorted(entries)


def _make_client(storage: Path) -> TestClient:
    return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


async def _drained(runner: Any) -> None:
    deadline = time.monotonic() + 10.0
    while runner.readers and time.monotonic() < deadline:
        await asyncio.sleep(0.005)


# ---------------------------------------------------------------------------
# Case 1: Unmodified PR #27 F05 counterexample (`aa53c50` before vs `dadbbd0` after)
# ---------------------------------------------------------------------------
def case_1_unmodified_pr27_f05_before_vs_after(work: Path, catalog: Path, pre_worktree: Path) -> dict[str, Any]:
    pr27 = _load_pr27_probe()

    # Run unmodified `_run_f04_expanded_async` against `aa53c50` (`before`) in isolated subprocess
    before_work = work / "c1_before_aa53c50"
    before_work.mkdir(parents=True, exist_ok=True)
    runner_code = (
        "import asyncio, hashlib, importlib.util, json, os, sys\n"
        "from pathlib import Path\n"
        f"probe_path = Path({str(PR27_CLOSURE_PROBE)!r})\n"
        f"assert hashlib.sha256(probe_path.read_bytes()).hexdigest() == {EXPECTED_PR27_F01_F04_SHA256!r}\n"
        "spec = importlib.util.spec_from_file_location('p27', probe_path)\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        f"res = asyncio.run(mod._run_f04_expanded_async(Path({str(before_work)!r}), Path({str(catalog)!r})))\n"
        "print(json.dumps(res))\n"
    )
    env_pre = {
        **os.environ,
        "PYTHONPATH": str(pre_worktree / "backend"),
        "NSAD_CONTROL_REPLAY_CATALOG": str(catalog),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NSAD_GATE1_PATH": "Standard",
    }
    proc_before = subprocess.run(
        [sys.executable, "-c", runner_code],
        cwd=str(pre_worktree),
        env=env_pre,
        text=True,
        capture_output=True,
        check=True,
    )
    before_res = json.loads(proc_before.stdout.strip().splitlines()[-1])

    after_work = work / "c1_after_dadbbd0"
    after_work.mkdir(parents=True, exist_ok=True)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    after_res = asyncio.run(pr27._run_f04_expanded_async(after_work, catalog))

    b_cm = before_res["canonical_and_derived_index_corruption_pin_halt_matrix"]
    a_cm = after_res["canonical_and_derived_index_corruption_pin_halt_matrix"]
    b_ind = before_res["post_save_indeterminate_stop_new_pin_refusal"]
    a_ind = after_res["post_save_indeterminate_stop_new_pin_refusal"]

    passed = (
        before_res["pass"] is False
        and b_cm["index_clocks_via_seek_coordinate"]["existing_pin_remaining_rows_yielded"] == 99
        and b_cm["index_clocks_via_manual_save_state"]["existing_pin_remaining_rows_yielded"] == 99
        and b_cm["index_clocks_via_manual_save_state"]["new_http_records_status"] == 200
        and b_ind["post_stop_get_records_http"] == 200
        and after_res["pass"] is True
        and a_cm["index_clocks_via_seek_coordinate"]["existing_pin_remaining_rows_yielded"] == 0
        and a_cm["index_clocks_via_manual_save_state"]["existing_pin_remaining_rows_yielded"] == 0
        and a_cm["index_clocks_via_manual_save_state"]["new_http_records_status"] == 409
        and a_ind["post_stop_get_records_http"] == 409
        and a_ind["post_stop_get_export_http"] == 409
    )
    return {
        "pass": passed,
        "unmodified_probe_sha256": EXPECTED_PR27_F01_F04_SHA256,
        "before_aa53c50": {
            "pass": before_res["pass"],
            "clocks_seek_remaining_rows": b_cm["index_clocks_via_seek_coordinate"][
                "existing_pin_remaining_rows_yielded"
            ],
            "clocks_save_remaining_rows": b_cm["index_clocks_via_manual_save_state"][
                "existing_pin_remaining_rows_yielded"
            ],
            "clocks_save_new_http_records": b_cm["index_clocks_via_manual_save_state"]["new_http_records_status"],
            "indeterminate_new_http_records": b_ind["post_stop_get_records_http"],
        },
        "after_dadbbd0": after_res,
    }


# ---------------------------------------------------------------------------
# Case 2: Existing-pin mid-stream revocation across all channels (`records`,
#         `control`, `events`, suspended HTTP/EXPORT, active WS `1011`)
# ---------------------------------------------------------------------------
async def _suspend_http_stream_and_revoke(storage: Path, catalog: Path, endpoint: str, trigger: str) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    app = create_app(storage)
    runner = app.state.runner
    await runner.start_session("replay-closure")
    await runner.seek(80)
    assert runner.session is not None and runner.session.history is not None
    h = runner.session.history

    route_ep = next(r.endpoint for r in app.routes if getattr(r, "path", "") == endpoint)
    first_body = asyncio.Event()
    release_send = asyncio.Event()
    chunks: list[bytes] = []

    async def slow_send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                chunks.append(body)
            if not first_body.is_set():
                first_body.set()
                await release_send.wait()

    response = await route_ep() if "export" in endpoint else await route_ep(0, None)
    task = asyncio.create_task(response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, slow_send))
    await asyncio.wait_for(first_body.wait(), timeout=10.0)
    readers_while_suspended = runner.readers

    # Trigger clock corruption while stream is paused mid-flight
    with h.index.lock:
        if trigger == "sqlite_drop":
            h.index.db.execute("DROP TABLE clocks")
        else:
            h.index.db.execute("UPDATE clocks SET fid=-999 WHERE engine='phase2' AND idx=0")

    trigger_faulted = False
    try:
        if trigger == "clock_state":
            h.index.clocks["phase2"].state()
        else:
            h.index.clocks["phase2"].coordinate(0)
    except RevisionStateError:
        trigger_faulted = True

    release_send.set()
    stream_revoked = False
    try:
        await asyncio.wait_for(task, timeout=10.0)
    except RevisionStateError:
        stream_revoked = True

    await _drained(runner)
    readers_after = runner.readers
    await runner.stop()
    return {
        "pass": trigger_faulted and stream_revoked and readers_while_suspended == 1 and readers_after == 0,
        "readers_while_suspended": readers_while_suspended,
        "trigger_faulted": trigger_faulted,
        "stream_revoked": stream_revoked,
        "chunks_before_revocation": len(chunks),
        "readers_after": readers_after,
    }


def case_2_clock_corruption_existing_pin_revocation_all_channels(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 2a. Direct `records.snapshot`, `control.snapshot`, `History.events`, and active `/ws` (`1011`)
    channel_results: dict[str, Any] = {}
    for trigger in ("clock_state", "clock_coordinate", "sqlite_drop"):
        st_dir = work / f"c2_direct_{trigger}"
        with _make_client(st_dir) as api:
            runner = api.app.state.runner
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 96}).raise_for_status()
            api.post("/api/session/speed", json={"speed": 16.0}).raise_for_status()
            h = runner.session.history
            rec_pin = h.records.snapshot()
            ctrl_pin = h.control.snapshot()
            ev_pin = h.events(h.parts[-1], "tag_switch", 0, 96)
            assert next(rec_pin)["row"] == 0
            assert next(ctrl_pin)["index"] == 0
            first_ev = next(ev_pin)
            assert first_ev[0] >= 0

            with api.websocket_connect("ws://127.0.0.1:8765/ws") as ws:
                while ws.receive_json()["type"] != "status":
                    pass
                with h.index.lock:
                    if trigger == "sqlite_drop":
                        h.index.db.execute("DROP TABLE clocks")
                    else:
                        h.index.db.execute("UPDATE clocks SET fid=-77 WHERE engine='core' AND idx=0")
                if trigger == "clock_state":
                    assert api.post("/api/checkpoints").status_code == 409
                else:
                    try:
                        h.index.clocks["core"].coordinate(0)
                    except RevisionStateError:
                        pass

                rec_stopped = False
                ctrl_stopped = False
                ev_stopped = False
                try:
                    next(rec_pin)
                except RevisionStateError:
                    rec_stopped = True
                try:
                    list(ctrl_pin)
                except RevisionStateError:
                    ctrl_stopped = True
                try:
                    list(ev_pin)
                except RevisionStateError:
                    ev_stopped = True

                api.portal.call(runner.touch)
                ws_close_code = None
                try:
                    for _ in range(10):
                        ws.receive_json()
                except WebSocketDisconnect as closed:
                    ws_close_code = closed.code

            api.portal.call(_drained, runner)
            st_json = api.get("/api/session").json()
            channel_results[trigger] = {
                "pass": (
                    rec_stopped
                    and ctrl_stopped
                    and ev_stopped
                    and ws_close_code == 1011
                    and st_json["history_access"]["readers"] == 0
                    and st_json["history_access"]["stopped"] is True
                    and bool(st_json["history_access"]["read_fault"])
                ),
                "rec_stopped": rec_stopped,
                "ctrl_stopped": ctrl_stopped,
                "ev_stopped": ev_stopped,
                "ws_close_code": ws_close_code,
                "readers_after": st_json["history_access"]["readers"],
            }

    # 2b. Suspended HTTP / EXPORT ASGI streaming revocation
    suspended_http = {}
    for idx, (ep, trig) in enumerate(
        (
            ("/api/session/records", "clock_state"),
            ("/api/export/records.jsonl", "clock_coordinate"),
            ("/api/export/events.jsonl", "sqlite_drop"),
        )
    ):
        suspended_http[f"{idx}_{trig}"] = asyncio.run(
            _suspend_http_stream_and_revoke(work / f"c2_http_{idx}", catalog, ep, trig)
        )

    passed = all(v["pass"] for v in channel_results.values()) and all(v["pass"] for v in suspended_http.values())
    return {
        "pass": passed,
        "direct_and_ws_channels": channel_results,
        "suspended_http_and_export_streams": suspended_http,
    }


# ---------------------------------------------------------------------------
# Case 3: Admission vs Projection separation, atomicity, monotonic stop
#         accumulation, old-gen pin isolation, RAM `locate` non-bypass,
#         zero post-ownership-loss writes, and diagnostic status endpoints
# ---------------------------------------------------------------------------
def case_3_separation_atomicity_monotonicity_and_generations(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 3a. Old generation `G0` pin survives `G1` index corruption, while `G0` corruption halts `G1` admission
    with _make_client(work / "c3_gen_a") as api:
        runner = api.app.state.runner
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 220}).raise_for_status()
        g0 = runner.session.history
        pin_g0 = g0.records.snapshot()
        assert next(pin_g0)["row"] == 0

        # Backward seek to 205 creates new generation G1
        api.post("/api/session/seek", json={"row": 205}).raise_for_status()
        g1 = runner.session.history
        assert g1 is not g0
        assert g0.admission is g1.admission is runner.revisions.admission
        assert g0.index.projection is not g1.index.projection

        pin_g1 = g1.records.snapshot()
        assert next(pin_g1)["row"] == 0

        # Corrupt G1's clocks -> G1 pin revoked & global Admission closed, BUT healthy G0 pin finishes!
        with g1.index.lock:
            g1.index.db.execute("UPDATE clocks SET fid=-5 WHERE engine='phase2' AND idx=0")
        assert api.post("/api/checkpoints").status_code == 409

        g1_pin_revoked = False
        try:
            next(pin_g1)
        except RevisionStateError:
            g1_pin_revoked = True

        g0_remaining = [r["row"] for r in pin_g0]
        g0_new_pin_refused = False
        try:
            g0.records.snapshot()
        except RevisionStateError:
            g0_new_pin_refused = True

    gen_a_ok = (
        g1_pin_revoked
        and g0_remaining == list(range(1, 220))
        and g0.read_failed is False
        and g1.read_failed is True
        and g0_new_pin_refused
    )

    # Reverse: G0 corruption revokes pin_g0 and closes shared Admission (stopping G1 writes/new pins)
    # while healthy pin_g1 already pinned on G1 finishes!
    with _make_client(work / "c3_gen_b") as api:
        runner = api.app.state.runner
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 220}).raise_for_status()
        g0_b = runner.session.history
        pin_g0_b = g0_b.records.snapshot()
        assert next(pin_g0_b)["row"] == 0
        api.post("/api/session/seek", json={"row": 205}).raise_for_status()
        g1_b = runner.session.history
        pin_g1_b = g1_b.records.snapshot()
        assert next(pin_g1_b)["row"] == 0

        with g0_b.index.lock:
            g0_b.index.db.execute("DELETE FROM offsets WHERE kind='records' AND i=1")
        g0_b_revoked = False
        try:
            next(pin_g0_b)
        except RevisionStateError:
            g0_b_revoked = True

        g1_seek_after_g0_fault = api.post("/api/session/seek", json={"row": 210}).status_code
        g1_b_remaining = [r["row"] for r in pin_g1_b]

    gen_b_ok = (
        g0_b_revoked
        and g0_b.read_failed is True
        and g1_b.failed is True
        and g1_b.read_failed is False
        and g1_seek_after_g0_fault == 409
        and g1_b_remaining == list(range(1, 205))
    )

    # 3b. Monotonic accumulation: write-stop first (pin survives row 1) -> corruption discovered -> pin revoked
    with _make_client(work / "c3_monotonic") as api:
        runner = api.app.state.runner
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 64}).raise_for_status()
        hm = runner.session.history
        pin_m = hm.records.snapshot()
        assert next(pin_m)["row"] == 0

        orig_write = hm._write

        def fail_enospc(fd: int, name: str, data: bytes) -> None:
            raise OSError(errno.ENOSPC, "simulated write stop")

        with patch.object(hm, "_write", side_effect=fail_enospc):
            assert api.post("/api/session/seek", json={"row": 96}).status_code == 409
        assert hm.failed is True and hm.read_failed is False
        # Existing pin still reads row 1 cleanly after pure write-stop
        row1_after_write_stop = next(pin_m)["row"]

        # Now discover corruption on `offsets` (or via Clock.state page check) -> monotonic upgrade to read_failed=True
        with hm.index.lock:
            hm.index.db.execute("UPDATE clocks SET fid=-1 WHERE engine='phase2' AND idx=0")
        # Even though writes are already stopped, Clock.state(pinned) or reading corrupted offsets revokes pin:
        with hm.index.lock:
            hm.index.db.execute("DELETE FROM offsets WHERE kind='records' AND i=2")
        revoked_on_row2 = False
        try:
            next(pin_m)
        except RevisionStateError:
            revoked_on_row2 = True
        assert hm._write == orig_write

    monotonic_ok = (
        row1_after_write_stop == 1
        and revoked_on_row2
        and hm.failed is True
        and hm.read_failed is True
    )

    # 3c. Atomicity of stop vs snapshot under barrier + traceback non-retention GC check
    atomicity_ok = True
    for order in ("stop_then_pin", "pin_then_write_stop"):
        with _make_client(work / f"c3_atom_{order}") as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 32}).raise_for_status()
            ha = api.app.state.runner.session.history
            bar = threading.Barrier(2, timeout=10.0)

            def bg_worker(h_ref: Any = ha, ord_name: str = order, b_ref: threading.Barrier = bar) -> Any:
                b_ref.wait()
                if ord_name == "stop_then_pin":
                    return h_ref.records.snapshot()
                h_ref.admission.stop(PersistenceIndeterminateError("atomic stop"))
                return None

            with ThreadPoolExecutor(max_workers=1) as pool:
                with ha.index.lock:
                    fut = pool.submit(bg_worker)
                    bar.wait()
                    if order == "stop_then_pin":
                        ha.admission.stop(PersistenceIndeterminateError("atomic stop"))
                        pinned = None
                    else:
                        pinned = ha.records.snapshot()
                if order == "stop_then_pin":
                    refused = False
                    try:
                        fut.result(timeout=10.0)
                    except RevisionStateError:
                        refused = True
                    atomicity_ok = atomicity_ok and refused
                else:
                    fut.result(timeout=10.0)
                    assert pinned is not None
                    atomicity_ok = atomicity_ok and ([r["row"] for r in pinned] == list(range(32)))
            atomicity_ok = atomicity_ok and (ha.admission.error.__traceback__ is None)

    # Weakref GC check that Admission.error does not retain History or pin generator
    gc_dir = work / "c3_gc"
    app_gc = create_app(gc_dir)
    asyncio.run(app_gc.state.runner.start_session("replay-closure"))
    asyncio.run(app_gc.state.runner.seek(32))
    h_ref_weak = weakref.ref(app_gc.state.runner.session.history)
    pin_tmp = app_gc.state.runner.session.history.records.snapshot()
    next(pin_tmp)
    pin_weak = weakref.ref(pin_tmp)
    try:
        with app_gc.state.runner.session.history.index.lock:
            app_gc.state.runner.session.history.index.db.execute("DROP TABLE offsets")
        next(pin_tmp)
    except RevisionStateError:
        pass
    adm_ref = app_gc.state.runner.revisions.admission
    del pin_tmp
    app_gc.state.runner.session = None
    app_gc.state.runner._published = None
    asyncio.run(app_gc.state.runner.stop())
    del app_gc
    gc.collect()
    gc_no_retention = (
        adm_ref.error is not None
        and adm_ref.error.__traceback__ is None
        and pin_weak() is None
        and h_ref_weak() is None
    )

    # 3d. Uncommitted RAM Clock.locate diagnostic access cannot bypass commit, save, or publication
    with _make_client(work / "c3_ram_locate") as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 32}).raise_for_status()
        hr = api.app.state.runner.session.history
        clk = hr.index.clocks["phase2"]
        committed_n = hr.index.valid["phase2"]
        pending_idx = clk.append(99999, 999990.0, 32)
        hr.records.append(
            {
                "row": 32,
                "seq": 32,
                "kind": "frame",
                "frame_id": 99999,
                "timestamp": 999990.0,
                "core": {"valid_index": None},
                "phase2": {"valid_index": pending_idx},
                "events": [],
            }
        )
        # Before corruption: Clock.state() refuses uncommitted pending batch!
        state_refused_while_pending = False
        try:
            clk.state()
        except (ValueError, RevisionStateError):
            state_refused_while_pending = True

        # Corrupt SQLite clocks & trigger Projection.invalidate
        with hr.index.lock:
            hr.index.db.execute("UPDATE clocks SET fid=-1 WHERE engine='phase2' AND idx=0")
        committed_refused = False
        try:
            clk.locate(0)
        except RevisionStateError:
            committed_refused = True

        # Diagnostic locate on pre-existing RAM tail returns RAM tuple without touching SQLite
        ram_diag = clk.locate(pending_idx)
        # Verify EVERY commit / append / save / reference / publication path is strictly closed
        bypass_blocked = True
        for fn in (
            lambda: clk.append(100000, 1000000.0, 33),
            lambda: hr.commit(api.app.state.runner.session.history_meta()),
            lambda: clk.state(),
            lambda: hr.index.reference(),
            lambda: hr.records.snapshot(),
            lambda: hr.records[32],
        ):
            raised = False
            try:
                fn()
            except RevisionStateError:
                raised = True
            bypass_blocked = bypass_blocked and raised
        save_http_after = api.post("/api/checkpoints").status_code
        frontier_head_still_32 = hr.frontier["head"] == 32

    ram_non_bypass_ok = (
        state_refused_while_pending
        and committed_refused
        and ram_diag == {"valid_index": committed_n, "frame_id": 99999, "timestamp": 999990.0, "row": 32}
        and bypass_blocked
        and save_http_after == 409
        and frontier_head_still_32
    )

    # 3e. Zero disk writes after OWNERSHIP_LOST + diagnostic endpoints & no-session diagnostic WS preserved
    own_dir = work / "c3_own_store"
    moved_dir = work / "c3_own_moved"
    with _make_client(own_dir) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 32}).raise_for_status()
        api.post("/api/checkpoints").raise_for_status()
        own_dir.rename(moved_dir)
        snap_before = _tree_snapshot(moved_dir)

        st_own = api.get("/api/session")
        sys_own = api.get("/api/system")
        hlth_own = api.get("/api/health")
        ckpts_own = api.get("/api/checkpoints")
        seek_own = api.post("/api/session/seek", json={"row": 64})
        save_own = api.post("/api/checkpoints")
        snap_after = _tree_snapshot(moved_dir)
        old_path_still_absent = not own_dir.exists() and not own_dir.is_symlink()

    # No-session startup stop diagnostic WS (`MISSING` revision.json)
    diag_ws_dir = work / "c3_diag_ws"
    shutil.copytree(moved_dir, diag_ws_dir)
    (diag_ws_dir / "state" / "revision.json").unlink()
    snap_diag_before = _tree_snapshot(diag_ws_dir)
    with _make_client(diag_ws_dir) as api_diag:
        with api_diag.websocket_connect("ws://127.0.0.1:8765/ws") as ws_diag:
            m_hello = ws_diag.receive_json()
            m_status = ws_diag.receive_json()
    snap_diag_after = _tree_snapshot(diag_ws_dir)

    ownership_and_diag_ok = (
        snap_before == snap_after
        and old_path_still_absent
        and st_own.status_code == 200
        and st_own.json()["revision_state"]["status"] == "OWNERSHIP_LOST"
        and sys_own.status_code == 200
        and hlth_own.status_code == 200
        and ckpts_own.status_code == 200
        and len(ckpts_own.json()["checkpoints"]) == 1
        and seek_own.status_code == 409
        and save_own.status_code == 409
        and m_hello["type"] == "hello"
        and m_status["type"] == "status"
        and m_status["revision_state"]["healthy"] is False
        and m_status["revision_state"]["status"] == "MISSING"
        and snap_diag_before == snap_diag_after
    )

    passed = (
        gen_a_ok
        and gen_b_ok
        and monotonic_ok
        and atomicity_ok
        and gc_no_retention
        and ram_non_bypass_ok
        and ownership_and_diag_ok
    )
    return {
        "pass": passed,
        "old_gen_pin_survives_current_gen_corruption": gen_a_ok,
        "old_gen_corruption_closes_global_admission_while_healthy_current_pin_finishes": gen_b_ok,
        "monotonic_write_stop_to_read_fault_revocation": monotonic_ok,
        "stop_vs_snapshot_barrier_atomicity": atomicity_ok,
        "traceback_non_retention_weakref_gc": gc_no_retention,
        "uncommitted_ram_locate_non_bypass": ram_non_bypass_ok,
        "zero_writes_after_ownership_loss_and_diagnostic_status_preserved": ownership_and_diag_ok,
    }


# ---------------------------------------------------------------------------
# Case 4: Post-stop refusal across ALL stop reasons — BOTH latched AND
#         unpolled disk transitions (`発番不信` / `所有権喪失` without prior
#         `GET /api/session`) over real TCP Uvicorn
# ---------------------------------------------------------------------------
async def _raw_http_request(port: int, method: str, path: str, body: str | None = None) -> tuple[str, int, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    if body is None:
        req = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
    else:
        raw_b = body.encode()
        req = (
            f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(raw_b)}\r\nConnection: close\r\n\r\n"
        ).encode() + raw_b
    writer.write(req)
    await writer.drain()
    raw = await reader.read()
    writer.close()
    await writer.wait_closed()
    status_line = raw.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
    parts = status_line.split(" ")
    code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    _, _, payload = raw.partition(b"\r\n\r\n")
    return status_line, code, payload


async def _test_unpolled_real_tcp_case(work: Path, catalog: Path, mode: str) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    root = work / f"c4_tcp_{mode}"
    app = create_app(root)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical")
    srv = uvicorn.Server(cfg)
    srv_task = asyncio.create_task(srv.serve(sockets=[sock]))
    while not srv.started:
        await asyncio.sleep(0.01)

    try:
        _, st_code, _ = await _raw_http_request(port, "POST", "/api/session/start", '{"scenario":"replay-closure"}')
        assert st_code == 200
        # Advance and backward-seek once so rev == 1 (`required_floor >= 1`)
        _, sk1, _ = await _raw_http_request(port, "POST", "/api/session/seek", '{"row":32}')
        assert sk1 == 200
        _, sk2, _ = await _raw_http_request(port, "POST", "/api/session/seek", '{"row":16}')
        assert sk2 == 200

        moved_target = work / f"c4_tcp_{mode}_moved"
        if mode == "revision_unlinked":
            (root / "state" / "revision.json").unlink()
        elif mode == "revision_corrupted":
            (root / "state" / "revision.json").write_text("{corrupt", encoding="utf-8")
        elif mode == "revision_rolled_back":
            (root / "state" / "revision.json").write_text('{"last_rev": 0}', encoding="utf-8")
        elif mode == "ownership_moved_records_first":
            root.rename(moved_target)
        elif mode == "ownership_moved_export_first":
            root.rename(moved_target)
        else:
            raise ValueError(mode)

        # Check direct internal cached read `session.records[0]` BEFORE any HTTP status poll!
        runner = app.state.runner
        assert runner.session is not None and runner.session.history is not None
        internal_cached_read_refused = False
        try:
            _ = runner.session.records[0]
        except RevisionStateError:
            internal_cached_read_refused = True

        endpoints = (
            (
                "/api/export/records.jsonl",
                "/api/session/records",
                "/api/session/control-log",
                "/api/export/events.jsonl",
            )
            if mode == "ownership_moved_export_first"
            else (
                "/api/session/records",
                "/api/session/control-log",
                "/api/export/records.jsonl",
                "/api/export/events.jsonl",
            )
        )
        http_statuses: dict[str, int] = {}
        http_payload_lengths: dict[str, int] = {}
        for ep in endpoints:
            _, code, body_bytes = await _raw_http_request(port, "GET", ep)
            http_statuses[ep] = code
            http_payload_lengths[ep] = len(body_bytes)

        # Inspect latched state right BEFORE calling GET /api/session
        adm_err = runner.revisions.admission.error
        adm_status_before_status_poll = adm_err.status if adm_err else None
        read_fault_after = runner.session.history.index.projection.damage

        _, _, sess_body = await _raw_http_request(port, "GET", "/api/session")
        # Parse chunked or identity JSON if possible
        all_409 = all(c == 409 for c in http_statuses.values())
        expected_no_read_fault = read_fault_after is None
        zero_writes_on_move = True
        if mode.startswith("ownership_moved"):
            zero_writes_on_move = not root.exists() and moved_target.is_dir()

        case_ok = all_409 and internal_cached_read_refused and expected_no_read_fault and zero_writes_on_move
        return {
            "pass": case_ok,
            "http_statuses_without_prior_status_poll": http_statuses,
            "http_payload_lengths": http_payload_lengths,
            "internal_cached_read_refused_without_prior_status_poll": internal_cached_read_refused,
            "admission_status_before_status_poll": adm_status_before_status_poll,
            "spurious_projection_read_fault": read_fault_after,
            "zero_writes_to_old_path": zero_writes_on_move,
            "session_poll_bytes": len(sess_body),
        }
    finally:
        srv.should_exit = True
        await srv_task
        sock.close()


def case_4_post_stop_refusal_latched_and_unpolled(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 4a. Latched stop reasons (including restore & restart POST refusal + WS 1013)
    latched_results: dict[str, Any] = {}
    for reason in ("clock_state", "clock_coordinate", "write_stop", "indeterminate"):
        r_dir = work / f"c4_latched_{reason}"
        with _make_client(r_dir) as api:
            runner = api.app.state.runner
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 32}).raise_for_status()
            c_saved = api.post("/api/checkpoints").raise_for_status().json()["checkpoint_id"]
            h = runner.session.history

            if reason == "clock_state":
                with h.index.lock:
                    h.index.db.execute("UPDATE clocks SET fid=-1 WHERE engine='phase2' AND idx=0")
                assert api.post("/api/checkpoints").status_code == 409
            elif reason == "clock_coordinate":
                with h.index.lock:
                    h.index.db.execute("UPDATE clocks SET fid=-1 WHERE engine='phase2' AND idx=0")
                try:
                    h.index.clocks["phase2"].coordinate(0)
                except RevisionStateError:
                    pass
            elif reason == "write_stop":
                with patch.object(h, "_write", side_effect=OSError(errno.ENOSPC, "disk full")):
                    assert api.post("/api/session/seek", json={"row": 64}).status_code == 409
            elif reason == "indeterminate":
                with patch.object(
                    runner.session,
                    "save_checkpoint",
                    side_effect=PersistenceIndeterminateError("indeterminate after rename"),
                ):
                    assert api.post("/api/checkpoints").status_code == 409

            get_codes = {
                ep: api.get(ep).status_code
                for ep in (
                    "/api/session/records",
                    "/api/session/control-log",
                    "/api/export/records.jsonl",
                    "/api/export/events.jsonl",
                )
            }
            restore_code = api.post(f"/api/checkpoints/{c_saved}/restore").status_code
            with patch.dict(os.environ, {"NSAD_CONTROL_ALLOW_RESTART": "1"}):
                restart_code = api.post("/api/system/restart").status_code

            ws_code = None
            try:
                with api.websocket_connect("ws://127.0.0.1:8765/ws"):
                    pass
            except WebSocketDisconnect as closed:
                ws_code = closed.code

            internal_refused = True
            for fn in (
                lambda h_ref=h: h_ref.records.snapshot(),
                lambda h_ref=h: h_ref.control.snapshot(),
                lambda h_ref=h: h_ref.records[0],
                lambda h_ref=h: h_ref.iterate("records", 0, 1),
                lambda h_ref=h: h_ref.page(h_ref.parts[-1], 0, 4),
                lambda h_ref=h: list(h_ref.events(h_ref.parts[-1], "tag_switch", 0, 32)),
                lambda h_ref=h: h_ref.index.reference(),
            ):
                ok = False
                try:
                    fn()
                except RevisionStateError:
                    ok = True
                internal_refused = internal_refused and ok

            latched_results[reason] = {
                "pass": (
                    all(v == 409 for v in get_codes.values())
                    and restore_code == 409
                    and restart_code == 409
                    and ws_code == 1013
                    and internal_refused
                ),
                "http_get_codes": get_codes,
                "restore_post_code": restore_code,
                "restart_post_code": restart_code,
                "ws_close_code": ws_code,
                "internal_refused": internal_refused,
            }

    # 4b. Unpolled disk transitions (`発番不信` & `所有権喪失` WITHOUT a prior `GET /api/session` poll!)
    # Also test new WS behavior on unpolled `revision_unlinked`
    ws_unpolled_dir = work / "c4_ws_unpolled_rev"
    ws_unpolled_code = None
    ws_unpolled_accepted_and_sent_hello = False
    with _make_client(ws_unpolled_dir) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 16}).raise_for_status()
        (ws_unpolled_dir / "state" / "revision.json").unlink()
        try:
            with api.websocket_connect("ws://127.0.0.1:8765/ws") as ws:
                msg0 = ws.receive_json()
                ws_unpolled_accepted_and_sent_hello = msg0.get("type") == "hello"
                while True:
                    ws.receive_json()
        except WebSocketDisconnect as closed:
            ws_unpolled_code = closed.code

    unpolled_tcp: dict[str, Any] = {}
    for mode in (
        "revision_unlinked",
        "revision_corrupted",
        "revision_rolled_back",
        "ownership_moved_records_first",
        "ownership_moved_export_first",
    ):
        unpolled_tcp[mode] = asyncio.run(_test_unpolled_real_tcp_case(work, catalog, mode))

    latched_all_ok = all(v["pass"] for v in latched_results.values())
    unpolled_ws_ok = (ws_unpolled_code == 1013) and (not ws_unpolled_accepted_and_sent_hello)
    unpolled_tcp_ok = all(v["pass"] for v in unpolled_tcp.values())

    return {
        "pass": latched_all_ok and unpolled_ws_ok and unpolled_tcp_ok,
        "latched_stop_reasons": latched_results,
        "unpolled_ws_on_missing_revision": {
            "pass": unpolled_ws_ok,
            "close_code": ws_unpolled_code,
            "accepted_and_sent_hello_before_rejection": ws_unpolled_accepted_and_sent_hello,
        },
        "unpolled_real_tcp_disk_transitions": unpolled_tcp,
    }


def run_probe_f05(work_dir: Path, pre_worktree: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    pr27 = _load_pr27_probe()
    fs_type = pr27.detect_fs_type(work_dir)
    catalog = pr27.prepare_closure_catalog(work_dir)

    cases = {
        "unmodified_pr27_f05_before_vs_after": case_1_unmodified_pr27_f05_before_vs_after(
            work_dir, catalog, pre_worktree
        ),
        "clock_corruption_existing_pin_revocation_all_channels": (
            case_2_clock_corruption_existing_pin_revocation_all_channels(work_dir, catalog)
        ),
        "admission_projection_separation_atomicity_monotonicity_and_generations": (
            case_3_separation_atomicity_monotonicity_and_generations(work_dir, catalog)
        ),
        "post_stop_refusal_latched_and_unpolled_disk_transitions": (
            case_4_post_stop_refusal_latched_and_unpolled(work_dir, catalog)
        ),
    }
    failed = [k for k, v in cases.items() if not v.get("pass")]
    return {
        "area": "CP3-S2-CLOSURE-F05-ADMISSION-PROJECTION",
        "backing_filesystem": fs_type,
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
        "--pre-worktree",
        type=Path,
        required=True,
        help="Detached git worktree at pre-fix commit aa53c505c4c86dbde49af10c3750b16989845c45",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            REPO_ROOT
            / "docs"
            / "qa"
            / "independent-control-p3-1-stage2-f05-f06"
            / "raw"
            / "closure_f05_admission_projection.json"
        ),
        help="Output JSON path",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = run_probe_f05(args.work_dir.resolve(), args.pre_worktree.resolve())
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
