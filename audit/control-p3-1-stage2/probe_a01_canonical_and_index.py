#!/usr/bin/env python3
"""CP3-S2-A01 Independent Probe: Canonical JSONL, Sealed HEAD & Derived SQLite Index.

Independently tests:
1. SQLite loss & cold rebuild (`History.recover`) exact equivalence with canonical JSONL.
2. Partial deletion in `offsets` (fail-closed refusal, zero silent skip).
3. Invalid offset (bad batch / slot / sha) & same-kind valid offset swap (`records` row i <-> row j).
4. Semantic cross-kind valid offset swap (`offsets('records', k)` pointed to a genuine control-log
   line in `0.jsonl` / control batch whose `"row"` matches `k`, undetectable by segment SHA-256!)
   AND manual checkpoint save/restore integrity under `offsets` corruption (`CP3-S2-F01`).
5. Event index deletion & spurious event insertion vs `History.events()` raw scan cross-check.
6. Clock mapping tampering (`clocks` table modified/deleted): tests whether `Clock.locate()` /
   `Clock.state()` detect derived index tampering or silently bake falsified coordinates into
   canonical JSONL segments + sealed `HEAD` and into published manual checkpoints (`CP3-S2-F02`).
7. Segment corruption (byte flip, truncated JSONL, broken `previous` hash chain, missing segment,
   unreferenced trailing segment beyond `HEAD` never published).
8. `HEAD` deletion, HMAC mismatch, frontier count mismatch, and non-repair from SQLite.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from nsad_control import replay
from nsad_control.app import create_app
from nsad_control.checkpoints import seal_key, seal_manifest
from nsad_control.history import History, inspect_histories
from nsad_control.persistence import RevisionStateError

BASE_URL = "http://127.0.0.1:8765"
LOCAL_CLIENT = ("127.0.0.1", 50000)


def _prepare_spike_replay_catalog(work: Path) -> Path:
    """Create a deterministic local replay deployment with an episode-inducing anomaly window."""
    cat = work / "mini_catalog"
    cat.mkdir(parents=True, exist_ok=True)
    csv_path = work / "spike_stream.csv"
    lines = ["source_id,timestamp,p,f,tag,tag_available_at"]
    for i in range(660):
        t = i * 10
        tag = "load_a" if (i // 50) % 2 == 0 else "load_b"
        # Evaluation starts at t=5000 (i=500); inject strong spike at eval rows 5..25
        val_p = 95.0 if 505 <= i <= 525 else (10.0 + (i % 7) * 0.5)
        lines.append(f"r{i},{t},{val_p},{i * 3.0},{tag},{t}")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    spec_path = work / "spike_spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "schema": "local-replay-v1",
                "id": "replay-a01-spike",
                "dataset": "a01-audit",
                "version": "1",
                "origin": "audit",
                "data_origin": "synthetic",
                "equipment_id": "eq-a01",
                "stream_id": "eq-a01/s1",
                "time_origin": "seconds",
                "csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                "sampling_interval": 10,
                "rate_time_unit": 10,
                "reference": [0, 5000],
                "evaluation": [5000, 6600],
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
    return cat


def run_a01(work_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    cat = _prepare_spike_replay_catalog(work_dir)
    old_cat = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)

    cases: dict[str, dict[str, Any]] = {}
    try:
        # ------------------------------------------------------------------
        # Case 1: SQLite loss & cold rebuild from canonical JSONL + trailing segment non-publication
        # ------------------------------------------------------------------
        st1 = work_dir / "st_rebuild"
        app1 = create_app(st1)
        with TestClient(app1, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
            c.post("/api/session/start", json={"scenario": "replay-a01-spike"}).raise_for_status()
            c.post("/api/session/seek", json={"row": 96}).raise_for_status()
            sess = app1.state.runner.session
            hist = sess.history
            sid = sess.session_id
            gen = hist.parts[-1]
            live_records = c.get("/api/session/records").raise_for_status().json()["records"]
            live_controls = c.get("/api/session/control-log").raise_for_status().json()["entries"]
            live_clock_ref = hist.index.reference()
            live_frontier = dict(hist.frontier)
            # Destroy in-memory/temp SQLite connection to simulate total SQLite loss
            hist.index.db.close()
            mid_stream_refused = False
            try:
                r_after_db_loss = c.get("/api/session/records")
                mid_stream_refused = r_after_db_loss.status_code != 200
            except RevisionStateError:
                mid_stream_refused = True
            r_subsequent = c.get("/api/session/records")
            db_loss_refused = mid_stream_refused and r_subsequent.status_code == 409

        # Also plant an unreferenced trailing segment (number + 1) beyond sealed HEAD!
        gen_dir = st1 / "sessions" / sid / gen
        next_num = live_frontier["number"] + 1
        fake_header = dict(
            live_frontier,
            number=next_num,
            previous=live_frontier["hash"],
            n=1,
            head=live_frontier["head"] + 1,
        )
        fake_header.pop("hash", None)
        fake_header.pop("seal", None)
        fake_row = {"row": live_frontier["head"], "seq": live_frontier["head"], "kind": "lost", "events": []}
        (gen_dir / f"{next_num}.jsonl").write_bytes(
            (json.dumps(fake_header) + "\n" + json.dumps(fake_row) + "\n").encode("utf-8")
        )

        rec_hist = History.recover(st1, sid, gen)
        try:
            rebuilt_records = list(rec_hist.records.snapshot())
            rebuilt_controls = list(rec_hist.control.snapshot())
            rebuilt_clock_ref = rec_hist.index.reference()
            rebuilt_head = rec_hist.frontier["head"]
        finally:
            rec_hist.index.db.close()

        cases["a01_01_sqlite_rebuild_and_frontier_cap"] = {
            "pass": (
                db_loss_refused
                and rebuilt_records == live_records
                and rebuilt_controls == live_controls
                and rebuilt_clock_ref == live_clock_ref
                and rebuilt_head == 96
                and len(rebuilt_records) == 96
            ),
            "db_loss_refused_live": db_loss_refused,
            "rebuilt_records_count": len(rebuilt_records),
            "rebuilt_controls_count": len(rebuilt_controls),
            "clock_ref_matches": rebuilt_clock_ref == live_clock_ref,
            "trailing_unsealed_segment_ignored": rebuilt_head == 96,
        }

        # ------------------------------------------------------------------
        # Case 2: Partial offset deletion, wrong offset/hash, & same-kind row swap
        # ------------------------------------------------------------------
        st2 = work_dir / "st_offsets"
        app2 = create_app(st2)
        with TestClient(app2, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
            c.post("/api/session/start", json={"scenario": "replay-a01-spike"}).raise_for_status()
            c.post("/api/session/seek", json={"row": 64}).raise_for_status()
            h2 = app2.state.runner.session.history
            h2.cache.clear()
            h2.bytes_cached = 0
            # 2a. Swap ("records", 5) with ("records", 12) (both valid records, different row index)
            off12 = h2.index.db.execute("SELECT batch,slot,hash FROM offsets WHERE kind='records' AND i=12").fetchone()
            orig5 = h2.index.db.execute("SELECT batch,slot,hash FROM offsets WHERE kind='records' AND i=5").fetchone()
            h2.index.db.execute("UPDATE offsets SET batch=?, slot=?, hash=? WHERE kind='records' AND i=5", off12)
            h2.index.db.commit()
            same_kind_swap_caught = False
            try:
                list(h2.records.snapshot(0, 16))
            except RevisionStateError:
                same_kind_swap_caught = True
            # Reset failed flag & test partial deletion
            h2.failed = False
            h2.index.db.execute("UPDATE offsets SET batch=?, slot=?, hash=? WHERE kind='records' AND i=5", orig5)
            h2.index.db.execute("DELETE FROM offsets WHERE kind='records' AND i=7")
            h2.index.db.commit()
            partial_delete_caught = False
            try:
                list(h2.records.snapshot(0, 16))
            except RevisionStateError:
                partial_delete_caught = True
            # Reset failed flag & test wrong slot out-of-range / wrong sha
            h2.failed = False
            h2.index.db.execute("INSERT INTO offsets VALUES('records', 7, ?, ?, '0000')", (orig5[0], orig5[1]))
            h2.index.db.commit()
            bad_hash_caught = False
            try:
                list(h2.records.snapshot(0, 16))
            except RevisionStateError:
                bad_hash_caught = True

        cases["a01_02_partial_loss_wrong_hash_and_same_kind_swap"] = {
            "pass": same_kind_swap_caught and partial_delete_caught and bad_hash_caught,
            "same_kind_row_swap_caught": same_kind_swap_caught,
            "partial_offset_delete_caught": partial_delete_caught,
            "wrong_segment_hash_caught": bad_hash_caught,
        }

        # ------------------------------------------------------------------
        # Case 3: Semantic cross-kind offset swap (`records` row -> `control` line with same `row`) [CP3-S2-F01]
        # ------------------------------------------------------------------
        st3 = work_dir / "st_cross_kind_swap"
        app3 = create_app(st3)
        with TestClient(app3, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
            c.post("/api/session/start", json={"scenario": "replay-a01-spike"}).raise_for_status()
            c.post("/api/session/seek", json={"row": 64}).raise_for_status()
            # Also emit a control action at row 64 -> control batch with n=0 and entry["row"] == 64!
            c.post("/api/session/pause", json={}).raise_for_status()
            c.post("/api/session/seek", json={"row": 96}).raise_for_status()
            h3 = app3.state.runner.session.history
            h3.cache.clear()
            h3.bytes_cached = 0
            # Swap ("records", 0) to ("control", 0) [0.jsonl, slot=0, genuine sha256(0.jsonl)]
            # AND swap ("records", 64) to ("control", 2) [pause at row 64, slot=0, genuine sha256]!
            ctrl_0 = h3.index.db.execute("SELECT batch,slot,hash FROM offsets WHERE kind='control' AND i=0").fetchone()
            ctrl_pause = h3.index.db.execute(
                "SELECT batch,slot,hash FROM offsets WHERE kind='control' AND i=2"
            ).fetchone()
            h3.index.db.execute("UPDATE offsets SET batch=?, slot=?, hash=? WHERE kind='records' AND i=0", ctrl_0)
            h3.index.db.execute("UPDATE offsets SET batch=?, slot=?, hash=? WHERE kind='records' AND i=64", ctrl_pause)
            h3.index.db.commit()

            leaked_control_at_row0 = None
            leaked_control_at_row64 = None
            try:
                r_records = c.get("/api/session/records?start=0&end=66")
                cross_kind_detected_on_read = r_records.status_code != 200
                if r_records.status_code == 200:
                    recs = r_records.json()["records"]
                    if recs[0].get("origin") == "control":
                        leaked_control_at_row0 = recs[0]
                        cross_kind_detected_on_read = False
                    if len(recs) > 64 and recs[64].get("origin") == "control":
                        leaked_control_at_row64 = recs[64]
                        cross_kind_detected_on_read = False
            except RevisionStateError:
                cross_kind_detected_on_read = True

            r_save = c.post("/api/checkpoints", json={})
            save_status = r_save.status_code
            restore_status = None
            restore_detail = None
            if save_status == 200:
                cid = r_save.json()["checkpoint_id"]
                r_rest = c.post(f"/api/checkpoints/{cid}/restore")
                restore_status = r_rest.status_code
                restore_detail = r_rest.json().get("detail")

        cases["a01_03_semantic_cross_kind_offset_swap"] = {
            "pass": cross_kind_detected_on_read and save_status != 200,
            "finding_id": "CP3-S2-F01",
            "cross_kind_swap_detected_on_read": cross_kind_detected_on_read,
            "leaked_control_as_row0": leaked_control_at_row0,
            "leaked_control_as_row64": leaked_control_at_row64,
            "manual_save_http_status": save_status,
            "manual_restore_http_status": restore_status,
            "manual_restore_detail": restore_detail,
        }

        # ------------------------------------------------------------------
        # Case 4: Derived event index omission & extra event insertion
        # ------------------------------------------------------------------
        st4 = work_dir / "st_events"
        app4 = create_app(st4)
        with TestClient(app4, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
            c.post("/api/session/start", json={"scenario": "replay-a01-spike"}).raise_for_status()
            c.post("/api/session/seek", json={"row": 64}).raise_for_status()
            h4 = app4.state.runner.session.history
            g4 = h4.parts[-1]
            ev_count = h4.index.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            assert ev_count > 0, "Expected at least 1 event in spike stream"
            ev_type = h4.index.db.execute("SELECT type FROM events LIMIT 1").fetchone()[0]
            saved_events = list(h4.index.db.execute("SELECT type,r,ordinal FROM events"))
            h4.index.db.execute("DELETE FROM events WHERE type=?", (ev_type,))
            h4.index.db.commit()
            omission_caught = False
            try:
                list(h4.events(g4, ev_type, 0, 64))
            except RevisionStateError:
                omission_caught = True

            h4.failed = False
            h4.index.db.execute("DELETE FROM events")
            h4.index.db.executemany("INSERT INTO events VALUES(?,?,?)", saved_events)
            h4.index.db.execute("INSERT INTO events VALUES(?,?,?)", (ev_type, 63, 99))
            h4.index.db.commit()
            spurious_caught = False
            try:
                list(h4.events(g4, ev_type, 0, 64))
            except RevisionStateError:
                spurious_caught = True

        cases["a01_04_event_index_omission_and_spurious_detection"] = {
            "pass": omission_caught and spurious_caught,
            "indexed_events_initial": ev_count,
            "event_omission_caught": omission_caught,
            "spurious_event_caught": spurious_caught,
        }

        # ------------------------------------------------------------------
        # Case 5: Derived SQLite `clocks` tampering -> canonical JSONL contamination & unrestorable save [CP3-S2-F02]
        # ------------------------------------------------------------------
        st5 = work_dir / "st_clocks_tamper"
        app5 = create_app(st5)
        with TestClient(app5, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
            c.post("/api/session/start", json={"scenario": "replay-a01-spike"}).raise_for_status()
            c.post("/api/session/seek", json={"row": 10}).raise_for_status()
            h5 = app5.state.runner.session.history
            sid5 = app5.state.runner.session.session_id
            g5 = h5.parts[-1]
            # Tamper derived SQLite `clocks` entries (idx 0..9) with bogus future coordinates 888888
            h5.index.db.execute("UPDATE clocks SET fid=888888, t=888888.0, r=888888")
            h5.index.db.commit()
            # Advance across spike closure (rows 10..64) -> emits episode/decision/retrospective events!
            r_seek5 = c.post("/api/session/seek", json={"row": 64})
            seek_after_clock_tamper_status = r_seek5.status_code
            # Also save a manual checkpoint!
            r_save5 = c.post("/api/checkpoints", json={})
            save5_status = r_save5.status_code
            rest5_status = None
            rest5_detail = None
            if save5_status == 200:
                cid5 = r_save5.json()["checkpoint_id"]
                r_rest5 = c.post(f"/api/checkpoints/{cid5}/restore")
                rest5_status = r_rest5.status_code
                rest5_detail = r_rest5.json().get("detail")

        # Now rebuild from canonical JSONL in a fresh History.recover() and inspect canonical events!
        rec5 = History.recover(st5, sid5, g5)
        canonical_corrupted_events: list[dict[str, Any]] = []
        try:
            for rec in rec5.records.snapshot():
                for ev in rec["events"]:
                    if "888888" in json.dumps(ev):
                        canonical_corrupted_events.append({"row": rec["row"], "type": ev["type"], "event": ev})
        finally:
            rec5.index.db.close()

        cases["a01_05_clock_mapping_tamper_canonical_and_checkpoint"] = {
            "pass": (
                len(canonical_corrupted_events) == 0
                and seek_after_clock_tamper_status != 200
                and save5_status != 200
            ),
            "finding_id": "CP3-S2-F02",
            "seek_after_clock_tamper_http": seek_after_clock_tamper_status,
            "canonical_corrupted_events_surviving_recover": len(canonical_corrupted_events),
            "first_corrupted_canonical_event": canonical_corrupted_events[0] if canonical_corrupted_events else None,
            "manual_save_http_status": save5_status,
            "manual_restore_http_status": rest5_status,
            "manual_restore_detail": rest5_detail,
        }

        # ------------------------------------------------------------------
        # Case 6: Segment corruption, chain break, HEAD loss/tamper, & zero repair from SQLite
        # ------------------------------------------------------------------
        def _seed_gen(subdir: str) -> tuple[Path, str, str]:
            st = work_dir / subdir
            app = create_app(st)
            with TestClient(app, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
                c.post("/api/session/start", json={"scenario": "replay-a01-spike"}).raise_for_status()
                c.post("/api/session/seek", json={"row": 64}).raise_for_status()
                s = app.state.runner.session
                return st, s.session_id, s.history.parts[-1]

        # 6a. Segment byte corruption
        st6a, sid6a, g6a = _seed_gen("st_seg_corrupt")
        seg1 = st6a / "sessions" / sid6a / g6a / "1.jsonl"
        raw_seg1 = bytearray(seg1.read_bytes())
        raw_seg1[len(raw_seg1) // 2] ^= 0x01
        seg1.write_bytes(bytes(raw_seg1))
        seg_corrupt_refused = False
        try:
            inspect_histories(st6a)
        except RevisionStateError:
            seg_corrupt_refused = True

        # 6b. Truncated JSONL line in segment
        st6b, sid6b, g6b = _seed_gen("st_seg_trunc")
        seg1b = st6b / "sessions" / sid6b / g6b / "1.jsonl"
        seg1b.write_bytes(seg1b.read_bytes()[:-15])
        seg_trunc_refused = False
        try:
            inspect_histories(st6b)
        except RevisionStateError:
            seg_trunc_refused = True

        # 6c. Missing intermediate segment (1.jsonl removed while HEAD points to 2)
        st6c, sid6c, g6c = _seed_gen("st_seg_missing")
        (st6c / "sessions" / sid6c / g6c / "1.jsonl").unlink()
        seg_missing_refused = False
        try:
            inspect_histories(st6c)
        except RevisionStateError:
            seg_missing_refused = True

        # 6d. HEAD missing (with valid segments still on disk) -> refused, never synthesized!
        st6d, sid6d, g6d = _seed_gen("st_head_missing")
        (st6d / "sessions" / sid6d / g6d / "HEAD").unlink()
        head_missing_refused = False
        try:
            inspect_histories(st6d)
        except RevisionStateError:
            head_missing_refused = True
        head_not_synthesized = not (st6d / "sessions" / sid6d / g6d / "HEAD").exists()

        # 6e. HEAD HMAC mismatch & re-sealed HEAD with mismatched frontier count
        st6e, sid6e, g6e = _seed_gen("st_head_badseal")
        head_path = st6e / "sessions" / sid6e / g6e / "HEAD"
        head_doc = json.loads(head_path.read_text(encoding="utf-8"))
        bad_hmac_doc = dict(head_doc, seal="0" * 64)
        head_path.write_text(json.dumps(bad_hmac_doc), encoding="utf-8")
        bad_hmac_refused = False
        try:
            inspect_histories(st6e)
        except RevisionStateError:
            bad_hmac_refused = True

        # Re-seal HEAD with genuine HMAC key, altering `head` count so it disagrees with last segment header!
        resealed_mismatch = dict(head_doc, head=head_doc["head"] - 1)
        resealed_mismatch.pop("seal", None)
        resealed_mismatch["seal"] = seal_manifest(resealed_mismatch, seal_key(st6e))
        head_path.write_text(json.dumps(resealed_mismatch), encoding="utf-8")
        resealed_mismatch_refused = False
        try:
            inspect_histories(st6e)
        except RevisionStateError:
            resealed_mismatch_refused = True

        cases["a01_06_segment_and_head_integrity_refusals"] = {
            "pass": (
                seg_corrupt_refused
                and seg_trunc_refused
                and seg_missing_refused
                and head_missing_refused
                and head_not_synthesized
                and bad_hmac_refused
                and resealed_mismatch_refused
            ),
            "segment_byte_flip_refused": seg_corrupt_refused,
            "segment_truncated_refused": seg_trunc_refused,
            "intermediate_segment_missing_refused": seg_missing_refused,
            "head_missing_refused": head_missing_refused,
            "head_never_synthesized_from_segments_or_sqlite": head_not_synthesized,
            "head_bad_hmac_refused": bad_hmac_refused,
            "head_resealed_frontier_mismatch_refused": resealed_mismatch_refused,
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
        "area": "CP3-S2-A01",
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
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_a01(args.work_dir.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "CP3-S2-A01",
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
