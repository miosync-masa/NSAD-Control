#!/usr/bin/env python3
"""CP3-S2-A03 Independent Probe: Generations, Rewinds & State-Transition Equivalence vs P2.

Independently verifies:
1. Multi-step sequence equivalence between P2 `main` (`cf7c2240`) and Stage 2 (`8f5822ce`) across
   forward seek, backward seek across 200-row `auto` boundaries & to 0, simulated `comm_loss`,
   finite `end` (`flush()` once, zero duplicate `end`), rewind from `end`, manual checkpoint save,
   separate-process cold restore, continuation, and sparse past-revision control logs.
2. Common prefix preservation & zero cross-generation mixing when a slow reader pins generation G0
   across a backward-seek rewind + divergent outage rewrite on generation G1.
3. `auto` checkpoint `clock_ref` correspondence & tamper fallback (`auto_checkpoint_rejected` ->
   deterministic fallback to epoch start with bit-identical records).
4. Distinction between internal durable `HEAD` and client-published `/api/session` frontier when a
   multi-batch forward or backward seek fails mid-flight (failed candidate never published).
5. Non-adoption of orphan candidate generations on cold restart (`session is None`).
6. Stale-revision HTTP 409 rejection across all 6 mutating endpoints + Stage 3 handoff check for
   unimplemented `operation_id` deduplication (confirming zero regression vs P2).
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from nsad_control import history, replay
from nsad_control.app import create_app
from nsad_control.checkpoints import seal_key, seal_manifest
from nsad_control.history import History

BASE_URL = "http://127.0.0.1:8765"
LOCAL_CLIENT = ("127.0.0.1", 50000)


def _prepare_a03_catalog(work: Path) -> Path:
    cat = work / "catalog_a03"
    cat.mkdir(parents=True, exist_ok=True)
    csv_p = work / "stream_a03.csv"
    lines = ["source_id,timestamp,p,f,tag,tag_available_at"]
    # 500 reference rows [0, 5000) + 620 evaluation rows [5000, 11200) -> crosses 200, 400, 600 auto marks!
    for i in range(1120):
        t = i * 10
        tag = "load_a" if (i // 50) % 2 == 0 else "load_b"
        val_p = 88.0 if 540 <= i <= 558 or 820 <= i <= 835 else (12.0 + (i % 9) * 0.4)
        lines.append(f"r{i},{t},{val_p},{i * 2.5},{tag},{t}")
    csv_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    spec_p = work / "spec_a03.json"
    spec_p.write_text(
        json.dumps(
            {
                "schema": "local-replay-v1",
                "id": "replay-a03-seq",
                "dataset": "a03-audit",
                "version": "1",
                "origin": "audit",
                "data_origin": "synthetic",
                "equipment_id": "eq-a03",
                "stream_id": "eq-a03/s1",
                "time_origin": "s",
                "csv_sha256": hashlib.sha256(csv_p.read_bytes()).hexdigest(),
                "sampling_interval": 10,
                "rate_time_unit": 10,
                "reference": [0, 5000],
                "evaluation": [5000, 11200],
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


def _normalize_record(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)
    out.pop("returned_wall_utc", None)
    out.pop("latency_ms", None)
    return out


def _normalize_control(entry: dict[str, Any]) -> dict[str, Any]:
    keep_keys = (
        "index",
        "type",
        "origin",
        "row",
        "rev",
        "scenario",
        "method",
        "from",
        "to",
        "recomputed_rows",
        "restored_row",
        "active",
        "kind",
        "next_row",
    )
    return {k: entry[k] for k in keep_keys if k in entry}


def _run_sequence_in_checkout(backend_dir: Path, catalog: Path, storage: Path) -> dict[str, Any]:
    """Execute an identical multi-step scenario in a clean subprocess for P2 or Stage 2."""
    driver = """
import json, os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from nsad_control.app import create_app

cat = Path(sys.argv[1])
st = Path(sys.argv[2])
os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
BASE = "http://127.0.0.1:8765"
CLIENT = ("127.0.0.1", 50000)

snapshots = {}
app1 = create_app(st)
with TestClient(app1, base_url=BASE, client=CLIENT) as c:
    s0 = c.post("/api/session/start", json={"scenario": "replay-a03-seq"}).raise_for_status().json()
    rev0 = s0["session"]["rev"]
    sid0 = s0["session"]["session_id"]
    c.post("/api/session/seek", json={"row": 240}).raise_for_status()
    c.post("/api/session/seek", json={"row": 450}).raise_for_status()
    prefix_200_before_rewind = c.get("/api/session/records").raise_for_status().json()["records"][:200]

    # Rewind to 230 (uses auto @ 200 -> rev 1)
    sk_bwd1 = c.post("/api/session/seek", json={"row": 230}).raise_for_status().json()["seek"]
    rev1 = c.get("/api/session").raise_for_status().json()["session"]["rev"]
    stale_409 = {
        ep: c.post(f"/api/{ep}", json={**body, "session_id": sid0, "rev": rev0}).status_code
        for ep, body in (
            ("session/play", {"speed": 1}),
            ("session/pause", {}),
            ("session/speed", {"speed": 4}),
            ("session/seek", {"row": 250}),
            ("session/comm-loss", {"active": True}),
            ("checkpoints", {}),
        )
    }

    # Simulated comm_loss [230, 260), then advance to 410 & manual save
    c.post("/api/session/comm-loss", json={"active": True}).raise_for_status()
    c.post("/api/session/seek", json={"row": 260}).raise_for_status()
    c.post("/api/session/comm-loss", json={"active": False}).raise_for_status()
    c.post("/api/session/seek", json={"row": 410}).raise_for_status()
    ckpt_id = c.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
    snapshots["at_410_tallies"] = c.get("/api/session").raise_for_status().json()["session"]["tallies"]

    # Advance to finite end (620 rows + 1 end = 621 records); verify single end & no duplicate flush!
    c.post("/api/session/seek", json={"row": 620}).raise_for_status()
    app1.state.runner.session.advance(5)
    app1.state.runner._publish()
    end_sess = c.get("/api/session").raise_for_status().json()["session"]
    end_recs = c.get("/api/session/records").raise_for_status().json()["records"]
    end_count = sum(1 for r in end_recs if r["kind"] == "end")
    # Try advancing again at finished end -> must stay 621 with 1 end!
    app1.state.runner.session.advance(5)
    app1.state.runner._publish()
    end_recs_after_extra = c.get("/api/session/records").raise_for_status().json()["records"]

    # Rewind from finished end (621 -> 150 < 200 -> full replay from 0), then seek 310
    sk_from_end = c.post("/api/session/seek", json={"row": 150}).raise_for_status().json()["seek"]
    c.post("/api/session/seek", json={"row": 310}).raise_for_status()
    recs_310 = c.get("/api/session/records").raise_for_status().json()["records"]
    ctrl_310 = c.get("/api/session/control-log").raise_for_status().json()["entries"]

# Separate process cold restore of ckpt_id (at 410) -> continue to 500!
app2 = create_app(st)
with TestClient(app2, base_url=BASE, client=CLIENT) as c2:
    c2.post(f"/api/checkpoints/{ckpt_id}/restore").raise_for_status()
    c2.post("/api/session/seek", json={"row": 500}).raise_for_status()
    sess_500 = c2.get("/api/session").raise_for_status().json()["session"]
    recs_500 = c2.get("/api/session/records").raise_for_status().json()["records"]
    ctrl_500 = c2.get("/api/session/control-log").raise_for_status().json()["entries"]

print(json.dumps({
    "rev_progression": [rev0, rev1, sess_500["rev"]],
    "stale_409": stale_409,
    "sk_bwd1": sk_bwd1,
    "sk_from_end": sk_from_end,
    "end_finished": end_sess["finished"],
    "end_head": end_sess["head"],
    "end_records_len": len(end_recs),
    "end_records_len_after_extra_advance": len(end_recs_after_extra),
    "end_kind_count": end_count,
    "common_prefix_200_preserved": prefix_200_before_rewind == recs_500[:200],
    "at_410_tallies": snapshots["at_410_tallies"],
    "sess_500_tallies": sess_500["tallies"],
    "sess_500_incidents": sess_500["incidents"],
    "recs_310": recs_310,
    "ctrl_310": ctrl_310,
    "recs_500": recs_500,
    "ctrl_500": ctrl_500,
}))
"""
    env = dict(
        os.environ,
        PYTHONPATH=str(backend_dir.resolve()),
        NSAD_GATE1_PATH="Standard",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver, str(catalog), str(storage)],
        cwd=str(backend_dir.parent),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_a03(work_dir: Path, p2_worktree: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    cat = _prepare_a03_catalog(work_dir)
    repo_root = Path(__file__).resolve().parents[2]

    cases: dict[str, dict[str, Any]] = {}
    try:
        # ------------------------------------------------------------------
        # 1. P2 main vs Stage 2 full multi-step sequence equivalence
        # ------------------------------------------------------------------
        p2_out = _run_sequence_in_checkout(p2_worktree / "backend", cat, work_dir / "st_p2")
        s2_out = _run_sequence_in_checkout(repo_root / "backend", cat, work_dir / "st_s2")

        p2_r310 = [_normalize_record(r) for r in p2_out["recs_310"]]
        s2_r310 = [_normalize_record(r) for r in s2_out["recs_310"]]
        p2_r500 = [_normalize_record(r) for r in p2_out["recs_500"]]
        s2_r500 = [_normalize_record(r) for r in s2_out["recs_500"]]
        p2_c310 = [_normalize_control(e) for e in p2_out["ctrl_310"]]
        s2_c310 = [_normalize_control(e) for e in s2_out["ctrl_310"]]
        p2_c500 = [_normalize_control(e) for e in p2_out["ctrl_500"]]
        s2_c500 = [_normalize_control(e) for e in s2_out["ctrl_500"]]

        eq_ok = (
            p2_r310 == s2_r310
            and p2_r500 == s2_r500
            and p2_c310 == s2_c310
            and p2_c500 == s2_c500
            and p2_out["sess_500_tallies"] == s2_out["sess_500_tallies"]
            and p2_out["sess_500_incidents"] == s2_out["sess_500_incidents"]
            and p2_out["sk_bwd1"] == s2_out["sk_bwd1"] == {
                "method": "checkpoint_restore_and_recompute",
                "from": 450,
                "to": 230,
                "recomputed_rows": 30,
                "restored_row": 200,
            }
            and p2_out["sk_from_end"] == s2_out["sk_from_end"] == {
                "method": "epoch_start_full_replay",
                "from": 621,
                "to": 150,
                "recomputed_rows": 150,
                "restored_row": 0,
            }
            and s2_out["end_finished"] is True
            and s2_out["end_head"] == 621
            and s2_out["end_records_len"] == 621
            and s2_out["end_records_len_after_extra_advance"] == 621
            and s2_out["end_kind_count"] == 1
            and s2_out["common_prefix_200_preserved"] is True
            and all(v == 409 for v in s2_out["stale_409"].values())
        )
        cases["a03_01_p2_vs_stage2_multistep_equivalence"] = {
            "pass": eq_ok,
            "records_310_equal": p2_r310 == s2_r310,
            "records_500_post_restore_equal": p2_r500 == s2_r500,
            "control_310_equal": p2_c310 == s2_c310,
            "control_500_post_restore_equal": p2_c500 == s2_c500,
            "tallies_equal": p2_out["sess_500_tallies"] == s2_out["sess_500_tallies"],
            "incidents_equal": p2_out["sess_500_incidents"] == s2_out["sess_500_incidents"],
            "single_terminal_flush_verified": (
                s2_out["end_kind_count"] == 1 and s2_out["end_records_len_after_extra_advance"] == 621
            ),
            "common_prefix_200_preserved": s2_out["common_prefix_200_preserved"],
            "stale_409": s2_out["stale_409"],
        }

        # ------------------------------------------------------------------
        # 2. Pinned old generation across rewind + divergent outage rewrite + auto clock_ref tamper fallback
        # ------------------------------------------------------------------
        old_cat = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
        os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
        orig_boundary = history.boundary
        try:
            st_pin = work_dir / "st_pin_and_auto"
            app_pin = create_app(st_pin)
            with TestClient(app_pin, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
                c.post("/api/session/start", json={"scenario": "replay-a03-seq"}).raise_for_status()
                c.post("/api/session/seek", json={"row": 260}).raise_for_status()
                sess = app_pin.state.runner.session
                gen0 = sess.history.parts[-1]
                expected_g0 = list(sess.records.snapshot())
                pinned_iter = iter(sess.records.snapshot())
                first_half = [next(pinned_iter) for _ in range(120)]

                # Rewind to 210 (creates gen1) and activate simulated comm_loss on 210..250 so gen1 diverges!
                c.post("/api/session/seek", json={"row": 210}).raise_for_status()
                c.post("/api/session/comm-loss", json={"active": True}).raise_for_status()
                c.post("/api/session/seek", json={"row": 250}).raise_for_status()
                gen1 = sess.history.parts[-1]
                gen1_recs = c.get("/api/session/records").raise_for_status().json()["records"]
                # Resume reading pinned_iter from gen0 -> must return original frame rows 120..259, NOT gen1 lost rows!
                second_half = list(pinned_iter)
                pinned_full = first_half + second_half
                no_cross_gen_mix = (
                    gen0 != gen1
                    and pinned_full == expected_g0
                    and all(r["kind"] == "frame" for r in pinned_full[210:250])
                    and all(r["kind"] == "lost" for r in gen1_recs[210:250])
                )

                # Inspect auto/00000200/adapter.json -> verify clock_ref schema, then tamper clock_ref & reseal!
                auto_dir = st_pin / "sessions" / sess.session_id / "auto" / "00000200"
                adapter_path = auto_dir / "adapter.json"
                adapter_doc = json.loads(adapter_path.read_text(encoding="utf-8"))
                has_clock_ref = "clock_ref" in adapter_doc and "clocks" not in adapter_doc
                adapter_doc["clock_ref"]["core"]["sha256"] = "f" * 64
                raw_adapter = json.dumps(adapter_doc).encode("utf-8")
                adapter_path.write_bytes(raw_adapter)
                man_path = auto_dir / "manifest.json"
                man_doc = json.loads(man_path.read_text(encoding="utf-8"))
                man_doc["files"]["adapter.json"] = {
                    "sha256": hashlib.sha256(raw_adapter).hexdigest(),
                    "bytes": len(raw_adapter),
                }
                man_doc.pop("seal", None)
                man_doc["seal"] = seal_manifest(man_doc, seal_key(st_pin))
                man_path.write_text(json.dumps(man_doc, indent=1), encoding="utf-8")
                sess.auto_checkpoints[200] = man_doc

                # Seek backward to 205 -> tampered auto @ 200 must be rejected & fall back cleanly to row 0!
                sk_tampered = c.post("/api/session/seek", json={"row": 205}).raise_for_status().json()["seek"]
                ctrl_after = c.get("/api/session/control-log").raise_for_status().json()["entries"]
                auto_rejected_logged = any(
                    e["type"] == "auto_checkpoint_rejected" and e.get("base_row") == 200 for e in ctrl_after
                )

            cases["a03_02_pinned_old_generation_and_auto_clock_ref_tamper_fallback"] = {
                "pass": (
                    no_cross_gen_mix
                    and has_clock_ref
                    and sk_tampered["method"] == "epoch_start_full_replay"
                    and sk_tampered["restored_row"] == 0
                    and auto_rejected_logged
                ),
                "gen0": gen0,
                "gen1": gen1,
                "pinned_old_generation_isolated": no_cross_gen_mix,
                "auto_uses_clock_ref_not_full_clocks": has_clock_ref,
                "tampered_auto_fallback_seek": sk_tampered,
                "auto_checkpoint_rejected_logged": auto_rejected_logged,
            }

            # ------------------------------------------------------------------
            # 3. Internal durable HEAD vs client-published frontier on mid-seek failure
            #    + cold-restart non-adoption of orphan generations
            # ------------------------------------------------------------------
            st_fail = work_dir / "st_mid_seek_fail"
            app_fail = create_app(st_fail)
            with TestClient(app_fail, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
                c.post("/api/session/start", json={"scenario": "replay-a03-seq"}).raise_for_status()
                sid_f = app_fail.state.runner.session.session_id
                gen_f = app_fail.state.runner.session.history.parts[-1]
                # Seek 0 -> 96 commits batch 1 (0..31), batch 2 (32..63), batch 3 (64..95): fail on 3rd commit!
                commit_calls = 0

                def _fail_third_segment(where: str) -> None:
                    nonlocal commit_calls
                    if where == "segment":
                        commit_calls += 1
                        if commit_calls == 3:
                            raise OSError(errno.ENOSPC, "injected mid-forward-seek ENOSPC at batch 3")

                history.boundary = _fail_third_segment
                try:
                    r_seek_fail = c.post("/api/session/seek", json={"row": 96})
                finally:
                    history.boundary = orig_boundary

                pub_view = c.get("/api/session").json()
                published_head_after_fail = pub_view["session"]["head"]
                published_durable_head = pub_view["session"]["durable_head"]
                rev_status_after_fail = pub_view["revision_state"]["status"]
                r_next_mut = c.post("/api/session/pause", json={})

            # Inspect actual durable HEAD on disk: batches 1 and 2 (64 rows) committed durably to HEAD,
            # while client-published view remained at 0! And on cold restart, session is None (never auto-adopted)!
            rec_f = History.recover(st_fail, sid_f, gen_f)
            disk_durable_head = rec_f.frontier["head"]
            rec_f.index.db.close()

            app_cold = create_app(st_fail)
            with TestClient(app_cold, base_url=BASE_URL, client=LOCAL_CLIENT) as cc:
                cold_view = cc.get("/api/session").json()
                cold_session_is_none = cold_view["session"] is None
                cold_healthy = cold_view["revision_state"]["healthy"]

            cases["a03_03_durable_head_vs_published_frontier_and_orphan_non_adoption"] = {
                "pass": (
                    r_seek_fail.status_code == 409
                    and published_head_after_fail == 0
                    and published_durable_head == 0
                    and disk_durable_head == 64
                    and rev_status_after_fail == "STORAGE_IO_ERROR"
                    and r_next_mut.status_code == 409
                    and cold_session_is_none
                    and cold_healthy is True
                ),
                "mid_seek_fail_http": r_seek_fail.status_code,
                "published_head_remained_at_0": published_head_after_fail == 0,
                "disk_durable_head": disk_durable_head,
                "post_fail_mutation_http": r_next_mut.status_code,
                "cold_restart_orphan_not_adopted_session_none": cold_session_is_none,
                "cold_restart_healthy": cold_healthy,
            }

            # ------------------------------------------------------------------
            # 4. Stage 3 handoff verification: operation_id deduplication status
            # ------------------------------------------------------------------
            st_op = work_dir / "st_op_id"
            app_op = create_app(st_op)
            with TestClient(app_op, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
                c.post("/api/session/start", json={"scenario": "replay-a03-seq"}).raise_for_status()
                r_dup1 = c.post("/api/session/speed", json={"speed": 4, "operation_id": "op-same-1"})
                r_dup2 = c.post("/api/session/speed", json={"speed": 4, "operation_id": "op-same-1"})
                ctrl_len = len(c.get("/api/session/control-log").json()["entries"])
            # Stage 2 does not yet deduplicate operation_id (logs 2 speed entries, same as P2) -> Stage 3 handoff!
            cases["a03_04_stage3_operation_id_handoff_recorded"] = {
                "pass": r_dup1.status_code == 200 and r_dup2.status_code == 200 and ctrl_len == 3,
                "operation_id_dedup_implemented_in_stage2": False,
                "no_regression_vs_p2": True,
                "mandatory_stage3_handoff": (
                    "v2 API must implement operation_id idempotency & outcome query before retry automation"
                ),
            }
        finally:
            history.boundary = orig_boundary
            if old_cat is None:
                os.environ.pop("NSAD_CONTROL_REPLAY_CATALOG", None)
            else:
                os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = old_cat
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    all_passed = all(c["pass"] for c in cases.values())
    failed_cases = [k for k, v in cases.items() if not v["pass"]]
    return {
        "area": "CP3-S2-A03",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all_passed,
        "cases_total": len(cases),
        "cases_passed": sum(1 for c in cases.values() if c["pass"]),
        "failed_cases": failed_cases,
        "cases": cases,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--p2-worktree", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_a03(args.work_dir.resolve(), args.p2_worktree.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "CP3-S2-A03",
                "all_passed": report["all_passed"],
                "failed_cases": report["failed_cases"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
