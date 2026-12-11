#!/usr/bin/env python3
"""Independent QA-F3 & QA-H real-data HTTP replay, cold-boot restore, RSS progression, and WS resync auditor.

Spawns real independent OS backend processes (`python -m uvicorn nsad_control.app:create_app --factory`)
against real ext4 catalogue and storage directories.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from websockets.sync.client import connect as ws_connect

REPO_ROOT = Path(__file__).resolve().parents[2]


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def read_proc_rss_kib(pid: int) -> int | None:
    p = Path(f"/proc/{pid}/status")
    if not p.is_file():
        return None
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return None


class BackendProcess:
    def __init__(self, storage: Path, catalog: Path, route: str = "Standard") -> None:
        self.storage = storage
        self.catalog = catalog
        self.port = free_tcp_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        env = dict(
            os.environ,
            PYTHONPATH=str(REPO_ROOT / "backend"),
            NSAD_CONTROL_STORAGE=str(storage),
            NSAD_CONTROL_REPLAY_CATALOG=str(catalog),
            NSAD_GATE1_PATH=route,
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
        )
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "nsad_control.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._wait_ready()

    def _wait_ready(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        with httpx.Client(base_url=self.base_url, timeout=5.0, trust_env=False) as client:
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    _, err = self.proc.communicate()
                    raise RuntimeError(f"Backend exited early: {err}")
                try:
                    r = client.get("/api/health")
                    if r.status_code == 200 and r.json().get("ok"):
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.08)
        self.close()
        raise TimeoutError("Backend did not become healthy in time")

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)


def measure_ws_resync(base_url: str, expected_rows: int, expected_control: list[dict[str, Any]]) -> dict[str, Any]:
    ws_url = base_url.replace("http://", "ws://", 1) + "/ws"
    t0 = time.monotonic()
    cursor = 0
    ctrl_rows = 0
    total_utf8_bytes = 0
    record_batches = 0
    with ws_connect(ws_url, proxy=None, max_size=None) as ws:
        while cursor < expected_rows or ctrl_rows < len(expected_control):
            payload = ws.recv(timeout=60.0)
            if isinstance(payload, bytes):
                total_utf8_bytes += len(payload)
                msg = json.loads(payload.decode("utf-8"))
            else:
                total_utf8_bytes += len(payload.encode("utf-8"))
                msg = json.loads(payload)
            if msg["type"] == "records":
                if msg["start"] != cursor:
                    raise ValueError(f"WS cursor gap: {msg['start']} != {cursor}")
                for offset, rec in enumerate(msg["records"]):
                    if rec["row"] != cursor + offset:
                        raise ValueError(f"WS row order mismatch at {cursor + offset}")
                cursor += len(msg["records"])
                record_batches += 1
            elif msg["type"] == "control":
                batch = msg["entries"]
                if batch != expected_control[ctrl_rows : ctrl_rows + len(batch)]:
                    raise ValueError("WS control log mismatch vs REST")
                ctrl_rows += len(batch)
    return {
        "received_rows": cursor,
        "record_batches": record_batches,
        "control_entries": ctrl_rows,
        "total_utf8_bytes": total_utf8_bytes,
        "resync_seconds": round(time.monotonic() - t0, 4),
    }


def export_to_disk(client: httpx.Client, dest_dir: Path) -> dict[str, Any]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    rec_path = dest_dir / "records.jsonl"
    ev_path = dest_dir / "events.jsonl"
    sess_path = dest_dir / "session.json"
    meta_path = dest_dir / "meta.json"
    ctrl_path = dest_dir / "control_log.json"

    sess_obj = client.get("/api/session").raise_for_status().json()
    meta_obj = client.get("/api/session/meta").raise_for_status().json()
    ctrl_obj = client.get("/api/session/control-log").raise_for_status().json()
    sess_path.write_text(json.dumps(sess_obj, indent=2) + "\n", encoding="utf-8")
    meta_path.write_text(json.dumps(meta_obj, indent=2) + "\n", encoding="utf-8")
    ctrl_path.write_text(json.dumps(ctrl_obj, indent=2) + "\n", encoding="utf-8")

    latencies: dict[str, list[float]] = {"core": [], "phase2": []}
    statuses = Counter()
    issues = Counter()
    row_count = 0
    rec_bytes = 0
    with client.stream("GET", "/api/export/records.jsonl") as resp, rec_path.open(
        "w", encoding="utf-8"
    ) as out:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line:
                continue
            obj = json.loads(line)
            if obj["row"] != row_count or obj["seq"] != row_count:
                raise ValueError(f"Exported row sequence broken at {row_count}: {obj['row']}")
            if obj["kind"] == "frame":
                for eng in ("core", "phase2"):
                    latencies[eng].append(float(obj["latency_ms"][eng]))
                    statuses[f"{eng}:{obj[eng]['status']}"] += 1
                for feat, reason in obj.get("source_quality", {}).items():
                    issues[f"{feat}:{reason}"] += 1
                for idx_f, rst in enumerate(obj["preprocessor"]["counter_reset"]):
                    if rst:
                        issues[f"{meta_obj['deployment']['feature_names'][idx_f]}:counter_reset"] += 1
                for ev in obj["events"]:
                    if ev["type"] == "comm_loss" and ev["origin"] == "preprocessor":
                        issues[f"comm_loss:{ev['raw']['reason']}"] += 1
            out.write(line + "\n")
            rec_bytes += len(line.encode("utf-8")) + 1
            row_count += 1

    ev_count = 0
    ev_bytes = 0
    with client.stream("GET", "/api/export/events.jsonl") as resp, ev_path.open(
        "w", encoding="utf-8"
    ) as out:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line:
                continue
            json.loads(line)
            out.write(line + "\n")
            ev_bytes += len(line.encode("utf-8")) + 1
            ev_count += 1

    return {
        "exported_records": row_count,
        "records_utf8_bytes": rec_bytes,
        "exported_events": ev_count,
        "events_utf8_bytes": ev_bytes,
        "status_counts": dict(statuses),
        "issue_counts": dict(issues),
        "latency_ms": {
            eng: {
                "p50": round(float(np.percentile(vals, 50)), 4),
                "p95": round(float(np.percentile(vals, 95)), 4),
                "p99": round(float(np.percentile(vals, 99)), 4),
                "mean": round(float(np.mean(vals)), 4),
            }
            for eng, vals in latencies.items()
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--replay-id", default="replay-m_384-longest")
    parser.add_argument("--route", default="Standard")
    parser.add_argument("--phase", choices=["all", "process1", "process2"], default="all")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    run_root = args.work_dir / "http_perf_run"
    storage = run_root / "storage"
    cont_export = run_root / "continuous_export"
    rest_export = run_root / "restored_export"
    p1_state_file = run_root / "process1_metrics.json"

    if args.phase in ("all", "process1"):
        shutil.rmtree(run_root, ignore_errors=True)
        run_root.mkdir(parents=True, exist_ok=True)

        # --- Process 1: Continuous MAX run with RSS progression + pause/resume + midpoint save ---
        srv1 = BackendProcess(storage=storage, catalog=args.catalog, route=args.route)
        try:
            with httpx.Client(base_url=srv1.base_url, timeout=240.0, trust_env=False) as client:
                boot1 = client.get("/api/health").raise_for_status().json()["boot_id"]
                pid1 = srv1.proc.pid
                rss_idle_kib = read_proc_rss_kib(pid1)

                # 1. Start session, verify 1x playback & pause stability + midpoint 17,166 seek & save
                t_start0 = time.monotonic()
                s_start = client.post("/api/session/start", json={"scenario": args.replay_id}).raise_for_status().json()
                start_seconds = time.monotonic() - t_start0
                rev_initial = s_start["session"]["rev"]
                sid1 = s_start["session"]["session_id"]
                total_eval_rows = s_start["session"]["rows"]
                assert total_eval_rows == 34333

                client.post("/api/session/play", json={"speed": 1}).raise_for_status()
                deadline = time.monotonic() + 20.0
                while client.get("/api/session").raise_for_status().json()["session"]["head"] == 0:
                    if time.monotonic() > deadline:
                        raise TimeoutError("1x speed never advanced head")
                    time.sleep(0.05)
                client.post("/api/session/pause", json={}).raise_for_status()
                paused_head_1 = client.get("/api/session").raise_for_status().json()["session"]["head"]
                time.sleep(0.18)
                paused_head_2 = client.get("/api/session").raise_for_status().json()["session"]["head"]
                assert paused_head_1 == paused_head_2, "Head advanced while paused!"

                midpoint = total_eval_rows // 2  # 17,166
                assert midpoint == 17166
                t_seek0 = time.monotonic()
                s_fwd = client.post("/api/session/seek", json={"row": midpoint + 4}).raise_for_status().json()
                seek_midpoint_seconds = time.monotonic() - t_seek0
                assert s_fwd["session"]["rev"] == rev_initial
                t_bwd0 = time.monotonic()
                s_seek = client.post("/api/session/seek", json={"row": midpoint}).raise_for_status().json()
                backward_seek_seconds = time.monotonic() - t_bwd0
                rev_after_seek = s_seek["session"]["rev"]
                assert rev_after_seek > rev_initial

                # Verify stale revision operations are rejected with HTTP 409!
                stale_statuses = {}
                for ep, payload in (
                    ("session/play", {"speed": 1, "session_id": sid1, "rev": rev_initial}),
                    ("session/pause", {"session_id": sid1, "rev": rev_initial}),
                    ("session/speed", {"speed": 4, "session_id": sid1, "rev": rev_initial}),
                    ("session/seek", {"row": 100, "session_id": sid1, "rev": rev_initial}),
                    ("session/comm-loss", {"active": True, "session_id": sid1, "rev": rev_initial}),
                    ("checkpoints", {"session_id": sid1, "rev": rev_initial}),
                ):
                    r_stale = client.post(f"/api/{ep}", json=payload)
                    stale_statuses[ep] = r_stale.status_code
                    assert r_stale.status_code == 409, f"Expected 409 on stale {ep}, got {r_stale.status_code}"

                t_save0 = time.monotonic()
                saved_ckpt = client.post("/api/checkpoints", json={}).raise_for_status().json()
                save_midpoint_seconds = time.monotonic() - t_save0
                ckpt_id = saved_ckpt["checkpoint_id"]
                ckpt_total_bytes = sum(int(m["bytes"]) for m in saved_ckpt["files"].values())

                # 2. Fresh continuous MAX run from row 0 -> 34,334 with RSS progression sampling & mid-run pause/resume
                client.post("/api/session/start", json={"scenario": args.replay_id}).raise_for_status()
                rss_progression: list[dict[str, Any]] = [
                    {"milestone": "row_0_started", "head": 0, "rss_kib": read_proc_rss_kib(pid1)}
                ]
                milestones = [8583, 17166, 25750]
                next_ms_idx = 0
                paused_mid_max_verified = False

                t_max0 = time.monotonic()
                client.post("/api/session/play", json={"speed": 0}).raise_for_status()
                while True:
                    st = client.get("/api/session").raise_for_status().json()
                    head_now = st["session"]["head"]
                    while next_ms_idx < len(milestones) and head_now >= milestones[next_ms_idx]:
                        target_ms = milestones[next_ms_idx]
                        rss_progression.append(
                            {
                                "milestone": f"approx_{target_ms}",
                                "head": head_now,
                                "rss_kib": read_proc_rss_kib(pid1),
                            }
                        )
                        if target_ms == 17166 and not paused_mid_max_verified and not st["session"]["finished"]:
                            t_pause_start = time.monotonic()
                            client.post("/api/session/pause", json={}).raise_for_status()
                            h_p1 = client.get("/api/session").raise_for_status().json()["session"]["head"]
                            time.sleep(0.12)
                            h_p2 = client.get("/api/session").raise_for_status().json()["session"]["head"]
                            assert h_p1 == h_p2, "MAX head moved while paused!"
                            client.post("/api/session/play", json={"speed": 0}).raise_for_status()
                            t_max0 += time.monotonic() - t_pause_start
                            paused_mid_max_verified = True
                        next_ms_idx += 1
                    if st["session"]["finished"]:
                        break
                    time.sleep(0.06)
                max_wall_seconds = time.monotonic() - t_max0
                rss_end_kib = read_proc_rss_kib(pid1)
                rss_progression.append({"milestone": "finished_34334", "head": 34334, "rss_kib": rss_end_kib})

                final_status = client.get("/api/session").raise_for_status().json()
                state_mem_bytes = final_status["performance"]["state_memory_bytes"]
                cont_summary = export_to_disk(client, cont_export)
                ctrl_entries_1 = client.get("/api/session/control-log").raise_for_status().json()["entries"]
                ws_resync_1 = measure_ws_resync(srv1.base_url, 34334, ctrl_entries_1)
        finally:
            srv1.close()

        p1_data = {
            "boot1": boot1,
            "sid1": sid1,
            "rev_after_seek": rev_after_seek,
            "paused_head_1": paused_head_1,
            "paused_head_2": paused_head_2,
            "paused_mid_max_verified": paused_mid_max_verified,
            "stale_statuses": stale_statuses,
            "ckpt_id": ckpt_id,
            "ckpt_total_bytes": ckpt_total_bytes,
            "saved_ckpt_files": saved_ckpt["files"],
            "seek_midpoint_seconds": seek_midpoint_seconds,
            "backward_seek_seconds": backward_seek_seconds,
            "save_midpoint_seconds": save_midpoint_seconds,
            "start_seconds": start_seconds,
            "max_wall_seconds": max_wall_seconds,
            "rss_idle_kib": rss_idle_kib,
            "rss_progression": rss_progression,
            "rss_end_kib": rss_end_kib,
            "state_mem_bytes": state_mem_bytes,
            "cont_summary": cont_summary,
            "ws_resync_1": ws_resync_1,
        }
        p1_state_file.write_text(json.dumps(p1_data, indent=2) + "\n", encoding="utf-8")
        if args.phase == "process1":
            print(
                json.dumps(
                    {
                        "status": "PROCESS1_OK",
                        "max_rows_per_sec": round(34333.0 / max_wall_seconds, 2),
                        "end_rss_mib": round(rss_end_kib / 1024.0, 2) if rss_end_kib else None,
                    }
                )
            )
            return
    else:
        p1_data = json.loads(p1_state_file.read_text(encoding="utf-8"))

    boot1 = p1_data["boot1"]
    sid1 = p1_data["sid1"]
    rev_after_seek = p1_data["rev_after_seek"]
    ckpt_id = p1_data["ckpt_id"]

    # --- Process 2: Separate OS process (`new boot_id`) cold-boot restore refusal + genuine cold restore ---
    shutil.rmtree(rest_export, ignore_errors=True)
    pkg_dir = args.catalog / args.replay_id
    core_ref_path = pkg_dir / "core.ref"
    core_ref_tmp = run_root / "core.ref.moved"
    srv2_refusal_verified = False
    srv2 = BackendProcess(storage=storage, catalog=args.catalog, route=args.route)
    try:
        with httpx.Client(base_url=srv2.base_url, timeout=240.0, trust_env=False) as client:
            boot2 = client.get("/api/health").raise_for_status().json()["boot_id"]
            assert boot2 != boot1
            core_ref_path.rename(core_ref_tmp)
            try:
                r_missing = client.post(f"/api/checkpoints/{ckpt_id}/restore")
                assert r_missing.status_code == 400, f"Expected 400 when core.ref missing, got {r_missing.status_code}"
                assert client.get("/api/session").raise_for_status().json()["session"] is None
                assert len(client.get("/api/checkpoints").raise_for_status().json()["checkpoints"]) >= 1
                srv2_refusal_verified = True
            finally:
                core_ref_tmp.rename(core_ref_path)

            t_rest0 = time.monotonic()
            rest_resp = client.post(f"/api/checkpoints/{ckpt_id}/restore").raise_for_status().json()
            cold_restore_seconds = time.monotonic() - t_rest0
            rest_info = rest_resp["session"]["restored_from"]
            assert rest_info["identity_match"] == {"core": True, "phase2": True}
            assert rest_info["phase2_ledger_bit_identical"] is True
            assert rest_info["wheel_sha256_match"] is True
            assert rest_resp["session"]["head"] == 17166

            r_old_boot_rev = client.post(
                "/api/session/speed",
                json={"speed": 2, "session_id": sid1, "rev": rev_after_seek},
            )
            assert r_old_boot_rev.status_code == 409

            client.post("/api/session/play", json={"speed": 0}).raise_for_status()
            deadline = time.monotonic() + 360.0
            while not client.get("/api/session").raise_for_status().json()["session"]["finished"]:
                if time.monotonic() > deadline:
                    raise TimeoutError("Restored session continuation timed out")
                time.sleep(0.06)

            rest_summary = export_to_disk(client, rest_export)
            ctrl_entries_2 = client.get("/api/session/control-log").raise_for_status().json()["entries"]
            revs_in_log = [int(e["rev"]) for e in ctrl_entries_2]
            assert revs_in_log == sorted(revs_in_log), f"Non-monotonic revisions in control log: {revs_in_log}"
            ws_resync_2 = measure_ws_resync(srv2.base_url, 34334, ctrl_entries_2)
    finally:
        if core_ref_tmp.exists() and not core_ref_path.exists():
            core_ref_tmp.rename(core_ref_path)
        srv2.close()

    cont_summary = p1_data["cont_summary"]
    rss_end_kib = p1_data["rss_end_kib"]
    max_wall_seconds = p1_data["max_wall_seconds"]

    report = {
        "replay_id": args.replay_id,
        "route": args.route,
        "boots": {"process_1_boot_id": boot1, "process_2_boot_id": boot2, "distinct_os_processes": boot1 != boot2},
        "pause_and_resume": {
            "normal_1x_pause_head_stable": p1_data["paused_head_1"] == p1_data["paused_head_2"],
            "normal_1x_paused_at_row": p1_data["paused_head_1"],
            "mid_max_pause_and_resume_zero_loss_or_dup": p1_data["paused_mid_max_verified"],
        },
        "stale_revision_rejections_http_409": {
            **p1_data["stale_statuses"],
            "cross_boot_stale_rev": r_old_boot_rev.status_code,
        },
        "missing_reference_restore_refusal_http_400_verified": srv2_refusal_verified,
        "checkpoint_midpoint_17166": {
            "checkpoint_id": ckpt_id,
            "base_row": 17166,
            "seek_seconds": round(p1_data["seek_midpoint_seconds"], 4),
            "backward_seek_seconds": round(p1_data["backward_seek_seconds"], 4),
            "save_seconds": round(p1_data["save_midpoint_seconds"], 4),
            "member_bytes": p1_data["ckpt_total_bytes"],
            "files": p1_data["saved_ckpt_files"],
            "cold_restore_seconds_with_full_deterministic_replay": round(cold_restore_seconds, 4),
            "restored_from": rest_info,
        },
        "performance_and_memory": {
            "session_start_seconds": round(p1_data["start_seconds"], 4),
            "max_replay_seconds": round(max_wall_seconds, 4),
            "max_rows_per_second": round(34333.0 / max_wall_seconds, 2),
            "latency_ms": cont_summary["latency_ms"],
            "idle_rss_kib": p1_data["rss_idle_kib"],
            "rss_progression": p1_data["rss_progression"],
            "end_rss_mib": round(rss_end_kib / 1024.0, 2) if rss_end_kib else None,
            "engine_state_memory_bytes": p1_data["state_mem_bytes"],
            "exported_records_jsonl_bytes": cont_summary["records_utf8_bytes"],
            "exported_events_jsonl_bytes": cont_summary["events_utf8_bytes"],
            "ws_resync_continuous": p1_data["ws_resync_1"],
            "ws_resync_after_cold_restore": ws_resync_2,
        },
        "continuous_export_dir": str(cont_export),
        "restored_export_dir": str(rest_export),
        "continuous_summary": cont_summary,
        "restored_summary": rest_summary,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "status": "OK",
                "max_rows_per_sec": report["performance_and_memory"]["max_rows_per_second"],
                "cold_restore_sec": report["checkpoint_midpoint_17166"][
                    "cold_restore_seconds_with_full_deterministic_replay"
                ],
                "end_rss_mib": report["performance_and_memory"]["end_rss_mib"],
            }
        )
    )


if __name__ == "__main__":
    main()
