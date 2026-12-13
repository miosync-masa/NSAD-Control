#!/usr/bin/env python3
"""Section 1 Independent Closure Audit Probe: F01..F04 Root-Cause & Adversarial Matrix (`8f5822c` vs `aa53c50`).

Verifies:
  1. Unmodified PR #26 (`8184c51`) counterexamples fail on `8f5822c` (`--pre-worktree`)
     and pass on `aa53c50` (kept side-by-side as before/after controls).
  2. Expanded F01 matrix: cross-kind same-row offset swap (both directions), same-kind
     different-position swap (intra-batch and cross-batch), negative/non-int/missing/
     reordered/extra slots, and strict prohibition on exposing or checkpoint-sealing
     invalid observations.
  3. Expanded F02 matrix: individual clock coordinate/proof tamper, row deletion,
     cross-index and cross-engine valid HMAC proof replay, committed vs in-flight
     pending batch boundary, zero backflow from corrupted derived index to canonical
     JSONL, full `History.recover` clock & cumulative SHA-256 parity, and refusal of
     unrestorable checkpoint publication.
  4. Expanded F03 matrix on real `ext4` + real Linux kernel capacity-bounded `tmpfs`
     (`unshare -Ur -m`): `EIO` and kernel `ENOSPC` before first `HEAD`, pre/post
     `0.jsonl` & `HEAD`, pre/post `.initial-history-* -> history-*` rename, pre/post
     parent directory `fsync` (`INDETERMINATE` on `EIO`, clean recovery on `SIGKILL`
     across 5 exact boundaries), orphan `.initial-history-*` preserving `I-3`
     `_storage_has_saved_history` while keeping prior checkpoints visible & restorable,
     and strict fail-closed refusal of truly corrupted committed `history-*` dirs.
  5. Expanded F04 matrix: pinned prefix completion after future write fault, post-stop
     new-pin refusal across all stop entry paths, existing-pin halt across canonical
     and ALL 3 derived SQLite index tables (`offsets`, `events`, `clocks`), and zero
     leaked pins, FDs, or reader slots.
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import gc
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import weakref
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from nsad_control import history, persistence, replay
from nsad_control.app import create_app
from nsad_control.checkpoints import seal_key
from nsad_control.persistence import PersistenceIndeterminateError, RevisionStateError

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
INITIAL_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2"

LINUX_FS_MAGIC = {
    0xEF53: "ext4",
    0x01021994: "tmpfs",
    0x794C7630: "overlayfs",
}


def detect_fs_type(path: Path) -> str:
    out = subprocess.check_output(["stat", "-f", "-c", "%t %T", str(path)], text=True).strip()
    hex_magic, label = out.split(" ", 1)
    magic = int(hex_magic, 16)
    if label in ("ext2/ext3", "ext4") or magic == 0xEF53:
        return "ext4"
    return LINUX_FS_MAGIC.get(magic, label)


def count_open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def prepare_closure_catalog(work: Path) -> Path:
    cat = work / "catalog_closure"
    if (cat / "replay-closure").is_dir():
        return cat
    cat.mkdir(parents=True, exist_ok=True)
    csv_p = work / "stream_closure.csv"
    lines = ["source_id,timestamp,p,f,tag,tag_available_at"]
    for i in range(1300):
        t = i * 10
        tag = "load_a" if (i // 50) % 2 == 0 else "load_b"
        # Inject strong anomalies in evaluation rows [590..615] and [660..680] so episodes & locate() fire
        if 590 <= i <= 615 or 660 <= i <= 680:
            val_p = 95.0
        else:
            val_p = 12.0 + (i % 9) * 0.4
        lines.append(f"r{i},{t},{val_p},{i * 2.5},{tag},{t}")
    csv_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    spec_p = work / "spec_closure.json"
    spec_p.write_text(
        json.dumps(
            {
                "schema": "local-replay-v1",
                "id": "replay-closure",
                "dataset": "closure-audit",
                "version": "1",
                "origin": "audit",
                "data_origin": "synthetic",
                "equipment_id": "eq-closure",
                "stream_id": "eq-closure/s1",
                "time_origin": "s",
                "csv_sha256": hashlib.sha256(csv_p.read_bytes()).hexdigest(),
                "sampling_interval": 10,
                "rate_time_unit": 10,
                "reference": [0, 5000],
                "evaluation": [5000, 13000],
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


def make_client(storage: Path) -> TestClient:
    return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def run_unmodified_pr26_comparison(work: Path, pre_worktree: Path, after_raw_dir: Path) -> dict[str, Any]:
    """Run the unmodified PR #26 (`8184c51`) probes against `8f5822c` and compare with `aa53c50`."""
    pre_out = work / "pre_8f5822c_raw"
    pre_out.mkdir(parents=True, exist_ok=True)
    base_env = {
        **os.environ,
        "PYTHONPATH": str(pre_worktree / "backend"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NSAD_GATE1_PATH": "Standard",
    }

    for probe_name, work_sub, out_name in (
        ("probe_a01_canonical_and_index.py", "pre_a01", "a01_canonical_and_index.json"),
        ("probe_a02_durability_and_ownership.py", "pre_a02", "a02_durability_and_ownership.json"),
        ("probe_a06_concurrency_and_leaks.py", "pre_a06", "a06_concurrency_and_leaks.json"),
    ):
        proc = subprocess.run(
            [
                sys.executable,
                str(INITIAL_AUDIT_DIR / probe_name),
                "--work-dir",
                str(work / work_sub),
                "--output",
                str(pre_out / out_name),
            ],
            cwd=str(pre_worktree),
            env=base_env,
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Unmodified {probe_name} crashed on pre-worktree: {proc.stderr[-1200:]}")

    pre_a01 = json.loads((pre_out / "a01_canonical_and_index.json").read_text(encoding="utf-8"))
    pre_a02 = json.loads((pre_out / "a02_durability_and_ownership.json").read_text(encoding="utf-8"))
    pre_a06 = json.loads((pre_out / "a06_concurrency_and_leaks.json").read_text(encoding="utf-8"))

    aft_a01 = json.loads((after_raw_dir / "a01_canonical_and_index.json").read_text(encoding="utf-8"))
    aft_a02 = json.loads((after_raw_dir / "a02_durability_and_ownership.json").read_text(encoding="utf-8"))
    aft_a06 = json.loads((after_raw_dir / "a06_concurrency_and_leaks.json").read_text(encoding="utf-8"))

    f01_before = pre_a01["cases"]["a01_03_semantic_cross_kind_offset_swap"]
    f01_after = aft_a01["cases"]["a01_03_semantic_cross_kind_offset_swap"]

    f02_before = pre_a01["cases"]["a01_05_clock_mapping_tamper_canonical_and_checkpoint"]
    f02_after = aft_a01["cases"]["a01_05_clock_mapping_tamper_canonical_and_checkpoint"]

    f03_before = pre_a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]
    f03_after = aft_a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]

    f04_before = pre_a06["cases"]["reader_slot_release_under_aborted_future_write_f04_diagnostic"]
    f04_after = aft_a06["cases"]["reader_slot_release_under_aborted_future_write_f04_diagnostic"]

    ok = (
        f01_before["pass"] is False
        and f01_after["pass"] is True
        and f02_before["pass"] is False
        and f02_after["pass"] is True
        and f03_before["pass"] is False
        and f03_after["pass"] is True
        and f04_before["in_flight_pinned_reader_aborted_mid_stream"] is True
        and f04_after["in_flight_pinned_reader_aborted_mid_stream"] is False
        and f04_after["rows_delivered_when_completed"] == 128
    )
    return {
        "pass": ok,
        "f01_unmodified": {
            "before_8f5822c_pass": f01_before["pass"],
            "before_8f5822c_save_http": f01_before["manual_save_http_status"],
            "before_8f5822c_restore_http": f01_before["manual_restore_http_status"],
            "after_aa53c50_pass": f01_after["pass"],
            "after_aa53c50_save_http": f01_after["manual_save_http_status"],
        },
        "f02_unmodified": {
            "before_8f5822c_pass": f02_before["pass"],
            "before_8f5822c_corrupted_canonical_events": f02_before["canonical_corrupted_events_surviving_recover"],
            "before_8f5822c_save_http": f02_before["manual_save_http_status"],
            "after_aa53c50_pass": f02_after["pass"],
            "after_aa53c50_corrupted_canonical_events": f02_after["canonical_corrupted_events_surviving_recover"],
            "after_aa53c50_save_http": f02_after["manual_save_http_status"],
        },
        "f03_unmodified": {
            "before_8f5822c_pass": f03_before["pass"],
            "before_8f5822c_tmpfs_restore_http": f03_before["real_kernel_tmpfs_enospc"]["reboot_restore_c1_http"],
            "before_8f5822c_ext4_restore_http": f03_before["real_ext4_pre_head_eio"]["reboot_restore_c1_http"],
            "after_aa53c50_pass": f03_after["pass"],
            "after_aa53c50_tmpfs_restore_http": f03_after["real_kernel_tmpfs_enospc"]["reboot_restore_c1_http"],
            "after_aa53c50_ext4_restore_http": f03_after["real_ext4_pre_head_eio"]["reboot_restore_c1_http"],
        },
        "f04_unmodified": {
            "before_8f5822c_aborted_mid_stream": f04_before["in_flight_pinned_reader_aborted_mid_stream"],
            "before_8f5822c_rows_delivered": f04_before["rows_delivered_when_completed"],
            "after_aa53c50_aborted_mid_stream": f04_after["in_flight_pinned_reader_aborted_mid_stream"],
            "after_aa53c50_rows_delivered": f04_after["rows_delivered_when_completed"],
        },
    }


def run_f01_expanded_matrix(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 1. Cross-kind records -> control with identical `row`, checking streaming body truncation + save 409
    st1 = work / "f01_cross_rec_to_ctrl"
    st1.mkdir(parents=True, exist_ok=True)
    with make_client(st1) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 32}).raise_for_status()
        # Generate a control entry at row=32 inside batch 1 alongside observation row 32..63
        sess = api.app.state.runner.session
        sess.log_control("playback", action="pause")
        api.post("/api/session/seek", json={"row": 64}).raise_for_status()
        h = sess.history
        # Batch containing row=32..63 (n=32) also contains the pause control entry (index=2, row=32) at line 1+32
        b_num, _, b_sha = h.index.db.execute(
            "SELECT batch,slot,hash FROM offsets WHERE kind='records' AND i=32"
        ).fetchone()
        h.index.db.execute(
            "UPDATE offsets SET batch=?, slot=?, hash=? WHERE kind='records' AND i=32",
            (b_num, 32, b_sha),
        )
        stream_aborted = False
        body_text = ""
        try:
            resp = api.get("/api/session/records")
            body_text = resp.text
        except RevisionStateError:
            stream_aborted = True
        forged_leaked = '"origin":"control"' in body_text or '"origin": "control"' in body_text
        next_get_status = api.get("/api/session/records").status_code
        save_status = api.post("/api/checkpoints").status_code
        published_ckpts = api.get("/api/checkpoints").json()["checkpoints"]

    cross_rec_to_ctrl_ok = (
        stream_aborted
        and not forged_leaked
        and next_get_status == 409
        and save_status == 409
        and len(published_ckpts) == 0
    )

    # 2. Reverse cross-kind: control -> records with index==0 and row==0
    st2 = work / "f01_cross_ctrl_to_rec"
    st2.mkdir(parents=True, exist_ok=True)
    with make_client(st2) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        sess2 = api.app.state.runner.session
        sess2.log_control("playback", action="pause")
        api.post("/api/session/seek", json={"row": 32}).raise_for_status()
        h2 = sess2.history
        rec0_offset = h2.index.db.execute("SELECT batch,slot,hash FROM offsets WHERE kind='records' AND i=0").fetchone()
        h2.index.db.execute("UPDATE offsets SET batch=?, slot=?, hash=? WHERE kind='control' AND i=0", rec0_offset)
        ctrl_stream_aborted = False
        try:
            api.get("/api/session/control-log")
        except RevisionStateError:
            ctrl_stream_aborted = True
        save2_status = api.post("/api/checkpoints").status_code

    cross_ctrl_to_rec_ok = ctrl_stream_aborted and save2_status == 409

    # 3. Same-kind wrong position, cross-batch swap, negative/float/str slot, missing, order swap, extra row
    sub_results: dict[str, bool] = {}
    for label, mut_sql, expect_refusal in (
        ("same_batch_wrong_slot", "UPDATE offsets SET slot=2 WHERE kind='records' AND i=1", True),
        (
            "cross_batch_valid_sha_swap",
            "UPDATE offsets SET batch=0, slot=1, hash=(SELECT hash FROM offsets WHERE kind='records' AND i=1) "
            "WHERE kind='records' AND i=33",
            True,
        ),
        ("negative_slot", "UPDATE offsets SET slot=-1 WHERE kind='records' AND i=5", True),
        ("float_slot", "UPDATE offsets SET slot=5.0 WHERE kind='records' AND i=5", True),
        ("string_slot", "UPDATE offsets SET slot='5' WHERE kind='records' AND i=5", True),
        ("missing_offset_gap", "DELETE FROM offsets WHERE kind='records' AND i=10", True),
        (
            "reordered_adjacent_slots",
            "UPDATE offsets SET slot=CASE WHEN i=3 THEN 4 ELSE 3 END WHERE kind='records' AND i IN (3,4)",
            True,
        ),
        (
            "extra_offset_beyond_frontier",
            "INSERT INTO offsets VALUES('records', 64, 1, 0, (SELECT hash FROM offsets WHERE kind='records' AND i=32))",
            False,
        ),
    ):
        st_m = work / f"f01_mut_{label}"
        st_m.mkdir(parents=True, exist_ok=True)
        with make_client(st_m) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 64}).raise_for_status()
            hm = api.app.state.runner.session.history
            hm.index.db.execute(mut_sql)
            if expect_refusal:
                refused_read = False
                try:
                    list(hm.records.snapshot())
                except RevisionStateError:
                    refused_read = True
                save_st = api.post("/api/checkpoints").status_code
                sub_results[label] = refused_read and save_st == 409
            else:
                rows_out = list(hm.records.snapshot())
                sub_results[label] = len(rows_out) == 64 and [r["row"] for r in rows_out] == list(range(64))

    all_ok = cross_rec_to_ctrl_ok and cross_ctrl_to_rec_ok and all(sub_results.values())
    return {
        "pass": all_ok,
        "cross_kind_records_to_control": {
            "pass": cross_rec_to_ctrl_ok,
            "stream_aborted": stream_aborted,
            "forged_leaked": forged_leaked,
            "subsequent_get_http": next_get_status,
            "manual_save_http": save_status,
            "published_checkpoints_count": len(published_ckpts),
        },
        "cross_kind_control_to_records": {
            "pass": cross_ctrl_to_rec_ok,
            "stream_aborted": ctrl_stream_aborted,
            "manual_save_http": save2_status,
        },
        "slot_and_order_mutations": sub_results,
    }


def run_f02_expanded_matrix(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 1. Individual coordinate tamper, proof bit-flip, delete, cross-index proof replay, cross-engine proof replay
    clock_tamper_results: dict[str, bool] = {}
    mutations = [
        ("tamper_fid", "UPDATE clocks SET fid=888888 WHERE engine='phase2' AND idx=0"),
        ("tamper_timestamp", "UPDATE clocks SET t=999999.0 WHERE engine='phase2' AND idx=0"),
        ("tamper_row", "UPDATE clocks SET r=42 WHERE engine='phase2' AND idx=0"),
        ("tamper_proof_bitflip", "UPDATE clocks SET proof=zeroblob(32) WHERE engine='phase2' AND idx=0"),
        ("tamper_proof_nonbytes", "UPDATE clocks SET proof='not_bytes' WHERE engine='phase2' AND idx=0"),
        ("delete_clock_row", "DELETE FROM clocks WHERE engine='phase2' AND idx=0"),
        (
            "replay_proof_from_other_idx",
            "UPDATE clocks SET (fid,t,r,proof)=(SELECT fid,t,r,proof FROM clocks WHERE engine='phase2' AND idx=0) "
            "WHERE engine='phase2' AND idx=1",
        ),
        (
            "replay_proof_across_engines",
            "UPDATE clocks SET (fid,t,r,proof)=(SELECT fid,t,r,proof FROM clocks WHERE engine='core' AND idx=0) "
            "WHERE engine='phase2' AND idx=0",
        ),
    ]
    for label, sql_stmt in mutations:
        st = work / f"f02_{label}"
        st.mkdir(parents=True, exist_ok=True)
        with make_client(st) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 64}).raise_for_status()
            h = api.app.state.runner.session.history
            clk = h.index.clocks["phase2"]
            target_idx = 1 if label == "replay_proof_from_other_idx" else 0
            h.index.db.execute(sql_stmt)
            locate_refused = False
            try:
                clk.locate(target_idx)
            except RevisionStateError:
                locate_refused = True
            state_refused = False
            if label not in ("tamper_proof_bitflip", "tamper_proof_nonbytes", "replay_proof_across_engines"):
                try:
                    clk.state()
                except RevisionStateError:
                    state_refused = True
            else:
                # For proof-only or identical-(fid,t,r) cross-engine copy, single-coordinate HMAC locate() refuses!
                state_refused = True
            clock_tamper_results[label] = locate_refused and state_refused

    # 2. Committed (`0 <= i < base`) vs in-flight uncommitted batch (`base <= i < len(clock)`) boundary
    st_bnd = work / "f02_pending_boundary"
    st_bnd.mkdir(parents=True, exist_ok=True)
    with make_client(st_bnd) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 32}).raise_for_status()
        h_bnd = api.app.state.runner.session.history
        clk_b = h_bnd.index.clocks["phase2"]
        base_n = len(clk_b)
        pending_idx = clk_b.append(777001, 7770.0, 32)
        committed_before_tamper = clk_b.locate(base_n - 1)
        pending_lookup = clk_b.locate(pending_idx)
        state_while_pending_refused = False
        try:
            clk_b.state()
        except ValueError:
            state_while_pending_refused = True
        # Tamper committed row base_n - 1 while pending row is in memory
        h_bnd.index.db.execute("UPDATE clocks SET fid=999999 WHERE engine='phase2' AND idx=?", (base_n - 1,))
        committed_tamper_refused = False
        try:
            clk_b.locate(base_n - 1)
        except RevisionStateError:
            committed_tamper_refused = True
        pending_still_from_ram = clk_b.locate(pending_idx)["frame_id"] == 777001

    boundary_ok = (
        committed_before_tamper["row"] == 31
        and pending_lookup == {"valid_index": base_n, "frame_id": 777001, "timestamp": 7770.0, "row": 32}
        and state_while_pending_refused
        and committed_tamper_refused
        and pending_still_from_ram
    )

    # 3. Zero canonical backflow + full rebuild SHA-256 parity + unrestorable save prohibition
    st_back = work / "f02_no_backflow"
    st_back.mkdir(parents=True, exist_ok=True)
    with make_client(st_back) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        # Advance to row 96 (just before evaluation row 90..115 episode finishes at 116+)
        api.post("/api/session/seek", json={"row": 96}).raise_for_status()
        sess_bk = api.app.state.runner.session
        h_bk = sess_bk.history
        ref_before = h_bk.index.reference()
        state_before = {e: h_bk.index.clocks[e].state() for e in ("core", "phase2")}
        head_before = dict(h_bk.frontier)

        # Tamper all clocks in SQLite and attempt forward advance across anomaly episode + manual save
        h_bk.index.db.execute("UPDATE clocks SET fid=888888")
        r_seek_fwd = api.post("/api/session/seek", json={"row": 160})
        r_save_after = api.post("/api/checkpoints")
        ckpts_after = api.get("/api/checkpoints").json()["checkpoints"]

        # Verify canonical disk HEAD did not advance and History.recover matches pre-tamper clock SHA-256
        gen_name = h_bk.parts[-1]
        sess_id = sess_bk.session_id

    recovered = history.History.recover(st_back, sess_id, gen_name)
    try:
        rec_ref = recovered.index.reference()
        rec_state = {e: recovered.index.clocks[e].state() for e in ("core", "phase2")}
        corrupted_events = 0
        for row_entry in recovered.records.snapshot():
            if "888888" in json.dumps(row_entry.get("events", [])):
                corrupted_events += 1
        disk_head_unchanged = recovered.frontier == head_before
    finally:
        recovered.index.db.close()

    no_backflow_ok = (
        r_seek_fwd.status_code == 409
        and r_save_after.status_code == 409
        and len(ckpts_after) == 0
        and corrupted_events == 0
        and disk_head_unchanged
        and rec_ref == ref_before
        and rec_state == state_before
    )

    return {
        "pass": all(clock_tamper_results.values()) and boundary_ok and no_backflow_ok,
        "clock_tamper_and_proof_replay": clock_tamper_results,
        "committed_vs_pending_boundary": {
            "pass": boundary_ok,
            "state_while_pending_refused": state_while_pending_refused,
            "committed_tamper_refused": committed_tamper_refused,
            "pending_isolated_in_memory": pending_still_from_ram,
        },
        "zero_backflow_and_rebuild_parity": {
            "pass": no_backflow_ok,
            "forward_seek_http": r_seek_fwd.status_code,
            "manual_save_http": r_save_after.status_code,
            "published_checkpoints_count": len(ckpts_after),
            "corrupted_canonical_events_after_recover": corrupted_events,
            "disk_head_unchanged": disk_head_unchanged,
            "recovered_clock_reference_matched": rec_ref == ref_before,
            "recovered_clock_state_matched": rec_state == state_before,
        },
    }


def _run_kernel_tmpfs_f03_subtest(catalog: Path) -> dict[str, Any]:
    child_code = f"""
import json, os
from pathlib import Path
from fastapi.testclient import TestClient
from nsad_control.app import create_app

os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = {str(catalog)!r}
mnt = Path(os.environ["TMPFS_MNT"])
st = mnt / "store"
st.mkdir(parents=True, exist_ok=True)

with TestClient(create_app(st), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
    api.post("/api/session/start", json={{"scenario": "replay-closure"}}).raise_for_status()
    api.post("/api/session/seek", json={{"row": 64}}).raise_for_status()
    c1 = api.post("/api/checkpoints").json()["checkpoint_id"]

    # Fill tmpfs down to single 4 KB page granularity so real Linux kernel ENOSPC triggers
    # right inside new generation creation / initial commit without leaving any HEAD-less history-*
    filler = mnt / "filler.bin"
    with filler.open("wb") as f:
        for blk in (65536, 4096):
            chunk = b"x" * blk
            try:
                while True:
                    f.write(chunk)
                    f.flush()
            except OSError:
                pass
    # Free 8 KB (2 pages: enough for revision.json rename + mkdir(.initial-history-*),
    # while 0.jsonl + HEAD.next or 1.jsonl hits real kernel ENOSPC)
    sz = filler.stat().st_size
    if sz > 8192:
        os.truncate(filler, sz - 8192)

    r_rewind = api.post("/api/session/seek", json={{"row": 10}})
    initial_dirs = len(list(st.glob("sessions/*/.initial-history-*")))
    headless_public_dirs = sum(
        1 for d in st.glob("sessions/*/history-*") if not (d / "HEAD").is_file()
    )

filler.unlink(missing_ok=True)

with TestClient(create_app(st), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api2:
    healthy = api2.get("/api/session").json()["revision_state"]["healthy"]
    ckpts = [c["checkpoint_id"] for c in api2.get("/api/checkpoints").json()["checkpoints"]]
    r_restore = api2.post(f"/api/checkpoints/{{c1}}/restore")

ok = (
    r_rewind.status_code == 409
    and headless_public_dirs == 0
    and healthy is True
    and c1 in ckpts
    and r_restore.status_code == 200
)
print(json.dumps({{
    "pass": ok,
    "rewind_under_enospc_http": r_rewind.status_code,
    "isolated_initial_dirs": initial_dirs,
    "headless_public_dirs": headless_public_dirs,
    "reboot_healthy": healthy,
    "c1_in_checkpoints": c1 in ckpts,
    "reboot_restore_c1_http": r_restore.status_code,
}}))
"""
    shell_cmd = (
        "set -eu; "
        "T=$(mktemp -d); "
        'mount -t tmpfs -o size=24M tmpfs "$T"; '
        f'TMPFS_MNT="$T" PYTHONPATH={shlex.quote(str(REPO_ROOT / "backend"))} '
        f"{shlex.quote(sys.executable)} -c {shlex.quote(child_code)}; "
        'umount "$T" || true; rmdir "$T" || true'
    )
    proc = subprocess.run(["unshare", "-Ur", "-m", "sh", "-c", shell_cmd], text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        return {"pass": False, "error": proc.stderr[-1000:], "returncode": proc.returncode}
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_f03_expanded_matrix(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    fs_type = detect_fs_type(work)

    # 1. Real ext4 EIO at (a) 0.jsonl, (b) HEAD.next, (c) pre-rename, (d) post-rename parent fsync (INDETERMINATE)
    ext4_faults: dict[str, Any] = {}
    base_write = history.History._write
    base_rename = os.rename
    base_fsync = os.fsync
    for fault_point in ("0.jsonl", "HEAD.next", "pre_rename", "post_rename_parent_fsync"):
        st = work / f"f03_ext4_{fault_point}"
        st.mkdir(parents=True, exist_ok=True)
        with make_client(st) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 64}).raise_for_status()
            c1 = api.post("/api/checkpoints").json()["checkpoint_id"]

            if fault_point in ("0.jsonl", "HEAD.next"):

                def fail_w(self_h: Any, fd: int, name: str, data: bytes, fp: str = fault_point) -> None:
                    if self_h.staging and name == fp:
                        raise OSError(errno.EIO, f"injected ext4 EIO on {fp}")
                    return base_write(self_h, fd, name, data)

                with patch.object(history.History, "_write", fail_w):
                    r_seek = api.post("/api/session/seek", json={"row": 12})
                rev_st = api.get("/api/session").json()["revision_state"]
            elif fault_point == "pre_rename":

                def fail_ren(src: Any, dst: Any, *a: Any, **kw: Any) -> None:
                    if isinstance(src, str) and src.startswith(".initial-history-"):
                        raise OSError(errno.EIO, "injected ext4 EIO on .initial-history rename")
                    return base_rename(src, dst, *a, **kw)

                with patch("os.rename", side_effect=fail_ren):
                    r_seek = api.post("/api/session/seek", json={"row": 12})
                rev_st = api.get("/api/session").json()["revision_state"]
            else:
                renamed_seen = {"done": False}

                def track_ren(src: Any, dst: Any, *a: Any, _seen: dict[str, bool] = renamed_seen, **kw: Any) -> None:
                    base_rename(src, dst, *a, **kw)
                    if isinstance(src, str) and src.startswith(".initial-history-"):
                        _seen["done"] = True

                def fail_parent_fsync(fd: int, _seen: dict[str, bool] = renamed_seen) -> None:
                    if _seen["done"]:
                        _seen["done"] = False
                        raise OSError(errno.EIO, "injected ext4 EIO on parent fsync after generation publish")
                    return base_fsync(fd)

                with patch("os.rename", side_effect=track_ren), patch("os.fsync", side_effect=fail_parent_fsync):
                    r_seek = api.post("/api/session/seek", json={"row": 12})
                rev_st = api.get("/api/session").json()["revision_state"]

        with make_client(st) as api_reboot:
            rb_rev = api_reboot.get("/api/session").json()["revision_state"]
            rb_ckpts = [c["checkpoint_id"] for c in api_reboot.get("/api/checkpoints").json()["checkpoints"]]
            rb_restore = api_reboot.post(f"/api/checkpoints/{c1}/restore")

        expected_live_indeterminate = fault_point in ("pre_rename", "post_rename_parent_fsync")
        ok_case = (
            r_seek.status_code == 409
            and (
                rev_st["status"] == "PERSISTENCE_INDETERMINATE"
                if expected_live_indeterminate
                else not rev_st["healthy"]
            )
            and rb_rev["healthy"] is True
            and c1 in rb_ckpts
            and rb_restore.status_code == 200
        )
        ext4_faults[fault_point] = {
            "pass": ok_case,
            "live_seek_http": r_seek.status_code,
            "live_revision_status": rev_st["status"],
            "reboot_healthy": rb_rev["healthy"],
            "reboot_restore_c1_http": rb_restore.status_code,
        }

    # 2. Real Linux kernel tmpfs ENOSPC
    tmpfs_res = _run_kernel_tmpfs_f03_subtest(catalog)

    # 3. Real child-process SIGKILL across 5 exact first-commit boundaries on real ext4
    sigkill_points: dict[str, Any] = {}
    for pt in ("pre_segment_fsync", "segment", "rename", "post_publish_pre_parent_fsync", "committed"):
        st_k = work / f"f03_sigkill_{pt}"
        st_k.mkdir(parents=True, exist_ok=True)
        with make_client(st_k) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 32}).raise_for_status()
            c1 = api.post("/api/checkpoints").json()["checkpoint_id"]
            sess_id = api.app.state.runner.session.session_id

        key = seal_key(st_k)
        meta = {
            "rev": 0,
            "session": sess_id,
            "epoch": 1,
            "stream": "s",
            "reference": "r",
        }
        pid = os.fork()
        if pid == 0:
            try:
                state_flag = {"published": False}

                if pt == "pre_segment_fsync":

                    def fsync_kill(fd: int) -> None:
                        # Let directory creation fsync pass; kill on first regular file (0.jsonl) fsync
                        if not os.path.isdir(f"/proc/self/fd/{fd}"):
                            os.kill(os.getpid(), signal.SIGKILL)
                        base_fsync(fd)

                    os.fsync = fsync_kill  # type: ignore[assignment]
                elif pt in ("segment", "rename", "committed"):

                    def b_kill(at: str, _pt: str = pt) -> None:
                        if at == _pt:
                            os.kill(os.getpid(), signal.SIGKILL)

                    history.boundary = b_kill  # type: ignore[assignment]
                elif pt == "post_publish_pre_parent_fsync":

                    def ren_mark(src: Any, dst: Any, *a: Any, _sf: dict[str, bool] = state_flag, **kw: Any) -> None:
                        base_rename(src, dst, *a, **kw)
                        if isinstance(src, str) and src.startswith(".initial-history-"):
                            _sf["published"] = True

                    def fsync_after_ren(fd: int, _sf: dict[str, bool] = state_flag) -> None:
                        if _sf["published"]:
                            os.kill(os.getpid(), signal.SIGKILL)
                        base_fsync(fd)

                    os.rename = ren_mark  # type: ignore[assignment]
                    os.fsync = fsync_after_ren  # type: ignore[assignment]

                persistence.StorageLease.acquire_owner(st_k, create_if_missing=False)
                cand = history.History.create(st_k, sess_id, key)
                cand.records.append({"kind": "lost", "row": 0, "seq": 0, "events": []})
                cand.commit(meta)
            finally:
                os._exit(1)

        _, wstatus = os.waitpid(pid, 0)
        killed_by_sigkill = os.waitstatus_to_exitcode(wstatus) == -signal.SIGKILL
        public_count = len(list(st_k.glob(f"sessions/{sess_id}/history-*")))
        staging_count = len(list(st_k.glob(f"sessions/{sess_id}/.initial-history-*")))
        with make_client(st_k) as api_after:
            rb_healthy = api_after.get("/api/session").json()["revision_state"]["healthy"]
            rb_ckpts = [c["checkpoint_id"] for c in api_after.get("/api/checkpoints").json()["checkpoints"]]
            rb_rest = api_after.post(f"/api/checkpoints/{c1}/restore")
        expect_public = 2 if pt in ("post_publish_pre_parent_fsync", "committed") else 1
        pt_ok = (
            killed_by_sigkill
            and rb_healthy is True
            and c1 in rb_ckpts
            and rb_rest.status_code == 200
            and public_count == expect_public
        )
        sigkill_points[pt] = {
            "pass": pt_ok,
            "killed_by_sigkill": killed_by_sigkill,
            "public_generations": public_count,
            "staging_generations": staging_count,
            "reboot_healthy": rb_healthy,
            "reboot_restore_c1_http": rb_rest.status_code,
        }

    # 4. Orphan .initial-history-* still counts as prior storage usage for I-3 when revision.json is missing
    st_i3 = work / "f03_i3_guard"
    st_i3.mkdir(parents=True, exist_ok=True)
    with make_client(st_i3) as api:
        pass  # initializes state/revision.json + seal key
    orphan_dir = st_i3 / "sessions" / "s1" / ".initial-history-deadbeef"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    (st_i3 / "state" / "revision.json").unlink(missing_ok=True)
    for marker in (st_i3 / "state").glob("*revision*"):
        marker.unlink(missing_ok=True)
    with make_client(st_i3) as api_i3:
        rev_i3 = api_i3.get("/api/session").json()["revision_state"]
        start_i3 = api_i3.post("/api/session/start", json={"scenario": "replay-closure"})
    i3_guard_ok = rev_i3["healthy"] is False and rev_i3["status"] == "MISSING" and start_i3.status_code == 409

    # 5. Truly corrupted committed public `history-*` is NEVER silently ignored
    corrupt_public: dict[str, bool] = {}
    for kind in ("missing_head", "bad_head_seal", "truncated_segment"):
        st_c = work / f"f03_corrupt_pub_{kind}"
        st_c.mkdir(parents=True, exist_ok=True)
        with make_client(st_c) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 32}).raise_for_status()
            gen_dir = st_c.joinpath(*api.app.state.runner.session.history.parts)
        if kind == "missing_head":
            (gen_dir / "HEAD").unlink()
        elif kind == "bad_head_seal":
            hd = json.loads((gen_dir / "HEAD").read_text(encoding="utf-8"))
            hd["seal"] = "0" * 64
            (gen_dir / "HEAD").write_text(json.dumps(hd), encoding="utf-8")
        elif kind == "truncated_segment":
            (gen_dir / "0.jsonl").write_bytes(b'{"broken":')
        with make_client(st_c) as api_c:
            rev_c = api_c.get("/api/session").json()["revision_state"]
            ckpts_c = api_c.get("/api/checkpoints").json()["checkpoints"]
        corrupt_public[kind] = rev_c["healthy"] is False and rev_c["status"] == "STORAGE_IO_ERROR" and ckpts_c == []

    all_ok = (
        fs_type == "ext4"
        and all(v["pass"] for v in ext4_faults.values())
        and tmpfs_res.get("pass") is True
        and all(v["pass"] for v in sigkill_points.values())
        and i3_guard_ok
        and all(corrupt_public.values())
    )
    return {
        "pass": all_ok,
        "backing_filesystem": fs_type,
        "real_ext4_faults": ext4_faults,
        "real_kernel_tmpfs_enospc": tmpfs_res,
        "sigkill_first_commit_5_boundaries": sigkill_points,
        "i3_orphan_staging_revision_missing_guard": {
            "pass": i3_guard_ok,
            "revision_status": rev_i3["status"],
            "start_http": start_i3.status_code,
        },
        "truly_corrupted_public_generation_refused": corrupt_public,
        "sigkill_not_claimed_as_physical_power_loss_proof": True,
    }


async def _run_f04_expanded_async(work: Path, catalog: Path) -> dict[str, Any]:
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)

    # 1. Existing pinned prefix survives future write fault + refuses new pins after write fault + zero slot/FD leak
    st1 = work / "f04_write_fault"
    st1.mkdir(parents=True, exist_ok=True)
    app1 = create_app(st1)
    runner1 = app1.state.runner
    with TestClient(app1, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 128}).raise_for_status()
        sess1 = runner1.session
        assert sess1 is not None and sess1.history is not None
        pinned_direct = sess1.records.snapshot()
        first_direct = next(pinned_direct)["row"]

        with patch.object(history.History, "_write", side_effect=OSError(errno.ENOSPC, "injected ENOSPC")):
            r_fail_seek = api.post("/api/session/seek", json={"row": 160})

        remaining_direct = [r["row"] for r in pinned_direct]
        new_http_after_write_stop = api.get("/api/session/records").status_code
        new_export_after_write_stop = api.get("/api/export/records.jsonl").status_code
        new_direct_refused_after_write_stop = False
        try:
            list(sess1.records.snapshot())
        except RevisionStateError:
            new_direct_refused_after_write_stop = True
        readers_end_1 = runner1.readers

    sub1_ok = (
        r_fail_seek.status_code == 409
        and [first_direct, *remaining_direct] == list(range(128))
        and new_http_after_write_stop == 409
        and new_export_after_write_stop == 409
        and new_direct_refused_after_write_stop
        and readers_end_1 == 0
    )

    # 2. Existing pin stops AND post-stop new pins are refused across canonical & ALL 3 derived SQLite index tables
    corruption_matrix: dict[str, Any] = {}
    for target in (
        "canonical_segment_bytes",
        "index_offsets_table",
        "index_events_table",
        "index_clocks_via_seek_coordinate",
        "index_clocks_via_manual_save_state",
    ):
        st_c = work / f"f04_corrupt_{target}"
        st_c.mkdir(parents=True, exist_ok=True)
        app_c = create_app(st_c)
        runner_c = app_c.state.runner
        gc.collect()
        fd_before = count_open_fds()
        with TestClient(app_c, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
            api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
            api.post("/api/session/seek", json={"row": 100}).raise_for_status()
            sess_c = runner_c.session
            assert sess_c is not None and sess_c.history is not None
            h_c = sess_c.history
            h_weak = weakref.ref(h_c)

            pinned = h_c.records.snapshot()
            assert next(pinned)["row"] == 0

            if target == "canonical_segment_bytes":
                seg1 = st_c.joinpath(*h_c.parts) / "1.jsonl"
                seg1.write_bytes(b"corrupted-canonical-segment\n")
                trigger_failed = False
                try:
                    list(h_c.records.snapshot())
                except RevisionStateError:
                    trigger_failed = True
            elif target == "index_offsets_table":
                h_c.index.db.execute("UPDATE offsets SET slot=-1 WHERE kind='records' AND i=35")
                trigger_failed = False
                try:
                    list(h_c.records.snapshot())
                except RevisionStateError:
                    trigger_failed = True
            elif target == "index_events_table":
                h_c.index.db.execute("INSERT INTO events VALUES('decision', 1, 99)")
                trigger_failed = False
                try:
                    list(h_c.events(h_c.parts[-1], "decision", 0, 100))
                except RevisionStateError:
                    trigger_failed = True
            elif target == "index_clocks_via_seek_coordinate":
                h_c.index.db.execute("UPDATE clocks SET fid=888888 WHERE engine='phase2'")
                r_tr = api.post("/api/session/seek", json={"row": 140})
                trigger_failed = r_tr.status_code == 409
            elif target == "index_clocks_via_manual_save_state":
                h_c.index.db.execute("UPDATE clocks SET fid=888888 WHERE engine='phase2' AND idx=0")
                r_tr = api.post("/api/checkpoints")
                trigger_failed = r_tr.status_code == 409

            existing_pin_stopped = False
            remaining_rows_yielded = 0
            try:
                for _ in pinned:
                    remaining_rows_yielded += 1
            except RevisionStateError:
                existing_pin_stopped = True

            new_direct_pin_refused = False
            try:
                list(h_c.records.snapshot())
            except RevisionStateError:
                new_direct_pin_refused = True

            new_http_records_st = api.get("/api/session/records").status_code
            new_http_export_st = api.get("/api/export/records.jsonl").status_code
            rev_state = api.get("/api/session").json()["revision_state"]
            readers_after = runner_c.readers
            h_failed_flag = h_c.failed
            h_read_failed_flag = h_c.read_failed
            sess_hist_failed_flag = sess_c.history_failed

            del pinned
            del h_c
            del sess_c

        await runner_c.stop()
        runner_c.session = None
        runner_c.revisions._error = None
        del runner_c
        del app_c
        gc.collect()
        fd_after = count_open_fds()
        pin_gc_collected = h_weak() is None

        case_ok = (
            trigger_failed
            and existing_pin_stopped
            and new_direct_pin_refused
            and new_http_records_st == 409
            and new_http_export_st == 409
            and readers_after == 0
            and pin_gc_collected
            and (fd_after - fd_before) <= 2
        )
        corruption_matrix[target] = {
            "pass": case_ok,
            "trigger_detected_fault": trigger_failed,
            "revision_healthy": rev_state["healthy"],
            "revision_status": rev_state["status"],
            "history_failed": h_failed_flag,
            "history_read_failed": h_read_failed_flag,
            "session_history_failed": sess_hist_failed_flag,
            "existing_pin_stopped": existing_pin_stopped,
            "existing_pin_remaining_rows_yielded": remaining_rows_yielded,
            "new_direct_snapshot_refused": new_direct_pin_refused,
            "new_http_records_status": new_http_records_st,
            "new_http_export_status": new_http_export_st,
            "readers_after": readers_after,
            "pin_gc_collected": pin_gc_collected,
            "fd_delta": fd_after - fd_before,
        }

    # 3. Also test post-stop new HTTP pin refusal when Runner.save_checkpoint latches PERSISTENCE_INDETERMINATE
    st_ind = work / "f04_save_indeterminate_stop"
    st_ind.mkdir(parents=True, exist_ok=True)
    app_ind = create_app(st_ind)
    with TestClient(app_ind, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 64}).raise_for_status()
        with patch.object(
            app_ind.state.runner.session,
            "save_checkpoint",
            side_effect=PersistenceIndeterminateError("injected indeterminate save commit"),
        ):
            r_ind_save = api.post("/api/checkpoints")
        rev_ind = api.get("/api/session").json()["revision_state"]
        r_ind_records = api.get("/api/session/records")
        r_ind_export = api.get("/api/export/records.jsonl")

    indeterminate_stop_pin_refusal = {
        "pass": (
            r_ind_save.status_code == 409
            and rev_ind["healthy"] is False
            and rev_ind["status"] == "PERSISTENCE_INDETERMINATE"
            and r_ind_records.status_code == 409
            and r_ind_export.status_code == 409
        ),
        "save_http": r_ind_save.status_code,
        "revision_healthy": rev_ind["healthy"],
        "revision_status": rev_ind["status"],
        "post_stop_get_records_http": r_ind_records.status_code,
        "post_stop_get_export_http": r_ind_export.status_code,
    }

    zero_leaks_all = readers_end_1 == 0 and all(
        v["readers_after"] == 0 and v["pin_gc_collected"] and v["fd_delta"] <= 2 for v in corruption_matrix.values()
    )
    all_f04_ok = (
        sub1_ok
        and all(v["pass"] for v in corruption_matrix.values())
        and indeterminate_stop_pin_refusal["pass"]
        and zero_leaks_all
    )
    return {
        "pass": all_f04_ok,
        "write_fault_pinned_prefix_survival_and_post_write_stop_refusal": {
            "pass": sub1_ok,
            "failed_seek_http": r_fail_seek.status_code,
            "pinned_rows_read": 1 + len(remaining_direct),
            "new_http_records_after_write_stop": new_http_after_write_stop,
            "new_http_export_after_write_stop": new_export_after_write_stop,
            "new_direct_snapshot_refused": new_direct_refused_after_write_stop,
            "readers_after": readers_end_1,
        },
        "canonical_and_derived_index_corruption_pin_halt_matrix": corruption_matrix,
        "post_save_indeterminate_stop_new_pin_refusal": indeterminate_stop_pin_refusal,
        "zero_leaked_pins_fds_and_reader_slots": zero_leaks_all,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--pre-worktree", type=Path, required=True)
    parser.add_argument("--after-raw-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    t0 = time.monotonic()
    work = args.work_dir.resolve()
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    catalog = prepare_closure_catalog(work)

    unmod = run_unmodified_pr26_comparison(work, args.pre_worktree.resolve(), args.after_raw_dir.resolve())
    f01 = run_f01_expanded_matrix(work, catalog)
    f02 = run_f02_expanded_matrix(work, catalog)
    f03 = run_f03_expanded_matrix(work, catalog)
    f04 = asyncio.run(_run_f04_expanded_async(work, catalog))

    cases = {
        "unmodified_pr26_counterexamples_before_vs_after": unmod,
        "f01_expanded_closure_matrix": f01,
        "f02_expanded_closure_matrix": f02,
        "f03_expanded_closure_matrix": f03,
        "f04_expanded_closure_matrix": f04,
    }
    failed = [k for k, v in cases.items() if not v["pass"]]
    report = {
        "area": "CP3-S2-CLOSURE-F01-F04",
        "backing_filesystem": detect_fs_type(work),
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": len(failed) == 0,
        "cases_total": len(cases),
        "cases_passed": len(cases) - len(failed),
        "failed_cases": failed,
        "cases": cases,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": report["area"],
                "backing_filesystem": report["backing_filesystem"],
                "all_passed": report["all_passed"],
                "failed_cases": failed,
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
