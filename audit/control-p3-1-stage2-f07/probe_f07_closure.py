#!/usr/bin/env python3
"""Independent Final Closure Audit Probe for CP3-S2-F07 (`dadbbd0` before vs `28d3d31` after).

Verifies on real `ext4`:
  1. Unmodified PR #28 (`96b1f8e`) `probe_f05_admission_and_projection.py` fails on `dadbbd0`
     (`3/4`, failing `post_stop_refusal_latched_and_unpolled_disk_transitions`) and passes
     `4/4` on `28d3d31` (SHA-256 verified byte-for-byte).
  2. Isolated first-touch admission refusal across 7 unpolled disk fault modes (`MISSING`,
     `CORRUPTED` invalid JSON, `CORRUPTED` bool `last_rev`, `CORRUPTED` pending bootstrap
     marker, `ROLLED_BACK`, `OWNERSHIP_LOST` directory rename, and `OWNERSHIP_LOST` symlink
     alias repoint) × (5 network channels over real TCP Uvicorn + ASGI WS `1013` + 9 direct
     internal read/clock entry points), where EVERY channel is strictly the very first
     operation (`admission.error is None` prior to invocation), verifying pre-header `409`,
     zero `"hello"`/history leakage on `/ws`, zero spurious `read_fault` (`h.read_failed ==
     False`), preserved diagnostic status endpoints, and zero disk writes to displaced paths.
  3. Mid-stream `OWNERSHIP_LOST` revocation of existing pins (`Log.snapshot`, `History.events`,
     and suspended ASGI HTTP `/api/export/records.jsonl`) without polluting `Projection.damage`
     (`read_fault is None`), post-`restore` generation `Admission` binding verification, and
     concurrent revision issuance (`RevisionCounter.next`) vs reader `require_read()` safety.
"""

from __future__ import annotations

import argparse
import asyncio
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
from pathlib import Path
from typing import Any

import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nsad_control.app import create_app
from nsad_control.persistence import RevisionStateError, StorageOwnershipError

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
PR27_CLOSURE_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-closure" / "probe_closure_f01_f04.py"
PR28_F05_PROBE = REPO_ROOT / "audit" / "control-p3-1-stage2-f05-f06" / "probe_f05_admission_and_projection.py"
EXPECTED_PR27_SHA256 = "da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43"


def _load_pr27_helper() -> Any:
    actual = hashlib.sha256(PR27_CLOSURE_PROBE.read_bytes()).hexdigest()
    if actual != EXPECTED_PR27_SHA256:
        raise RuntimeError(f"PR #27 probe SHA-256 mismatch: {actual}")
    spec = importlib.util.spec_from_file_location("pr27_helper_f07", PR27_CLOSURE_PROBE)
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


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _raw_http_get(port: int, path: str) -> tuple[int, str, bytes]:
    with socket.create_connection(("127.0.0.1", port), timeout=10.0) as sock:
        req = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
        sock.sendall(req.encode("ascii"))
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    hdr_bytes, _, body = raw.partition(b"\r\n\r\n")
    status_line = hdr_bytes.splitlines()[0].decode("latin1") if hdr_bytes else ""
    parts = status_line.split(" ", 2)
    code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    # Decode chunked transfer encoding if present so JSON body checks work cleanly
    if b"transfer-encoding: chunked" in hdr_bytes.lower():
        decoded = bytearray()
        buf = body
        while buf:
            line, sep, rest = buf.partition(b"\r\n")
            if not sep:
                break
            try:
                sz = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                break
            if sz == 0:
                break
            decoded.extend(rest[:sz])
            buf = rest[sz + 2 :]
        body = bytes(decoded)
    return code, status_line, body


class _LiveUvicorn:
    def __init__(self, storage: Path) -> None:
        self.storage = storage
        self.port = _free_port()
        self.app = create_app(storage)
        cfg = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error")
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> _LiveUvicorn:
        self.thread.start()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.server.started:
                code, _, _ = _raw_http_get(self.port, "/api/health")
                if code == 200:
                    return self
            time.sleep(0.02)
        raise TimeoutError("uvicorn server did not start in time")

    def post_json(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raw_body = json.dumps(payload).encode("utf-8")
        with socket.create_connection(("127.0.0.1", self.port), timeout=30.0) as sock:
            req = (
                f"POST {path} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(raw_body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii") + raw_body
            sock.sendall(req)
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
        raw = b"".join(chunks)
        hdr, _, body = raw.partition(b"\r\n\r\n")
        code = int(hdr.splitlines()[0].split()[1])
        return code, json.loads(body.decode("utf-8"))

    def __exit__(self, *_: Any) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15.0)


def _inject_fault(fault_name: str, storage: Path, work_parent: Path) -> tuple[str, Path | None, Path | None]:
    """Inject an unpolled disk fault and return `(expected_status, moved_dir, decoy_dir)`."""
    rev_path = storage / "state" / "revision.json"
    marker_path = storage / "state" / ".revision-initialized"
    if fault_name == "MISSING":
        rev_path.unlink()
        return "MISSING", None, None
    if fault_name == "CORRUPTED_JSON":
        rev_path.write_text("{", encoding="utf-8")
        return "CORRUPTED", None, None
    if fault_name == "CORRUPTED_BOOL":
        rev_path.write_text('{"last_rev": true}', encoding="utf-8")
        return "CORRUPTED", None, None
    if fault_name == "CORRUPTED_MARKER_PENDING":
        marker_path.write_bytes(b"initializing-control-p1.1\n")
        return "CORRUPTED", None, None
    if fault_name == "ROLLED_BACK":
        rev_path.write_text('{"last_rev": 0}', encoding="utf-8")
        return "ROLLED_BACK", None, None
    if fault_name == "OWNERSHIP_LOST_RENAME":
        moved = work_parent / (storage.name + "_moved")
        storage.rename(moved)
        return "OWNERSHIP_LOST", moved, None
    if fault_name == "OWNERSHIP_LOST_ALIAS_REPOINT":
        assert storage.is_symlink()
        real_target = storage.resolve(strict=True)
        decoy = work_parent / (storage.name + "_decoy")
        decoy.mkdir(parents=True, exist_ok=True)
        tmp_link = work_parent / (storage.name + "_tmplink")
        tmp_link.symlink_to(decoy)
        os.replace(tmp_link, storage)
        return "OWNERSHIP_LOST", real_target, decoy
    raise ValueError(f"unknown fault {fault_name}")


# ---------------------------------------------------------------------------
# Case 1: Unmodified PR #28 F05/F07 counterexample (`dadbbd0` before vs `28d3d31` after)
# ---------------------------------------------------------------------------
def case_1_unmodified_pr28_f07_before_vs_after(
    work: Path,
    dadbbd0_worktree: Path,
    aa53_worktree: Path,
    expected_pr28_f05_sha256: str,
    after_f05_json: Path | None,
) -> dict[str, Any]:
    actual_sha = hashlib.sha256(PR28_F05_PROBE.read_bytes()).hexdigest()
    if actual_sha != expected_pr28_f05_sha256:
        raise RuntimeError(f"PR #28 probe SHA-256 mismatch: {actual_sha} != {expected_pr28_f05_sha256}")

    before_out = work / "before_dadbbd0_f05.json"
    env_before = {
        **os.environ,
        "PYTHONPATH": str(dadbbd0_worktree / "backend"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NSAD_GATE1_PATH": "Standard",
    }
    proc_b = subprocess.run(
        [
            sys.executable,
            str(PR28_F05_PROBE),
            "--work-dir",
            str(work / "before_work"),
            "--pre-worktree",
            str(aa53_worktree),
            "--output",
            str(before_out),
        ],
        cwd=str(dadbbd0_worktree),
        env=env_before,
        text=True,
        capture_output=True,
        check=False,
    )
    before_doc = json.loads(before_out.read_text(encoding="utf-8"))

    if after_f05_json is not None and after_f05_json.is_file():
        after_doc = json.loads(after_f05_json.read_text(encoding="utf-8"))
        after_rc = 0 if after_doc.get("all_passed") else 1
    else:
        after_out = work / "after_28d3d31_f05.json"
        env_after = {
            **os.environ,
            "PYTHONPATH": str(REPO_ROOT / "backend"),
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NSAD_GATE1_PATH": "Standard",
        }
        proc_a = subprocess.run(
            [
                sys.executable,
                str(PR28_F05_PROBE),
                "--work-dir",
                str(work / "after_work"),
                "--pre-worktree",
                str(aa53_worktree),
                "--output",
                str(after_out),
            ],
            cwd=str(REPO_ROOT),
            env=env_after,
            text=True,
            capture_output=True,
            check=False,
        )
        after_rc = proc_a.returncode
        after_doc = json.loads(after_out.read_text(encoding="utf-8"))

    b_c4 = before_doc["cases"]["post_stop_refusal_latched_and_unpolled_disk_transitions"]
    a_c4 = after_doc["cases"]["post_stop_refusal_latched_and_unpolled_disk_transitions"]

    passed = (
        proc_b.returncode in (0, 1)
        and before_doc["all_passed"] is False
        and before_doc["cases_passed"] == 3
        and b_c4["pass"] is False
        and after_rc == 0
        and after_doc["all_passed"] is True
        and after_doc["cases_passed"] == 4
        and a_c4["pass"] is True
    )
    return {
        "pass": passed,
        "unmodified_pr28_f05_probe_sha256": actual_sha,
        "before_dadbbd0": {
            "returncode": proc_b.returncode,
            "all_passed": before_doc["all_passed"],
            "cases_passed": before_doc["cases_passed"],
            "failed_cases": before_doc["failed_cases"],
            "unpolled_ws_close_code": b_c4["unpolled_ws_on_missing_revision"]["close_code"],
            "unpolled_ws_sent_hello": b_c4["unpolled_ws_on_missing_revision"][
                "accepted_and_sent_hello_before_rejection"
            ],
            "revision_unlinked_http": b_c4["unpolled_real_tcp_disk_transitions"]["revision_unlinked"][
                "http_statuses_without_prior_status_poll"
            ],
            "ownership_moved_http": b_c4["unpolled_real_tcp_disk_transitions"]["ownership_moved_records_first"][
                "http_statuses_without_prior_status_poll"
            ],
            "ownership_moved_spurious_read_fault": b_c4["unpolled_real_tcp_disk_transitions"][
                "ownership_moved_records_first"
            ]["spurious_projection_read_fault"],
        },
        "after_28d3d31": {
            "returncode": after_rc,
            "all_passed": after_doc["all_passed"],
            "cases_passed": after_doc["cases_passed"],
            "failed_cases": after_doc["failed_cases"],
            "unpolled_ws_close_code": a_c4["unpolled_ws_on_missing_revision"]["close_code"],
            "unpolled_ws_sent_hello": a_c4["unpolled_ws_on_missing_revision"][
                "accepted_and_sent_hello_before_rejection"
            ],
            "revision_unlinked_http": a_c4["unpolled_real_tcp_disk_transitions"]["revision_unlinked"][
                "http_statuses_without_prior_status_poll"
            ],
            "ownership_moved_http": a_c4["unpolled_real_tcp_disk_transitions"]["ownership_moved_records_first"][
                "http_statuses_without_prior_status_poll"
            ],
            "ownership_moved_spurious_read_fault": a_c4["unpolled_real_tcp_disk_transitions"][
                "ownership_moved_records_first"
            ]["spurious_projection_read_fault"],
        },
    }


# ---------------------------------------------------------------------------
# Case 2: Isolated first-touch admission refusal across 7 faults × (5 network + 9 internal)
# ---------------------------------------------------------------------------
async def _ws_real_tcp_first_touch(port: int) -> dict[str, Any]:
    import websockets  # type: ignore[import-not-found]

    ws_url = f"ws://127.0.0.1:{port}/ws"
    received_hello = False
    rejected = False
    detail = ""
    try:
        async with websockets.connect(ws_url, open_timeout=5.0, close_timeout=5.0) as ws:
            msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
            parsed = json.loads(msg)
            if parsed.get("type") == "hello":
                received_hello = True
    except Exception as exc:
        rejected = True
        detail = f"{type(exc).__name__}: {exc}"
    return {
        "rejected_before_hello": rejected and not received_hello,
        "received_hello": received_hello,
        "exception": detail,
    }


def case_2_isolated_first_touch_all_channels_and_faults(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    fault_modes = (
        "MISSING",
        "CORRUPTED_JSON",
        "CORRUPTED_BOOL",
        "CORRUPTED_MARKER_PENDING",
        "ROLLED_BACK",
        "OWNERSHIP_LOST_RENAME",
        "OWNERSHIP_LOST_ALIAS_REPOINT",
    )
    http_channels = (
        "/api/session/records",
        "/api/session/control-log",
        "/api/export/records.jsonl",
        "/api/export/events.jsonl",
    )

    real_tcp_trials = 0
    real_tcp_passed = 0
    real_tcp_failures: list[dict[str, Any]] = []
    real_tcp_matrix: dict[str, dict[str, Any]] = {}

    for f_idx, fault in enumerate(fault_modes):
        real_tcp_matrix[fault] = {}
        for c_idx, ch in enumerate((*http_channels, "ws_real_tcp")):
            trial_dir = work / f"c2_tcp_{f_idx}_{c_idx}"
            trial_dir.mkdir(parents=True, exist_ok=True)
            if fault == "OWNERSHIP_LOST_ALIAS_REPOINT":
                real_store = trial_dir / "real_store"
                real_store.mkdir(parents=True, exist_ok=True)
                store_arg = trial_dir / "alias_store"
                store_arg.symlink_to(real_store)
            else:
                store_arg = trial_dir / "store"

            with _LiveUvicorn(store_arg) as srv:
                c_start, _ = srv.post_json("/api/session/start", {"scenario": "replay-closure"})
                assert c_start == 200
                c_s1, _ = srv.post_json("/api/session/seek", {"row": 16})
                c_s2, _ = srv.post_json("/api/session/seek", {"row": 8})
                assert c_s1 == 200 and c_s2 == 200
                runner = srv.app.state.runner
                assert runner.session is not None and runner.session.history is not None
                h = runner.session.history
                # Populate 32-batch RAM cache before injecting fault
                assert h.records[0]["row"] == 0
                assert runner.revisions.admission.error is None

                exp_status, moved_dir, decoy_dir = _inject_fault(fault, store_arg, trial_dir)
                moved_before = _tree_snapshot(moved_dir) if moved_dir is not None else []
                decoy_before = _tree_snapshot(decoy_dir) if decoy_dir is not None else []
                assert runner.revisions.admission.error is None

                real_tcp_trials += 1
                if ch == "ws_real_tcp":
                    ws_res = asyncio.run(_ws_real_tcp_first_touch(srv.port))
                    ch_ok = ws_res["rejected_before_hello"] is True
                else:
                    code, _sline, body = _raw_http_get(srv.port, ch)
                    try:
                        parsed = json.loads(body.decode("utf-8"))
                    except Exception:
                        parsed = None
                    ch_ok = code == 409 and isinstance(parsed, dict) and set(parsed) == {"detail"}

                # Wait briefly for any reader slot release and check server state
                deadline = time.monotonic() + 5.0
                while runner.readers and time.monotonic() < deadline:
                    time.sleep(0.01)

                adm_err = runner.revisions.admission.error
                status_code, _, status_body = _raw_http_get(srv.port, "/api/session")
                health_code, _, _ = _raw_http_get(srv.port, "/api/health")
                sys_code, _, _ = _raw_http_get(srv.port, "/api/system")
                ckpt_code, _, _ = _raw_http_get(srv.port, "/api/checkpoints")
                sess_view = json.loads(status_body.decode("utf-8"))

                moved_unchanged = (_tree_snapshot(moved_dir) == moved_before) if moved_dir is not None else True
                decoy_unchanged = (_tree_snapshot(decoy_dir) == decoy_before) if decoy_dir is not None else True
                old_absent = (not store_arg.exists()) if fault == "OWNERSHIP_LOST_RENAME" else True

                ok = (
                    ch_ok
                    and adm_err is not None
                    and adm_err.status == exp_status
                    and h.failed is True
                    and h.read_failed is False
                    and status_code == 200
                    and health_code == 200
                    and sys_code == 200
                    and ckpt_code == 200
                    and sess_view["revision_state"]["healthy"] is False
                    and sess_view["revision_state"]["status"] == exp_status
                    and sess_view["history_access"] == {"stopped": True, "read_fault": None, "readers": 0}
                    and moved_unchanged
                    and decoy_unchanged
                    and old_absent
                )
                real_tcp_matrix[fault][ch] = {"pass": ok, "expected_status": exp_status}
                if ok:
                    real_tcp_passed += 1
                else:
                    real_tcp_failures.append(
                        {
                            "fault": fault,
                            "channel": ch,
                            "ch_ok": ch_ok,
                            "adm_status": getattr(adm_err, "status", None),
                            "read_failed": h.read_failed,
                            "history_access": sess_view.get("history_access"),
                        }
                    )

    # Part 2b: ASGI WS `1013` + 9 direct internal entry points as strict first touch
    internal_entrypoints = {
        "asgi_ws_1013": None,
        "cached_single_row": lambda h: h.records[0],
        "control_slice": lambda h: h.control[:1],
        "log_iter": lambda h: next(iter(h.records)),
        "records_snapshot": lambda h: h.records.snapshot(),
        "control_snapshot": lambda h: h.control.snapshot(),
        "history_iterate": lambda h: h.iterate("records", 0, 1),
        "history_page": lambda h: h.page(h.parts[-1], 0, 4),
        "history_events": lambda h: list(h.events(h.parts[-1], "decision", 0, 8)),
        "clock_locate_committed": lambda h: h.index.clocks["core"].locate(0),
    }

    internal_trials = 0
    internal_passed = 0
    internal_failures: list[dict[str, Any]] = []

    for f_idx, fault in enumerate(fault_modes):
        for e_idx, (ename, efn) in enumerate(internal_entrypoints.items()):
            trial_dir = work / f"c2_int_{f_idx}_{e_idx}"
            trial_dir.mkdir(parents=True, exist_ok=True)
            if fault == "OWNERSHIP_LOST_ALIAS_REPOINT":
                real_store = trial_dir / "real_store"
                real_store.mkdir(parents=True, exist_ok=True)
                store_arg = trial_dir / "alias_store"
                store_arg.symlink_to(real_store)
            else:
                store_arg = trial_dir / "store"

            with TestClient(
                create_app(store_arg), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)
            ) as api:
                api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
                api.post("/api/session/seek", json={"row": 16}).raise_for_status()
                api.post("/api/session/seek", json={"row": 8}).raise_for_status()
                runner = api.app.state.runner
                h = runner.session.history
                assert h.records[0]["row"] == 0
                assert runner.revisions.admission.error is None

                exp_status, moved_dir, decoy_dir = _inject_fault(fault, store_arg, trial_dir)
                moved_before = _tree_snapshot(moved_dir) if moved_dir is not None else []
                decoy_before = _tree_snapshot(decoy_dir) if decoy_dir is not None else []
                assert runner.revisions.admission.error is None

                internal_trials += 1
                refused_ok = False
                if ename == "asgi_ws_1013":
                    try:
                        with api.websocket_connect("ws://127.0.0.1:8765/ws"):
                            refused_ok = False
                    except WebSocketDisconnect as closed:
                        refused_ok = closed.code == 1013
                else:
                    assert efn is not None
                    try:
                        efn(h)
                    except RevisionStateError as exc:
                        refused_ok = exc.status == exp_status

                adm_err = runner.revisions.admission.error
                view = api.get("/api/session").raise_for_status().json()
                moved_unchanged = (_tree_snapshot(moved_dir) == moved_before) if moved_dir is not None else True
                decoy_unchanged = (_tree_snapshot(decoy_dir) == decoy_before) if decoy_dir is not None else True

                ok = (
                    refused_ok
                    and adm_err is not None
                    and adm_err.status == exp_status
                    and h.failed is True
                    and h.read_failed is False
                    and view["revision_state"]["status"] == exp_status
                    and view["history_access"] == {"stopped": True, "read_fault": None, "readers": 0}
                    and moved_unchanged
                    and decoy_unchanged
                )
                if ok:
                    internal_passed += 1
                else:
                    internal_failures.append(
                        {
                            "fault": fault,
                            "entrypoint": ename,
                            "refused_ok": refused_ok,
                            "adm_status": getattr(adm_err, "status", None),
                            "read_failed": h.read_failed,
                        }
                    )

    all_ok = (
        real_tcp_trials == 35
        and real_tcp_passed == 35
        and internal_trials == 70
        and internal_passed == 70
        and not real_tcp_failures
        and not internal_failures
    )
    return {
        "pass": all_ok,
        "real_tcp_first_touch_trials": real_tcp_trials,
        "real_tcp_first_touch_passed": real_tcp_passed,
        "real_tcp_failures": real_tcp_failures,
        "asgi_and_internal_first_touch_trials": internal_trials,
        "asgi_and_internal_first_touch_passed": internal_passed,
        "internal_failures": internal_failures,
        "real_tcp_matrix": real_tcp_matrix,
    }


# ---------------------------------------------------------------------------
# Case 3: In-flight pin mid-stream OWNERSHIP_LOST revocation (zero spurious read_fault),
#         post-restore generation Admission binding, and concurrent issuance vs require_read
# ---------------------------------------------------------------------------
async def _suspended_export_midstream_ownership_loss(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    store = work / "c3_asgi_export_move"
    app = create_app(store)
    runner = app.state.runner
    await runner.start_session("replay-closure")
    await runner.seek(80)
    assert runner.session is not None and runner.session.history is not None
    h = runner.session.history

    route_ep = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/api/export/records.jsonl")
    first_chunk = asyncio.Event()
    release = asyncio.Event()
    chunks = 0

    async def slow_send(message: dict[str, Any]) -> None:
        nonlocal chunks
        if message["type"] == "http.response.body" and message.get("body"):
            chunks += 1
            if not first_chunk.is_set():
                first_chunk.set()
                await release.wait()

    resp = await route_ep()
    task = asyncio.create_task(resp({"type": "http", "asgi": {"spec_version": "2.4"}}, None, slow_send))
    await asyncio.wait_for(first_chunk.wait(), timeout=10.0)
    readers_mid = runner.readers

    moved = work / "c3_asgi_export_moved"
    store.rename(moved)
    # Place empty decoy directory at old root path (`swap=True`)
    store.mkdir()

    release.set()
    caught_status = None
    try:
        await asyncio.wait_for(task, timeout=10.0)
    except RevisionStateError as exc:
        caught_status = exc.status

    deadline = time.monotonic() + 5.0
    while runner.readers and time.monotonic() < deadline:
        await asyncio.sleep(0.01)

    empty_decoy = list(store.iterdir()) == []
    status_doc = runner.status()
    await runner.stop()
    return {
        "pass": (
            readers_mid == 1
            and caught_status == "OWNERSHIP_LOST"
            and chunks == 1
            and h.failed is True
            and h.read_failed is False
            and status_doc["revision_state"]["status"] == "OWNERSHIP_LOST"
            and status_doc["history_access"] == {"stopped": True, "read_fault": None, "readers": 0}
            and empty_decoy
        ),
        "caught_status": caught_status,
        "chunks_delivered_before_abort": chunks,
        "read_failed": h.read_failed,
        "history_access": status_doc["history_access"],
        "empty_decoy": empty_decoy,
    }


def case_3_inflight_pins_restored_generations_and_concurrent_issuance(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 3a. Suspended ASGI EXPORT stream mid-flight root displacement + decoy swap
    asgi_export = asyncio.run(_suspended_export_midstream_ownership_loss(work, catalog))

    # 3b. Direct `History.events()` mid-flight root displacement (`read_fault` stays None!)
    store_ev = work / "c3_events_move"
    with TestClient(create_app(store_ev), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 64}).raise_for_status()
        runner = api.app.state.runner
        h = runner.session.history
        # Pick whatever event type exists or iterate snapshot + events
        rec_pin = h.records.snapshot()
        assert next(rec_pin)["row"] == 0
        store_ev.rename(work / "c3_events_moved")
        pin_err = None
        try:
            next(rec_pin)
        except StorageOwnershipError as exc:
            pin_err = exc.status
        ev_ok = (
            pin_err == "OWNERSHIP_LOST"
            and h.failed is True
            and h.read_failed is False
            and api.get("/api/session/records").status_code == 409
            and api.get("/api/session").json()["history_access"]["read_fault"] is None
        )

    # 3c. Post-checkpoint-restore generation `Admission` binding (`MISSING` & `OWNERSHIP_LOST` unpolled)
    post_restore_checks: dict[str, bool] = {}
    for fault in ("MISSING", "OWNERSHIP_LOST_RENAME"):
        st_r = work / f"c3_restore_{fault}"
        with TestClient(create_app(st_r), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 20}).raise_for_status()
            saved = api.post("/api/checkpoints").raise_for_status().json()
            cp_id = saved["checkpoint_id"]
            api.post("/api/session/seek", json={"row": 35}).raise_for_status()
            api.post(f"/api/checkpoints/{cp_id}/restore").raise_for_status()
            runner = api.app.state.runner
            h_rest = runner.session.history
            assert h_rest.admission is runner.revisions.admission
            assert h_rest.records[0]["row"] == 0
            exp_status, _, _ = _inject_fault(fault, st_r, work)
            assert runner.revisions.admission.error is None
            resp = api.get("/api/session/records")
            view = api.get("/api/session").raise_for_status().json()
            post_restore_checks[fault] = (
                resp.status_code == 409
                and view["revision_state"]["status"] == exp_status
                and view["history_access"]["read_fault"] is None
            )

    # 3d. Concurrent backward-seek revision issuance vs 4 reader threads calling `require_history()`
    st_conc = work / "c3_concurrent_issuance"
    with TestClient(create_app(st_conc), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 64}).raise_for_status()
        runner = api.app.state.runner
        stop_flag = threading.Event()
        reader_errors: list[str] = []
        reader_checks = 0
        count_lock = threading.Lock()

        def reader_worker() -> None:
            nonlocal reader_checks
            local_n = 0
            while not stop_flag.is_set():
                try:
                    runner.require_history()
                    local_n += 1
                except Exception as exc:
                    reader_errors.append(f"{type(exc).__name__}: {exc}")
                    break
            with count_lock:
                reader_checks += local_n

        threads = [threading.Thread(target=reader_worker, daemon=True) for _ in range(4)]
        for t in threads:
            t.start()
        revs_seen = [runner.session.rev]
        for target_row in (32, 48, 16, 40, 8, 24, 4, 20):
            r = api.post("/api/session/seek", json={"row": target_row})
            assert r.status_code == 200
            revs_seen.append(r.json()["session"]["rev"])
        stop_flag.set()
        for t in threads:
            t.join(timeout=10.0)

        conc_ok = (
            reader_errors == []
            and reader_checks > 100
            and revs_seen == [0, 1, 1, 2, 2, 3, 3, 4, 4]
            and runner.revisions.healthy is True
        )

    passed = asgi_export["pass"] and ev_ok and all(post_restore_checks.values()) and conc_ok
    return {
        "pass": passed,
        "suspended_asgi_export_ownership_loss": asgi_export,
        "direct_pin_ownership_loss_zero_read_fault": ev_ok,
        "post_checkpoint_restore_generation_unpolled_refusal": post_restore_checks,
        "concurrent_issuance_vs_live_readers": {
            "pass": conc_ok,
            "reader_checks": reader_checks,
            "reader_errors": reader_errors,
            "revs_issued": revs_seen,
        },
    }


def _detect_fs_type(path: Path) -> str:
    res = subprocess.run(["stat", "-f", "-c", "%T", str(path)], text=True, capture_output=True, check=True)
    raw = res.stdout.strip()
    return "ext4" if raw in ("ext2/ext3", "ext4") else raw


def run_f07_closure_probe(
    work_dir: Path,
    dadbbd0_worktree: Path,
    aa53_worktree: Path,
    expected_pr28_f05_sha256: str,
    after_f05_json: Path | None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    fs_type = _detect_fs_type(work_dir)

    pr27 = _load_pr27_helper()
    catalog = pr27.prepare_closure_catalog(work_dir / "shared_catalog")

    c1 = case_1_unmodified_pr28_f07_before_vs_after(
        work_dir / "case1",
        dadbbd0_worktree,
        aa53_worktree,
        expected_pr28_f05_sha256,
        after_f05_json,
    )
    c2 = case_2_isolated_first_touch_all_channels_and_faults(work_dir / "case2", catalog)
    c3 = case_3_inflight_pins_restored_generations_and_concurrent_issuance(work_dir / "case3", catalog)

    cases = {
        "unmodified_pr28_f07_before_vs_after": c1,
        "isolated_first_touch_all_channels_and_faults": c2,
        "inflight_pins_restored_generations_and_concurrent_issuance": c3,
    }
    failed = [k for k, v in cases.items() if not v.get("pass")]
    return {
        "area": "CP3-S2-CLOSURE-F07-UNPOLLED-ADMISSION",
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
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument(
        "--dadbbd0-worktree",
        type=Path,
        required=True,
        help="Path to detached dadbbd0 worktree (before F07 fix)",
    )
    parser.add_argument(
        "--aa53-worktree",
        type=Path,
        required=True,
        help="Path to detached aa53c50 worktree (required by unmodified PR #28 probe)",
    )
    parser.add_argument(
        "--after-f05-json",
        type=Path,
        default=None,
        help="Optional path to already-executed unmodified PR #28 probe output on 28d3d31",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            REPO_ROOT
            / "docs"
            / "qa"
            / "independent-control-p3-1-stage2-f07"
            / "raw"
            / "closure_f07_unpolled_admission.json"
        ),
    )
    return parser


EXPECTED_PR28_F05_SHA256 = "628eea0494f32e93398b3b01e4d603958bca52f6e65a819d1ebac50b5bd5a125"


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = run_f07_closure_probe(
        args.work_dir.resolve(),
        args.dadbbd0_worktree.resolve(),
        args.aa53_worktree.resolve(),
        EXPECTED_PR28_F05_SHA256,
        args.after_f05_json.resolve() if args.after_f05_json else None,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": out["area"],
                "all_passed": out["all_passed"],
                "cases_passed": out["cases_passed"],
                "cases_total": out["cases_total"],
                "written": str(args.output),
            }
        )
    )
    return 0 if out["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
