"""State-machine scan across all 7 scenarios and all 3 checkpoint kinds.

Explores multi-step operation sequences over ``create_app`` (HTTP + ``Runner`` + ``Session``),
verifying after every transition:
1. Head, timeline, completion domain, revision monotonicity and sparse control-log invariants.
2. Immediate publication and canonical restoration of every ``manual``, mid-operation ``scripted``
   (including backward-seek recomputation saves where ``control[-1]["rev"] < manifest["rev"]``)
   and internal ``auto`` checkpoint.
3. Bidirectional rejection of re-sealed control-log, kind and mixed-position mutations without
   mutating the active running session.

Usage: ``python scripts/qa2_state_machine_scan.py OUT.json``.
"""
from __future__ import annotations

import itertools
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from nsad_control import checkpoints as ck
from nsad_control.app import create_app
from nsad_control.checkpoints import (
    HOST_FILES,
    SESSION_FILES,
    CheckpointRejected,
    state_fingerprint,
)
from nsad_control.jsonsafe import dumps
from nsad_control.observer import ObservationHost, sha256_file
from nsad_control.scenarios import SCENARIOS
from nsad_control.session import Session, expected_identity, list_checkpoints

BASE = "http://127.0.0.1:8765"


def comparable(record: dict) -> str:
    return dumps({k: v for k, v in record.items() if k not in ("returned_wall_utc", "latency_ms")})


def verify_control_invariants(entries: list[dict], *, rev: int, head: int, rows: int, scenario: str) -> None:
    assert entries and [e["index"] for e in entries] == list(range(len(entries)))
    assert entries[0]["type"] == "session_started" and entries[0]["row"] == 0 and entries[0]["scenario"] == scenario
    for entry in entries:
        assert type(entry["row"]) is int and type(entry["rev"]) is int
        assert 0 <= entry["rev"] <= rev
        limit = head if entry["rev"] == rev else rows + 1
        assert 0 <= entry["row"] <= limit
    for earlier, later in itertools.pairwise(entries):
        assert (earlier["rev"], earlier["row"]) <= (later["rev"], later["row"])


def main(out: Path) -> int:
    started = time.monotonic()
    counts = {
        "transitions": 0,
        "manual_restored": 0,
        "scripted_restored": 0,
        "scripted_sparse_rev_restored": 0,
        "auto_verified": 0,
        "negative_mutations_refused": 0,
    }
    failures: list[dict] = []
    routes: dict[str, str] = {}

    with tempfile.TemporaryDirectory(prefix="nsad-state-machine-scan-") as tmp:
        storage = Path(tmp) / "var"
        with TestClient(create_app(storage), base_url=BASE, client=("127.0.0.1", 50000)) as client:
            runner = client.app.state.runner
            verified_ckpts: set[str] = set()
            verified_autos: set[tuple[str, int, str]] = set()
            max_rev = -1

            def check_step(tag: str) -> None:
                nonlocal max_rev
                counts["transitions"] += 1
                status = client.get("/api/session").json()
                listed = client.get("/api/checkpoints").json()["checkpoints"]
                disk = list_checkpoints(storage)
                if {c["checkpoint_id"] for c in listed} != {c["checkpoint_id"] for c in status["checkpoints"]} or {
                    c["checkpoint_id"] for c in listed
                } != {c["checkpoint_id"] for c in disk}:
                    failures.append({"step": tag, "error": "published checkpoint list diverged from disk"})
                    return
                session = runner.session
                if session is None:
                    return
                if not routes:
                    meta = client.get("/api/session/meta").json()
                    routes.update({k: v["execution_path"] for k, v in meta["integrity"].items()})
                desc = status["session"]
                records = client.get("/api/session/records").json()["records"]
                control = client.get("/api/session/control-log").json()["entries"]
                assert desc["head"] == session.next_row == len(records)
                assert session.rev >= max_rev
                max_rev = max(max_rev, session.rev)
                verify_control_invariants(
                    control, rev=session.rev, head=session.next_row, rows=session.rows, scenario=session.scenario.id
                )

                for item in listed:
                    cid = item["checkpoint_id"]
                    if cid in verified_ckpts:
                        continue
                    verified_ckpts.add(cid)
                    cdir = storage / "checkpoints" / cid
                    manifest = ck.read_manifest(cdir)
                    ck.validate_manifest(manifest, required_files=SESSION_FILES, name=cid)
                    saved_ctrl = [
                        json.loads(line)
                        for line in (cdir / "control.jsonl").read_text(encoding="utf-8").splitlines()
                        if line
                    ]
                    sparse = bool(saved_ctrl) and saved_ctrl[-1]["rev"] < manifest["rev"]
                    try:
                        restored = Session.restore(cid, storage)
                        restored.advance(7)
                        verify_control_invariants(
                            restored.control_log,
                            rev=restored.rev,
                            head=restored.next_row,
                            rows=restored.rows,
                            scenario=restored.scenario.id,
                        )
                        for rec in restored.records[manifest["position"]["next_row"] :]:
                            json.loads(comparable(rec))
                    except Exception as exc:  # noqa: BLE001
                        failures.append(
                            {"step": tag, "checkpoint_id": cid, "kind": manifest["kind"], "error": str(exc)}
                        )
                        continue
                    if manifest["kind"] == "scripted":
                        counts["scripted_restored"] += 1
                        if sparse:
                            counts["scripted_sparse_rev_restored"] += 1
                    else:
                        counts["manual_restored"] += 1

                for base, manifest in list(session.auto_checkpoints.items()):
                    akey = (session.session_id, base, manifest["seal"]["mac"])
                    if akey in verified_autos:
                        continue
                    verified_autos.add(akey)
                    adir = session.session_dir / "auto" / f"{base:08d}"
                    ck.validate_manifest(manifest, required_files=HOST_FILES, name=adir.name)
                    ck.verify_members(adir, manifest["files"], HOST_FILES)
                    ck.verify_seal(manifest, ck.seal_key(storage))
                    ck.verify_engine_payloads(adir, manifest["files"])
                    loaded = ObservationHost.load(session.deployment, adir, manifest["files"])
                    ck.verify_identity(loaded, manifest, expected_identity(session.deployment))
                    assert state_fingerprint(loaded) == session._auto_fingerprints[base]
                    counts["auto_verified"] += 1

            # 1. Explicit PR #7 mid-rewind scripted checkpoint trajectory + finished-end rewind trajectory
            client.post("/api/session/start", json={"scenario": "checkpoint_restart"}).raise_for_status()
            check_step("checkpoint_restart:start")
            client.post("/api/session/seek", json={"row": 700}).raise_for_status()
            check_step("checkpoint_restart:seek700")
            first_scripted = next(
                c
                for c in client.get("/api/checkpoints").json()["checkpoints"]
                if c["kind"] == "scripted" and c["position"]["next_row"] == 360
            )
            client.post(f"/api/checkpoints/{first_scripted['checkpoint_id']}/restore").raise_for_status()
            check_step("checkpoint_restart:restore_initial_scripted")
            client.post("/api/session/seek", json={"row": 700}).raise_for_status()
            check_step("checkpoint_restart:seek700_after_restore")
            client.post("/api/session/seek", json={"row": 380}).raise_for_status()
            check_step("checkpoint_restart:rewind380_mid_scripted")
            mid_scripted = next(
                c
                for c in client.get("/api/checkpoints").json()["checkpoints"]
                if c["kind"] == "scripted"
                and c["position"]["next_row"] == 360
                and c["checkpoint_id"] != first_scripted["checkpoint_id"]
            )
            client.post(f"/api/checkpoints/{mid_scripted['checkpoint_id']}/restore").raise_for_status()
            check_step("checkpoint_restart:http_restore_mid_scripted")

            # 2. Seeded stateful exploration across all 7 scenarios
            rng = random.Random(20261210)
            for scenario_id in SCENARIOS:
                client.post("/api/session/start", json={"scenario": scenario_id}).raise_for_status()
                check_step(f"{scenario_id}:start")
                rows = SCENARIOS[scenario_id].rows
                targets = [
                    min(205, rows),
                    min(70, rows),
                    min(420, rows),
                    min(250, rows),
                    0,
                    min(360, rows),
                    rows,
                ]
                for target in targets:
                    if rng.random() < 0.35:
                        cur = client.get("/api/session").json()["session"]
                        client.post(
                            "/api/session/comm-loss",
                            json={"active": not cur["comm_loss_simulated"]},
                        ).raise_for_status()
                        check_step(f"{scenario_id}:comm_toggle@{cur['head']}")
                    client.post("/api/session/seek", json={"row": target}).raise_for_status()
                    check_step(f"{scenario_id}:seek@{target}")
                    if rng.random() < 0.5:
                        client.post("/api/checkpoints", json={}).raise_for_status()
                        check_step(f"{scenario_id}:manual_save@{target}")

                # Run to finished, log speed at head == rows + 1, rewind and save
                client.post("/api/session/play", json={"speed": 0}).raise_for_status()
                deadline = time.monotonic() + 30.0
                while not client.get("/api/session").json()["session"]["finished"]:
                    assert time.monotonic() < deadline
                    time.sleep(0.02)
                client.post("/api/session/speed", json={"speed": 8}).raise_for_status()
                check_step(f"{scenario_id}:finished_speed")
                rewind_row = min(245, rows)
                client.post("/api/session/seek", json={"row": rewind_row}).raise_for_status()
                saved = client.post("/api/checkpoints", json={}).raise_for_status().json()
                check_step(f"{scenario_id}:post_finished_rewind_save@{rewind_row}")
                client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").raise_for_status()
                check_step(f"{scenario_id}:post_finished_rewind_restore@{rewind_row}")

            # 3. Negative resealed mutation suite against the sparse mid-rewind scripted checkpoint
            target_dir = storage / "checkpoints" / mid_scripted["checkpoint_id"]
            backup = storage / "scan_backup"
            shutil.copytree(target_dir, backup)
            before_live = client.get("/api/session").json()["session"]

            def reseal_control(mutator) -> None:
                shutil.rmtree(target_dir)
                shutil.copytree(backup, target_dir)
                cpath = target_dir / "control.jsonl"
                entries = [json.loads(line) for line in cpath.read_text(encoding="utf-8").splitlines() if line]
                mutator(entries)
                cpath.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
                mpath = target_dir / "manifest.json"
                manifest = json.loads(mpath.read_text(encoding="utf-8"))
                manifest["files"]["control.jsonl"] = {"sha256": sha256_file(cpath), "bytes": cpath.stat().st_size}
                manifest["seal"] = ck.seal_manifest(manifest, ck.seal_key(storage))
                mpath.write_text(json.dumps(manifest), encoding="utf-8")

            rev = mid_scripted["rev"]
            for mut in (
                lambda es: es.clear(),
                lambda es: es[0].update(scenario="normal"),
                lambda es: es.append({**es[-1], "index": len(es), "rev": rev, "row": 361}),
                lambda es: es[-1].update(row=902),
                lambda es: es.append({**es[-1], "index": len(es), "rev": rev + 1, "row": 10}),
                lambda es: es.append({**es[-1], "index": len(es), "rev": 0, "row": 360}),
            ):
                reseal_control(mut)
                resp = client.post(f"/api/checkpoints/{mid_scripted['checkpoint_id']}/restore")
                if resp.status_code != 400 or client.get("/api/session").json()["session"] != before_live:
                    failures.append({"step": "negative_mutation", "status": resp.status_code})
                else:
                    counts["negative_mutations_refused"] += 1
                with tempfile.TemporaryDirectory() as _unused:
                    try:
                        Session.restore(mid_scripted["checkpoint_id"], storage)
                        failures.append({"step": "negative_mutation_direct", "error": "unexpectedly accepted"})
                    except CheckpointRejected:
                        pass

            shutil.rmtree(target_dir)
            shutil.copytree(backup, target_dir)
            shutil.rmtree(backup)

            # 4. Healthy revision-record cross-restart resync vs fail-closed refusal on loss/corruption/rollback (I-3)
            client.post("/api/session/start", json={"scenario": "normal"}).raise_for_status()
            client.post("/api/session/seek", json={"row": 90}).raise_for_status()
            early_ckpt = client.post("/api/checkpoints", json={}).raise_for_status().json()
            client.post("/api/session/seek", json={"row": 20}).raise_for_status()
            client.post("/api/session/comm-loss", json={"active": True}).raise_for_status()
            stale_session = client.post("/api/session/seek", json={"row": 55}).raise_for_status().json()["session"]
            stale_cached = [comparable(r) for r in client.get("/api/session/records").json()["records"]]
            stale_ctrl_len = len(client.get("/api/session/control-log").json()["entries"])

        # 4a. Healthy restart with intact state/revision.json: strictly higher rev, WS full resync, 409 on stale rev
        with TestClient(create_app(storage), base_url=BASE, client=("127.0.0.1", 50000)) as healthy_client:
            restored = (
                healthy_client.post(f"/api/checkpoints/{early_ckpt['checkpoint_id']}/restore")
                .raise_for_status()
                .json()["session"]
            )
            authoritative = [comparable(r) for r in healthy_client.get("/api/session/records").json()["records"]]
            ws_query = (
                f"ws://127.0.0.1:8765/ws?session={stale_session['session_id']}"
                f"&rev={stale_session['rev']}&cursor={len(stale_cached)}&control={stale_ctrl_len}"
            )
            with healthy_client.websocket_connect(ws_query) as ws:
                msgs = []
                while not msgs or msgs[-1]["type"] != "status":
                    msgs.append(ws.receive_json())
            resets = [m for m in msgs if m["type"] == "reset"]
            rebuilt = stale_cached[: resets[0]["keep_until"]] if resets else list(stale_cached)
            for msg in (m for m in msgs if m["type"] == "records"):
                rebuilt.extend(comparable(r) for r in msg["records"])
            stale_resp = healthy_client.post(
                "/api/session/speed",
                json={"session_id": stale_session["session_id"], "rev": stale_session["rev"], "speed": 32},
            )
            if (
                restored["rev"] <= stale_session["rev"]
                or not resets
                or resets[0]["keep_until"] != 0
                or resets[0]["control_keep_until"] != 0
                or rebuilt != authoritative
                or stale_resp.status_code != 409
            ):
                failures.append({"step": "healthy_revision_restart_resync", "restored_rev": restored["rev"]})
            else:
                counts["healthy_revision_restarts_verified"] = 1

        # 4b. Fail-closed refusal on repeated loss (with +1h future mtime), corruption, and rollback
        rev_file = storage / "state" / "revision.json"
        seal_file = storage / "state" / "checkpoint-seal.key"
        rev_file.unlink()
        future_ns = time.time_ns() + 60 * 60 * 1_000_000_000
        os.utime(seal_file, ns=(seal_file.stat().st_atime_ns, future_ns))
        expected_seal = (sha256_file(seal_file), seal_file.stat().st_mtime_ns)

        fail_closed_checks = 0
        for _restart in range(2):
            with TestClient(create_app(storage), base_url=BASE, client=("127.0.0.1", 50000)) as locked_client:
                rev_state = locked_client.get("/api/session").json()["revision_state"]
                r_restore = locked_client.post(f"/api/checkpoints/{early_ckpt['checkpoint_id']}/restore")
                r_start = locked_client.post("/api/session/start", json={"scenario": "normal"})
                if (
                    rev_state["healthy"] is not False
                    or rev_state["status"] != "MISSING"
                    or r_restore.status_code != 409
                    or r_start.status_code != 409
                    or rev_file.exists()
                    or (sha256_file(seal_file), seal_file.stat().st_mtime_ns) != expected_seal
                ):
                    failures.append({"step": "missing_revision_fail_closed", "rev_state": rev_state})
                else:
                    fail_closed_checks += 1

        for expected_status, raw_text in (
            ("CORRUPTED", "{corrupted"),
            ("ROLLED_BACK", json.dumps({"last_rev": 0})),
        ):
            rev_file.write_text(raw_text, encoding="utf-8")
            with TestClient(create_app(storage), base_url=BASE, client=("127.0.0.1", 50000)) as locked_client:
                rev_state = locked_client.get("/api/session").json()["revision_state"]
                r_restore = locked_client.post(f"/api/checkpoints/{early_ckpt['checkpoint_id']}/restore")
                r_start = locked_client.post("/api/session/start", json={"scenario": "normal"})
                if (
                    rev_state["healthy"] is not False
                    or rev_state["status"] != expected_status
                    or r_restore.status_code != 409
                    or r_start.status_code != 409
                    or rev_file.read_text(encoding="utf-8") != raw_text
                ):
                    failures.append({"step": f"revision_{expected_status.lower()}_fail_closed", "rev_state": rev_state})
                else:
                    fail_closed_checks += 1
        counts["revision_fail_closed_verified"] = fail_closed_checks

    report = {
        "routes": routes,
        "counts": counts,
        "failures": failures,
        "seconds": round(time.monotonic() - started, 2),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"routes": routes, **counts, "failures": len(failures), "seconds": report["seconds"]}))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
