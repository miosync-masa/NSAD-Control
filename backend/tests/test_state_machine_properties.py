"""State-machine and stateful property-based verification of NSAD-Control lifecycle invariants.

Explores combinations of operation sequences and checkpoint trigger points across:
* Forward, backward, chained and boundary seeks (including from ``finished``).
* Async playback, pause, speed changes and resume through ``Runner`` / HTTP.
* Manual checkpoints, mid-operation scripted checkpoints and internal auto checkpoints.
* Scenario and operator-simulated communication outages and post-outage recovery rows.
* Unsupported command tags (Phase 2 ``HOLD``).
* Repeated in-process restores and ``SIGKILL`` cross-process restores under distinct
  ``PYTHONHASHSEED`` values.
* Interrupted staging saves and injected failures of manual, scripted and auto saves.
* Bidirectional acceptance properties: zero false refusals of genuine published
  checkpoints and zero false acceptances of inconsistent or tampered checkpoints
  (both unsealed and re-sealed with the storage key).
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import random
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from nsad_control import checkpoints as ck
from nsad_control import runner as runner_module
from nsad_control.app import create_app
from nsad_control.checkpoints import HOST_FILES, SESSION_FILES, CheckpointRejected, state_fingerprint
from nsad_control.observer import ObservationHost, sha256_file
from nsad_control.runner import Runner
from nsad_control.scenarios import SCENARIOS
from nsad_control.session import AUTO_CHECKPOINT_ROWS, RevisionCounter, Session, expected_identity, list_checkpoints

from .conftest import canonical

BASE = "http://127.0.0.1:8765"


def _http_client(storage: Path) -> TestClient:
    return TestClient(create_app(storage), base_url=BASE, client=("127.0.0.1", 50000))


def _full_tree_snapshot(root: Path) -> dict[str, dict[str, object]]:
    tree: dict[str, dict[str, object]] = {}
    for entry in sorted([root, *root.rglob("*")]):
        st = entry.lstat()
        rel = "." if entry == root else entry.relative_to(root).as_posix()
        info: dict[str, object] = {
            "is_dir": stat.S_ISDIR(st.st_mode),
            "is_file": stat.S_ISREG(st.st_mode),
            "mode": stat.S_IMODE(st.st_mode),
            "mtime_ns": st.st_mtime_ns,
            "bytes": st.st_size if stat.S_ISREG(st.st_mode) else 0,
        }
        if stat.S_ISREG(st.st_mode):
            info["sha256"] = sha256_file(entry)
        tree[rel] = info
    return tree


def _reseal_manifest(storage: Path, directory: Path, mutate_manifest=None) -> None:
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if mutate_manifest is not None:
        mutate_manifest(manifest)
    if isinstance(manifest, dict):
        manifest["seal"] = ck.seal_manifest(manifest, ck.seal_key(storage))
    manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")


def _mutate_control_and_reseal(storage: Path, checkpoint_id: str, mutate_entries) -> None:
    directory = storage / "checkpoints" / checkpoint_id
    control_path = directory / "control.jsonl"
    entries = [json.loads(line) for line in control_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    mutate_entries(entries)
    control_path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")

    def update_files(manifest: dict) -> None:
        manifest["files"]["control.jsonl"] = {
            "sha256": sha256_file(control_path),
            "bytes": control_path.stat().st_size,
        }

    _reseal_manifest(storage, directory, update_files)


def _assert_control_log_invariants(
    entries: list[dict], *, current_rev: int, current_head: int, rows: int, scenario_id: str
) -> None:
    """Formal invariants I-4, I-5 and I-6 on a live or checkpointed control log."""
    assert entries, "control log must never be empty"
    assert [e["index"] for e in entries] == list(range(len(entries)))
    assert entries[0]["type"] == "session_started"
    assert entries[0]["row"] == 0
    assert entries[0]["scenario"] == scenario_id
    for entry in entries:
        assert isinstance(entry["type"], str) and entry["type"]
        assert entry["origin"] == "control"
        assert isinstance(entry["wall_utc"], str) and entry["wall_utc"]
        assert type(entry["row"]) is int and type(entry["rev"]) is int
        assert 0 <= entry["rev"] <= current_rev
        if entry["rev"] == current_rev:
            assert 0 <= entry["row"] <= current_head
        else:
            assert 0 <= entry["row"] <= rows + 1
    for earlier, later in zip(entries, entries[1:], strict=False):
        assert (earlier["rev"], earlier["row"]) <= (later["rev"], later["row"])


def _verify_auto_checkpoint_via_canonical_path(session: Session, base: int) -> None:
    """Verify an internal auto checkpoint by both HOST_FILES acceptance and backward-seek base selection."""
    assert base in session.auto_checkpoints
    assert base in session._auto_fingerprints
    directory = session.session_dir / "auto" / f"{base:08d}"
    manifest = ck.read_manifest(directory)
    ck.validate_manifest(manifest, required_files=HOST_FILES, name=directory.name)
    ck.verify_members(directory, manifest["files"], HOST_FILES)
    ck.verify_seal(manifest, ck.seal_key(session.storage))
    ck.verify_engine_payloads(directory, manifest["files"])
    host = ObservationHost.load(session.deployment, directory, manifest["files"])
    ck.verify_identity(host, manifest, expected_identity(session.deployment))
    assert state_fingerprint(host) == session._auto_fingerprints[base]
    if manifest["outage_prefix"] == session._outage_prefix(base):
        chosen_base, chosen_host = session._auto_base(base)
        assert chosen_base == base and chosen_host is not None
        assert state_fingerprint(chosen_host) == session._auto_fingerprints[base]


def _verify_session_checkpoint_via_canonical_path(
    storage: Path, checkpoint_id: str, *, resume_steps: int = 5
) -> Session:
    """Verify a published manual or scripted checkpoint via full Session.restore (which executes
    same-stream replay verification to saved_row) plus post-restore continuation invariants."""
    directory = storage / "checkpoints" / checkpoint_id
    manifest = ck.read_manifest(directory)
    ck.validate_manifest(manifest, required_files=SESSION_FILES, name=checkpoint_id)
    saved_control = [
        json.loads(line) for line in (directory / "control.jsonl").read_text(encoding="utf-8").splitlines() if line
    ]
    saved_row = manifest["position"]["next_row"]
    scenario_id = manifest["stream"]["scenario"]
    _assert_control_log_invariants(
        saved_control,
        current_rev=manifest["rev"],
        current_head=saved_row,
        rows=SCENARIOS[scenario_id].rows,
        scenario_id=scenario_id,
    )
    # Full product acceptance, including _verify_against_replay(0..saved_row) bit-exact state check:
    restored = Session.restore(checkpoint_id, storage)
    assert restored.next_row == saved_row == len(restored.records)
    assert not restored.finished
    assert restored.rev > manifest["rev"]
    assert restored.control_log[: len(saved_control)] == saved_control
    assert restored.control_log[len(saved_control)]["type"] == "restored"
    if resume_steps > 0:
        restored.advance(resume_steps)
        _assert_control_log_invariants(
            restored.control_log,
            current_rev=restored.rev,
            current_head=restored.next_row,
            rows=restored.rows,
            scenario_id=scenario_id,
        )
        for rec in restored.records[saved_row:]:
            json.loads(canonical(rec))
    return restored


class ReferenceControlStateMachine:
    """Executable reference state machine checking every transition and generated checkpoint."""

    def __init__(self, client: TestClient, storage: Path) -> None:
        self.client = client
        self.storage = storage
        self.runner: Runner = client.app.state.runner
        self.max_issued_rev: int = -1
        self.verified_checkpoints: set[str] = set()
        self.verified_autos: set[tuple[str, int, str]] = set()
        self.checkpoints_seen: dict[str, dict] = {}

    def assert_system_invariants(self) -> dict:
        status = self.client.get("/api/session").json()
        listed = self.client.get("/api/checkpoints").json()["checkpoints"]
        disk = list_checkpoints(self.storage)
        listed_ids = [c["checkpoint_id"] for c in listed]
        status_ids = [c["checkpoint_id"] for c in status["checkpoints"]]
        disk_ids = [c["checkpoint_id"] for c in disk]
        # Publication invariant: GET /api/checkpoints, status.checkpoints and disk never diverge.
        assert set(listed_ids) == set(status_ids) == set(disk_ids)

        session = self.runner.session
        if session is None:
            assert status["session"] is None
            return status

        desc = status["session"]
        rec_resp = self.client.get("/api/session/records").json()
        ctrl_resp = self.client.get("/api/session/control-log").json()["entries"]

        # I-1 & I-2: Head, timeline and completion domain coupling.
        assert desc["session_id"] == session.session_id == rec_resp["session_id"]
        assert desc["rev"] == session.rev == rec_resp["rev"]
        assert desc["head"] == session.next_row == rec_resp["head"] == len(rec_resp["records"])
        if desc["finished"]:
            assert desc["head"] == session.rows + 1
            assert rec_resp["records"][-1]["kind"] == "end"
            assert rec_resp["records"][-1]["row"] == session.rows
        else:
            assert 0 <= desc["head"] <= session.rows
            assert all(r["kind"] in ("frame", "lost") for r in rec_resp["records"])

        # I-3: Storage-wide revision monotonicity.
        assert session.rev >= self.max_issued_rev
        self.max_issued_rev = max(self.max_issued_rev, session.rev)

        # I-4, I-5, I-6: Sparse control-log history and revision-scoped row bounds.
        _assert_control_log_invariants(
            ctrl_resp,
            current_rev=session.rev,
            current_head=session.next_row,
            rows=session.rows,
            scenario_id=session.scenario.id,
        )

        # Outage interval domain invariant.
        for start, end, source in session.outages:
            assert source in ("scenario", "operator")
            assert 0 <= start <= session.rows
            assert end is None or start < end <= session.rows + 1

        # Verify EVERY newly generated manual or scripted checkpoint (including mid-operation saves!).
        for item in listed:
            cid = item["checkpoint_id"]
            self.checkpoints_seen[cid] = item
            if cid not in self.verified_checkpoints:
                _verify_session_checkpoint_via_canonical_path(self.storage, cid, resume_steps=11)
                self.verified_checkpoints.add(cid)

        # Verify EVERY newly generated internal auto checkpoint via its canonical restoration path.
        for base, manifest in list(session.auto_checkpoints.items()):
            key = (session.session_id, base, manifest["seal"]["mac"])
            if key not in self.verified_autos:
                _verify_auto_checkpoint_via_canonical_path(session, base)
                self.verified_autos.add(key)

        return status

    def start(self, scenario_id: str) -> dict:
        prev_rev = self.max_issued_rev
        resp = self.client.post("/api/session/start", json={"scenario": scenario_id})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["session"]["rev"] > prev_rev
        assert body["session"]["head"] == 0 and not body["session"]["finished"]
        self.assert_system_invariants()
        return body

    def seek(self, row: int) -> dict:
        before = self.client.get("/api/session").json()["session"]
        clamped = max(0, min(int(row), before["rows"]))
        is_rewind = before["finished"] or clamped < before["head"]
        resp = self.client.post(
            "/api/session/seek",
            json={"row": row, "session_id": before["session_id"], "rev": before["rev"]},
        )
        assert resp.status_code == 200, resp.text
        after = resp.json()["session"]
        assert after["head"] == clamped and not after["finished"]
        if is_rewind:
            assert after["rev"] > before["rev"]
        else:
            assert after["rev"] == before["rev"]
        self.assert_system_invariants()
        return resp.json()

    def play_briefly_and_pause(self, speed: float, sleep_s: float = 0.04) -> dict:
        before = self.client.get("/api/session").json()["session"]
        if before["finished"]:
            return self.client.get("/api/session").json()
        resp = self.client.post(
            "/api/session/play",
            json={"speed": speed, "session_id": before["session_id"], "rev": before["rev"]},
        )
        assert resp.status_code == 200, resp.text
        time.sleep(sleep_s)
        pause_resp = self.client.post(
            "/api/session/pause",
            json={"session_id": before["session_id"], "rev": before["rev"]},
        )
        assert pause_resp.status_code == 200, pause_resp.text
        self.assert_system_invariants()
        return pause_resp.json()

    def play_to_finished(self) -> dict:
        before = self.client.get("/api/session").json()["session"]
        if not before["finished"]:
            resp = self.client.post(
                "/api/session/play",
                json={"speed": 0, "session_id": before["session_id"], "rev": before["rev"]},
            )
            assert resp.status_code == 200, resp.text
            deadline = time.monotonic() + 30.0
            while not self.client.get("/api/session").json()["session"]["finished"]:
                assert time.monotonic() < deadline, "stream did not reach finished"
                time.sleep(0.02)
        return self.assert_system_invariants()

    def set_speed(self, speed: float) -> dict:
        before = self.client.get("/api/session").json()["session"]
        resp = self.client.post(
            "/api/session/speed",
            json={"speed": speed, "session_id": before["session_id"], "rev": before["rev"]},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["session"]["rev"] == before["rev"]
        self.assert_system_invariants()
        return resp.json()

    def set_comm_loss(self, active: bool) -> dict:
        before = self.client.get("/api/session").json()["session"]
        resp = self.client.post(
            "/api/session/comm-loss",
            json={"active": active, "session_id": before["session_id"], "rev": before["rev"]},
        )
        if before["finished"] and active and not before["comm_loss_simulated"]:
            assert resp.status_code == 400
            self.assert_system_invariants()
            return self.client.get("/api/session").json()
        assert resp.status_code == 200, resp.text
        self.assert_system_invariants()
        return resp.json()

    def manual_save(self) -> dict | None:
        before = self.client.get("/api/session").json()["session"]
        resp = self.client.post(
            "/api/checkpoints",
            json={"session_id": before["session_id"], "rev": before["rev"]},
        )
        if before["finished"]:
            assert resp.status_code == 400
            self.assert_system_invariants()
            return None
        assert resp.status_code == 200, resp.text
        manifest = resp.json()
        assert manifest["kind"] == "manual"
        assert manifest["position"]["next_row"] == before["head"]
        assert manifest["rev"] == before["rev"]
        self.assert_system_invariants()
        return manifest

    def restore(self, checkpoint_id: str) -> dict:
        prev_rev = self.max_issued_rev
        target_meta = self.checkpoints_seen[checkpoint_id]
        resp = self.client.post(f"/api/checkpoints/{checkpoint_id}/restore")
        assert resp.status_code == 200, resp.text
        after = resp.json()["session"]
        assert after["rev"] > prev_rev and after["rev"] > target_meta["rev"]
        assert after["head"] == target_meta["position"]["next_row"]
        assert not after["finished"]
        self.assert_system_invariants()
        return resp.json()


# --------------------------------------------------------- 1. Audit PR #7 exact reproduction


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _http_json(base: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    method = "POST" if body is not None else "GET"
    req = urllib.request.Request(base + path, data=data, method=method, headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _launch_real_backend(storage: Path, port: int, hash_seed: int) -> tuple[subprocess.Popen, str, dict]:
    env = dict(
        os.environ,
        NSAD_CONTROL_STORAGE=str(storage),
        NSAD_CONTROL_PORT=str(port),
        PYTHONHASHSEED=str(hash_seed),
    )
    proc = subprocess.Popen([sys.executable, "-m", "nsad_control"], env=env)
    base = f"http://127.0.0.1:{port}"
    for _ in range(250):
        try:
            code, health = _http_json(base, "/api/health")
            if code == 200:
                return proc, base, health
        except OSError:
            time.sleep(0.1)
    proc.kill()
    proc.wait(timeout=10)
    pytest.fail("real backend subprocess did not start")


def test_scripted_checkpoint_created_mid_backward_seek_is_published_and_restores_across_processes(storage):
    """Audit PR #7 Major: scripted save at row 360 during 700 -> 380 rewind (rev 2, control tail rev 1 row 700).

    Verifies both immediate publication after ``POST /api/session/seek`` (without needing a
    manual save to refresh the list) and warm + SIGKILL separate-process restoration under
    distinct ``PYTHONHASHSEED`` values.
    """
    port_a = _free_port()
    writer, base_a, health_a = _launch_real_backend(storage, port_a, hash_seed=11)
    try:
        assert _http_json(base_a, "/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
        assert _http_json(base_a, "/api/session/seek", {"row": 700})[0] == 200
        # Immediately published after seek without calling POST /api/checkpoints!
        initial = [
            item
            for item in _http_json(base_a, "/api/checkpoints")[1]["checkpoints"]
            if item["kind"] == "scripted" and item["position"]["next_row"] == 360
        ]
        assert len(initial) == 1
        assert _http_json(base_a, f"/api/checkpoints/{initial[0]['checkpoint_id']}/restore", {})[0] == 200
        assert _http_json(base_a, "/api/session/seek", {"row": 700})[0] == 200
        code, seek_out = _http_json(base_a, "/api/session/seek", {"row": 380})
        assert code == 200 and seek_out["seek"]["method"] == "epoch_start_full_replay"

        created = [
            item
            for item in _http_json(base_a, "/api/checkpoints")[1]["checkpoints"]
            if item["kind"] == "scripted" and item["position"]["next_row"] == 360 and item not in initial
        ]
        assert len(created) == 1
        ckpt = created[0]
        prefix = [canonical(r) for r in _http_json(base_a, "/api/session/records")[1]["records"][:360]]
        assert _http_json(base_a, "/api/session/seek", {"row": 720})[0] == 200
        full = [canonical(r) for r in _http_json(base_a, "/api/session/records")[1]["records"]]

        ckpt_dir = storage / "checkpoints" / ckpt["checkpoint_id"]
        saved_control = [
            json.loads(line) for line in (ckpt_dir / "control.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert saved_control[-1]["row"] == 700 and saved_control[-1]["rev"] < ckpt["rev"]

        # Warm restore in the writer process
        warm_code, _ = _http_json(base_a, f"/api/checkpoints/{ckpt['checkpoint_id']}/restore", {})
        assert warm_code == 200
        assert [canonical(r) for r in _http_json(base_a, "/api/session/records")[1]["records"]] == prefix
        assert _http_json(base_a, "/api/session/control-log")[1]["entries"][: len(saved_control)] == saved_control
        assert _http_json(base_a, "/api/session/seek", {"row": 720})[0] == 200
        assert [canonical(r) for r in _http_json(base_a, "/api/session/records")[1]["records"]] == full
    finally:
        writer.send_signal(signal.SIGKILL)
        assert writer.wait(timeout=10) == -signal.SIGKILL

    # Cold restore in an independent OS process with different PYTHONHASHSEED and a live session
    port_b = _free_port()
    reader, base_b, health_b = _launch_real_backend(storage, port_b, hash_seed=29)
    try:
        assert health_b["boot_id"] != health_a["boot_id"]
        assert _http_json(base_b, "/api/session/start", {"scenario": "normal"})[0] == 200
        assert _http_json(base_b, "/api/session/seek", {"row": 17})[0] == 200
        cold_code, _ = _http_json(base_b, f"/api/checkpoints/{ckpt['checkpoint_id']}/restore", {})
        assert cold_code == 200
        assert _http_json(base_b, "/api/session")[1]["session"]["head"] == 360
        assert [canonical(r) for r in _http_json(base_b, "/api/session/records")[1]["records"]] == prefix
        assert _http_json(base_b, "/api/session/control-log")[1]["entries"][: len(saved_control)] == saved_control
        assert _http_json(base_b, "/api/session/seek", {"row": 720})[0] == 200
        assert [canonical(r) for r in _http_json(base_b, "/api/session/records")[1]["records"]] == full
    finally:
        reader.terminate()
        reader.wait(timeout=10)


# ----------------------------------------- 2. Finished-stream control actions + rewind restore


def test_operations_at_finished_end_preserve_restorability_after_rewind(storage):
    """Reaching ``finished`` sets ``head = rows + 1``; control entries logged there (pause/speed)
    and outage closing must never poison checkpoints saved after a subsequent backward seek."""
    with _http_client(storage) as client:
        sm = ReferenceControlStateMachine(client, storage)
        sm.start("checkpoint_restart")
        sm.seek(880)
        sm.set_comm_loss(True)
        sm.play_to_finished()
        # At finished (head == 901 == rows + 1): pause, speed change, close open outage, refuse new outage/save.
        assert client.post("/api/session/pause", json={}).status_code == 200
        sm.set_speed(16.0)
        sm.set_comm_loss(False)  # closes [880, 901, "operator"]
        sm.set_comm_loss(True)   # refused with 400 because stream is finished
        assert sm.manual_save() is None
        # Rewind to row 250, save manually, restore, then rewind across scripted row 360 after restoring 360.
        sm.seek(250)
        manual = sm.manual_save()
        assert manual is not None
        sm.restore(manual["checkpoint_id"])
        # Also restore the scripted checkpoint from row 360, run to finished, log speed at 901, rewind 901 -> 380!
        scripted_initial = next(
            c for c in sm.checkpoints_seen.values() if c["kind"] == "scripted" and c["position"]["next_row"] == 360
        )
        sm.restore(scripted_initial["checkpoint_id"])
        sm.play_to_finished()
        sm.set_speed(4.0)  # logs row == 901 in the pre-rewind revision
        sm.seek(380)       # creates a new scripted checkpoint at row 360 whose control log ends at row 901!
        newest_scripted = next(
            c
            for c in sm.checkpoints_seen.values()
            if c["kind"] == "scripted"
            and c["position"]["next_row"] == 360
            and c["checkpoint_id"] != scripted_initial["checkpoint_id"]
        )
        sm.restore(newest_scripted["checkpoint_id"])
        sm.seek(420)


# --------------------------- 3. Multi-seed Stateful Property-Based Testing across scenarios


@pytest.mark.parametrize(
    ("seed", "scenario_sequence"),
    [
        (101, ("checkpoint_restart", "unknown_tag_hold")),
        (202, ("comm_loss", "load_switch")),
        (303, ("full_tour",)),
        (404, ("normal", "structural_deviation")),
    ],
)
def test_stateful_property_random_operation_sequences_and_all_checkpoint_kinds(
    storage, seed, scenario_sequence
):
    """Stateful PBT: explore randomized interleavings of forward/backward/chained seeks,
    play/pause/resume, speed changes, comm-loss toggles, HOLD windows, manual/scripted/auto
    saves and repeated restores; verify every invariant and every mid-operation checkpoint."""
    rng = random.Random(seed)
    with _http_client(storage) as client:
        sm = ReferenceControlStateMachine(client, storage)
        for scenario_id in scenario_sequence:
            sm.start(scenario_id)
            rows = SCENARIOS[scenario_id].rows
            anchors = sorted(
                {
                    0,
                    1,
                    3,
                    AUTO_CHECKPOINT_ROWS - 1,
                    AUTO_CHECKPOINT_ROWS,
                    AUTO_CHECKPOINT_ROWS + 1,
                    min(305, rows),
                    min(345, rows),
                    min(360, rows),
                    min(380, rows),
                    min(2 * AUTO_CHECKPOINT_ROWS, rows),
                    min(700, rows),
                    rows - 1,
                    rows,
                }
            )
            for _step in range(8):
                status = client.get("/api/session").json()["session"]
                action = rng.choices(
                    population=(
                        "seek_anchor",
                        "seek_random",
                        "chained_rewind",
                        "play_pause",
                        "play_end",
                        "speed",
                        "comm_toggle",
                        "manual_save",
                        "restore_any",
                    ),
                    weights=(24, 18, 12, 10, 6, 8, 10, 14, 12),
                    k=1,
                )[0]

                if action == "seek_anchor":
                    sm.seek(rng.choice(anchors))
                elif action == "seek_random":
                    sm.seek(rng.randint(0, rows))
                elif action == "chained_rewind":
                    high = rng.randint(min(370, rows), rows)
                    mid = rng.randint(min(180, rows), high)
                    low = rng.randint(0, mid)
                    sm.seek(high)
                    sm.seek(mid)
                    sm.seek(low)
                elif action == "play_pause":
                    sm.play_briefly_and_pause(speed=rng.choice([8.0, 32.0, 64.0, 0.0]), sleep_s=0.025)
                elif action == "play_end":
                    sm.play_to_finished()
                    if rng.random() < 0.7:
                        sm.set_speed(rng.choice([1.0, 8.0, 32.0]))
                    sm.seek(rng.choice(anchors[:-1]))
                elif action == "speed":
                    sm.set_speed(rng.choice([1.0, 4.0, 16.0, 64.0, 0.0]))
                elif action == "comm_toggle":
                    sm.set_comm_loss(not status["comm_loss_simulated"])
                elif action == "manual_save":
                    sm.manual_save()
                elif action == "restore_any" and sm.checkpoints_seen:
                    same_scenario = [
                        cid
                        for cid, meta in sm.checkpoints_seen.items()
                        if meta["stream"]["scenario"] == scenario_id
                    ]
                    pool = same_scenario or list(sm.checkpoints_seen)
                    chosen = rng.choice(pool)
                    sm.restore(chosen)
                    if rng.random() < 0.35:
                        # Exercise repeated restore of the exact same checkpoint
                        sm.restore(chosen)

            # Finalize each scenario stream: compare live continuation vs restored continuation side by side!
            if client.get("/api/session").json()["session"]["finished"]:
                sm.seek(min(250, rows))
            final_ckpt = sm.manual_save()
            assert final_ckpt is not None
            saved_head = final_ckpt["position"]["next_row"]
            cont_target = min(saved_head + 23, rows)
            sm.seek(cont_target)
            live_continued = [canonical(r) for r in client.get("/api/session/records").json()["records"]]
            live_fp = state_fingerprint(sm.runner.session.host)
            sm.restore(final_ckpt["checkpoint_id"])
            sm.seek(cont_target)
            restored_continued = [canonical(r) for r in client.get("/api/session/records").json()["records"]]
            assert restored_continued == live_continued
            assert state_fingerprint(sm.runner.session.host) == live_fp


def test_multi_scripted_checkpoint_schedule_with_hold_outage_and_save_failures(storage, monkeypatch):
    """Exercise multiple scripted save points across HOLD, outages, backward seeks and save faults."""
    base_scenario = SCENARIOS["full_tour"]
    multi_scripted = dataclasses.replace(base_scenario, checkpoint_rows=(120, 560, 950))
    monkeypatch.setitem(SCENARIOS, "full_tour", multi_scripted)

    with _http_client(storage) as client:
        sm = ReferenceControlStateMachine(client, storage)
        sm.start("full_tour")

        # 1. Inject a transient scripted-save failure at row 120 and auto-save failure at row 200
        orig_save = Session.save_checkpoint
        orig_auto = Session._save_auto
        fail_state = {"scripted_120": True, "auto_200": True}

        def flaky_save(self: Session, kind: str = "manual") -> dict:
            if kind == "scripted" and self.next_row == 120 and fail_state["scripted_120"]:
                fail_state["scripted_120"] = False
                raise OSError("injected disk fault during scripted save at row 120")
            return orig_save(self, kind)

        def flaky_auto(self: Session) -> None:
            if self.next_row == 200 and fail_state["auto_200"]:
                fail_state["auto_200"] = False
                raise OSError("injected disk fault during auto save at row 200")
            return orig_auto(self)

        monkeypatch.setattr(Session, "save_checkpoint", flaky_save)
        monkeypatch.setattr(Session, "_save_auto", flaky_auto)

        # Advance across row 120 (scripted fails), 200 (auto fails), 560 (inside/near HOLD, scripted succeeds),
        # 950 (inside scripted outage 930..970, scripted succeeds)!
        sm.seek(980)
        log = client.get("/api/session/control-log").json()["entries"]
        assert any(e["type"] == "checkpoint_save_failed" and e["row"] == 120 for e in log)
        assert any(e["type"] == "auto_checkpoint_failed" and e["base_row"] == 200 for e in log)

        # Because row-120 scripted save failed on the first pass, rewinding 980 -> 150 must now
        # succeed in creating a restorable scripted checkpoint at row 120 (with rev > old rev and
        # control log ending at row 980)!
        sm.seek(150)
        scripted_120 = [
            c
            for c in sm.checkpoints_seen.values()
            if c["kind"] == "scripted" and c["position"]["next_row"] == 120
        ]
        assert len(scripted_120) == 1
        # Also verify the mid-outage scripted checkpoint at row 950 and post-HOLD checkpoint at row 560!
        for target_row in (120, 560, 950):
            ckpt = next(
                c
                for c in sm.checkpoints_seen.values()
                if c["kind"] == "scripted" and c["position"]["next_row"] == target_row
            )
            sm.restore(ckpt["checkpoint_id"])
            sm.seek(min(target_row + 35, multi_scripted.rows))


def test_healthy_revision_record_cross_process_restore_resyncs_ws_and_refuses_stale_commands(storage):
    """Healthy I-3 control: across SIGKILL restarts with intact state/revision.json, restoring an
    older checkpoint issues a strictly higher revision, resets a stale WS client from row 0 with
    zero mismatched rows, and refuses all stale-revision HTTP commands with 409."""
    from urllib.parse import urlencode

    from websockets.sync.client import connect

    port_a = _free_port()
    writer, base_a, health_a = _launch_real_backend(storage, port_a, hash_seed=11)
    try:
        assert _http_json(base_a, "/api/session/start", {"scenario": "normal"})[0] == 200
        assert _http_json(base_a, "/api/session/seek", {"row": 90})[0] == 200
        code, ckpt = _http_json(base_a, "/api/checkpoints", {})
        assert code == 200 and ckpt["rev"] == 0
        assert _http_json(base_a, "/api/session/seek", {"row": 20})[0] == 200
        assert _http_json(base_a, "/api/session/comm-loss", {"active": True})[0] == 200
        code, moved = _http_json(base_a, "/api/session/seek", {"row": 55})
        assert code == 200
        cur_sess = moved["session"]
        assert cur_sess["rev"] == 1 > ckpt["rev"]
        cached = [canonical(r) for r in _http_json(base_a, "/api/session/records")[1]["records"]]
        assert len(cached) == 55 and json.loads(cached[20])["kind"] == "lost"
        ctrl_len = len(_http_json(base_a, "/api/session/control-log")[1]["entries"])
    finally:
        writer.send_signal(signal.SIGKILL)
        assert writer.wait(timeout=10) == -signal.SIGKILL

    rev_file = storage / "state" / "revision.json"
    assert json.loads(rev_file.read_text(encoding="utf-8"))["last_rev"] == 1

    port_b = _free_port()
    reader, base_b, health_b = _launch_real_backend(storage, port_b, hash_seed=29)
    try:
        assert health_b["boot_id"] != health_a["boot_id"]
        sys_info = _http_json(base_b, "/api/system")[1]
        assert sys_info["revision_state"]["healthy"] is True
        assert sys_info["revision_state"]["status"] == "HEALTHY"
        assert sys_info["revision_state"]["last_rev"] == 1

        code, restored = _http_json(base_b, f"/api/checkpoints/{ckpt['checkpoint_id']}/restore", {})
        assert code == 200
        restored_sess = restored["session"]
        assert restored_sess["session_id"] == cur_sess["session_id"]
        assert restored_sess["head"] == 90
        assert restored_sess["rev"] == 2 > cur_sess["rev"]
        authoritative = [canonical(r) for r in _http_json(base_b, "/api/session/records")[1]["records"]]
        assert len(authoritative) == 90 and json.loads(authoritative[20])["kind"] == "frame"

        query = urlencode(
            {"session": cur_sess["session_id"], "rev": cur_sess["rev"], "cursor": len(cached), "control": ctrl_len}
        )
        ws_url = base_b.replace("http:", "ws:") + f"/ws?{query}"
        messages = []
        with connect(ws_url, proxy=None, open_timeout=15) as sock:
            while not messages or messages[-1]["type"] != "status":
                messages.append(json.loads(sock.recv(timeout=15)))
        resets = [m for m in messages if m["type"] == "reset"]
        assert len(resets) == 1
        assert resets[0]["keep_until"] == 0 and resets[0]["control_keep_until"] == 0
        rebuilt = cached[: resets[0]["keep_until"]]
        for msg in (m for m in messages if m["type"] == "records"):
            assert msg["start"] == len(rebuilt)
            rebuilt.extend(canonical(r) for r in msg["records"])
        assert rebuilt == authoritative

        before_status = _http_json(base_b, "/api/session")[1]
        for endpoint, payload in (
            ("/api/session/play", {}),
            ("/api/session/pause", {}),
            ("/api/session/speed", {"speed": 32}),
            ("/api/session/seek", {"row": 10}),
            ("/api/session/comm-loss", {"active": True}),
            ("/api/checkpoints", {}),
        ):
            stale_code, _ = _http_json(
                base_b,
                endpoint,
                {**payload, "session_id": cur_sess["session_id"], "rev": cur_sess["rev"]},
            )
            assert stale_code == 409, endpoint
        after_status = _http_json(base_b, "/api/session")[1]
        assert after_status["playback"]["speed"] == before_status["playback"]["speed"] == 8.0
        assert after_status["session"] == before_status["session"]
    finally:
        reader.terminate()
        reader.wait(timeout=10)


@pytest.mark.parametrize("future_mtime", [False, True])
def test_repeated_revision_file_loss_fails_closed_without_issuing_revisions_or_touching_saved_files(
    storage, future_mtime
):
    """Audit PR #10 condition (I-3 fail-closed): when state/revision.json is missing in an
    already-used storage root (with current or +1h future mtime on state/checkpoint-seal.key, across
    repeated SIGKILL restarts), the backend never fabricates a revision from time/mtime, reports the
    unrecoverable reason, refuses all operations with 409, and leaves existing saved files untouched."""
    from websockets.sync.client import connect

    port_0 = _free_port()
    fresh, base_0, health_0 = _launch_real_backend(storage, port_0, hash_seed=7)
    try:
        assert _http_json(base_0, "/api/session/start", {"scenario": "normal"})[0] == 200
        assert _http_json(base_0, "/api/session/seek", {"row": 20})[0] == 200
        code, ckpt = _http_json(base_0, "/api/checkpoints", {})
        assert code == 200 and ckpt["rev"] == 0 and ckpt["position"]["next_row"] == 20
    finally:
        fresh.send_signal(signal.SIGKILL)
        assert fresh.wait(timeout=10) == -signal.SIGKILL

    rev_file = storage / "state" / "revision.json"
    rev_file.unlink()
    seal_file = storage / "state" / "checkpoint-seal.key"
    if future_mtime:
        desired_ns = time.time_ns() + 60 * 60 * 1_000_000_000
        os.utime(seal_file, ns=(seal_file.stat().st_atime_ns, desired_ns))

    def snapshot_preserved_artifacts() -> dict[str, tuple[str, int]]:
        snap: dict[str, tuple[str, int]] = {
            "state/checkpoint-seal.key": (sha256_file(seal_file), seal_file.stat().st_mtime_ns),
        }
        for path in sorted((storage / "checkpoints").rglob("*")):
            if path.is_file():
                rel = path.relative_to(storage).as_posix()
                snap[rel] = (sha256_file(path), path.stat().st_mtime_ns)
        return snap

    expected_artifacts = snapshot_preserved_artifacts()
    expected_sessions = sorted(p.name for p in (storage / "sessions").iterdir())
    boots = {health_0["boot_id"]}

    for seed in (19, 37):
        port = _free_port()
        proc, base, health = _launch_real_backend(storage, port, hash_seed=seed)
        try:
            assert health["boot_id"] not in boots
            boots.add(health["boot_id"])

            sys_code, sys_body = _http_json(base, "/api/system")
            sess_code, sess_body = _http_json(base, "/api/session")
            ckpts_code, ckpts_body = _http_json(base, "/api/checkpoints")
            assert sys_code == 200 and sess_code == 200 and ckpts_code == 200
            for rev_state in (sys_body["revision_state"], sess_body["revision_state"]):
                assert rev_state["healthy"] is False
                assert rev_state["status"] == "MISSING"
                assert rev_state["recorded_max_rev"] == 0
                assert "state/revision.json" in rev_state["reason"]
            assert sess_body["session"] is None
            assert [c["checkpoint_id"] for c in ckpts_body["checkpoints"]] == [ckpt["checkpoint_id"]]

            ws_url = base.replace("http:", "ws:") + "/ws"
            ws_msgs = []
            with connect(ws_url, proxy=None, open_timeout=15) as sock:
                while not ws_msgs or ws_msgs[-1]["type"] != "status":
                    ws_msgs.append(json.loads(sock.recv(timeout=15)))
            assert ws_msgs[-1]["revision_state"]["healthy"] is False
            assert ws_msgs[-1]["revision_state"]["status"] == "MISSING"

            for endpoint, payload in (
                (f"/api/checkpoints/{ckpt['checkpoint_id']}/restore", {}),
                ("/api/session/start", {"scenario": "normal"}),
                ("/api/session/play", {}),
                ("/api/session/pause", {}),
                ("/api/session/speed", {"speed": 32}),
                ("/api/session/seek", {"row": 10}),
                ("/api/session/comm-loss", {"active": True}),
                ("/api/checkpoints", {}),
                ("/api/system/restart", {}),
            ):
                op_code, op_body = _http_json(base, endpoint, payload)
                assert op_code == 409, (endpoint, op_code, op_body)
                assert "state/revision.json" in op_body["detail"]

            assert not rev_file.exists()
            assert snapshot_preserved_artifacts() == expected_artifacts
            assert sorted(p.name for p in (storage / "sessions").iterdir()) == expected_sessions
        finally:
            proc.send_signal(signal.SIGKILL)
            assert proc.wait(timeout=10) == -signal.SIGKILL


def test_corrupted_rolled_back_and_runtime_lost_revision_records_fail_closed_and_preserve_files(storage):
    """Property (I-3): corrupted, malformed, rolled-back, or runtime-deleted state/revision.json
    is never overwritten or bypassed via wall-clock synthesis; all mutating commands fail closed."""
    from nsad_control.session import RevisionStateError

    with _http_client(storage) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 120}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 60}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 90}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 30}).status_code == 200
        saved = client.post("/api/checkpoints", json={}).json()
        assert saved["rev"] == 2

    rev_path = storage / "state" / "revision.json"
    cases = [
        ("CORRUPTED", "{corrupted"),
        ("CORRUPTED", json.dumps({"last_rev": False})),
        ("CORRUPTED", json.dumps({"last_rev": -7})),
        ("CORRUPTED", json.dumps({"last_rev": 2, "extra": 1})),
        ("ROLLED_BACK", json.dumps({"last_rev": 1})),
        ("ROLLED_BACK", json.dumps({"last_rev": 0})),
    ]
    for expected_status, raw_content in cases:
        rev_path.write_text(raw_content, encoding="utf-8")
        counter = RevisionCounter(storage)
        assert counter.healthy is False
        assert counter.describe()["status"] == expected_status
        with pytest.raises(RevisionStateError):
            counter.next()
        assert rev_path.read_text(encoding="utf-8") == raw_content

        with _http_client(storage) as client:
            state = client.get("/api/session").json()["revision_state"]
            assert state["healthy"] is False and state["status"] == expected_status
            assert client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 409
            assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 409
            assert rev_path.read_text(encoding="utf-8") == raw_content

    # Restoring the authentic revision record (last_rev >= 2) allows normal recovery again!
    rev_path.write_text(json.dumps({"last_rev": 2}), encoding="utf-8")
    with _http_client(storage) as client:
        restored = client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore")
        assert restored.status_code == 200
        assert restored.json()["session"]["rev"] == 3
        # Runtime rollback below already-issued rev 3 is also caught immediately without overwriting disk:
        rev_path.write_text(json.dumps({"last_rev": 2}), encoding="utf-8")
        assert client.post("/api/session/seek", json={"row": 15}).status_code == 409
        assert client.get("/api/session").json()["revision_state"]["status"] == "ROLLED_BACK"
        assert rev_path.read_text(encoding="utf-8") == json.dumps({"last_rev": 2})


def test_startup_recheck_aborts_remaining_maintenance(storage, monkeypatch):
    """A loss between the startup checks must stop later maintenance (audit PR #12)."""
    with _http_client(storage) as client:
        client.post("/api/session/start", json={"scenario": "normal"}).raise_for_status()
        saved = client.post("/api/checkpoints").raise_for_status().json()

    counter_file = storage / "state" / "revision.json"
    key = storage / ck.SEAL_KEY_PATH
    key.write_bytes(key.read_bytes()[:16])
    (storage / "state" / ".revision-stale.tmp").write_text("partial", encoding="utf-8")
    (storage / "state" / ".checkpoint-seal.key.stale.tmp").write_bytes(b"partial")
    staging = storage / "checkpoints" / ".normal-r000000-x.staging-deadbeef0123"
    staging.mkdir()
    (staging / "manifest.json").write_text("{}", encoding="utf-8")

    clean_revision_temporaries = RevisionCounter.cleanup_temporaries
    before = None

    def lose_revision_before_recheck(counter):
        nonlocal before
        counter_file.unlink()
        before = _full_tree_snapshot(storage)
        return clean_revision_temporaries(counter)

    remove_staging = Mock(wraps=runner_module.remove_stale_staging)
    prepare_key = Mock(wraps=runner_module.ensure_seal_key)
    monkeypatch.setattr(RevisionCounter, "cleanup_temporaries", lose_revision_before_recheck)
    monkeypatch.setattr(runner_module, "remove_stale_staging", remove_staging)
    monkeypatch.setattr(runner_module, "ensure_seal_key", prepare_key)

    with _http_client(storage) as client:
        status = client.get("/api/session").raise_for_status().json()
        revision = status["revision_state"]
        assert revision["status"] == "MISSING" and not revision["healthy"]
        assert status["session"] is None
        assert client.get("/api/system").raise_for_status().json()["revision_state"] == revision
        for path, payload in (
            ("/api/session/start", {"scenario": "normal"}),
            (f"/api/checkpoints/{saved['checkpoint_id']}/restore", {}),
            ("/api/system/restart", {}),
        ):
            response = client.post(path, json=payload)
            assert response.status_code == 409 and response.json()["detail"] == revision["reason"]

    remove_staging.assert_not_called()
    prepare_key.assert_not_called()
    assert before is not None
    assert _full_tree_snapshot(storage) == before


@pytest.mark.parametrize(
    ("fault_kind", "expected_status"),
    [
        ("missing_with_damaged_16b_key_and_staging", "MISSING"),
        ("missing_with_missing_key", "MISSING"),
        ("corrupted_with_damaged_16b_key_and_staging", "CORRUPTED"),
        ("rolled_back_with_damaged_16b_key_and_staging", "ROLLED_BACK"),
    ],
)
def test_stop_mode_startup_produces_zero_storage_diff_even_with_damaged_seal_key_and_staging(
    storage, fault_kind, expected_status
):
    """Audit PR #11 Major: when state/revision.json is untrusted (missing, corrupted, or rolled
    back), start-up is strictly read-only.  Even if state/checkpoint-seal.key is simultaneously
    damaged (16 bytes) or missing and temporary/staging entries exist, booting the real backend
    subprocess, serving REST/WS diagnostics, and rejecting all 9 mutating POST commands must
    produce ZERO diff (no create, delete, rename, mode, size, mtime, or content change) across the
    entire storage tree."""
    from websockets.sync.client import connect

    port_0 = _free_port()
    fresh, base_0, _ = _launch_real_backend(storage, port_0, hash_seed=11)
    try:
        assert _http_json(base_0, "/api/session/start", {"scenario": "normal"})[0] == 200
        assert _http_json(base_0, "/api/session/seek", {"row": 90})[0] == 200
        assert _http_json(base_0, "/api/session/seek", {"row": 30})[0] == 200
        code, ckpt = _http_json(base_0, "/api/checkpoints", {})
        assert code == 200 and ckpt["rev"] == 1
    finally:
        fresh.send_signal(signal.SIGKILL)
        assert fresh.wait(timeout=10) == -signal.SIGKILL

    rev_file = storage / "state" / "revision.json"
    key_file = storage / "state" / "checkpoint-seal.key"
    if fault_kind == "missing_with_damaged_16b_key_and_staging":
        rev_file.unlink()
        key_file.write_bytes(key_file.read_bytes()[:16])
    elif fault_kind == "missing_with_missing_key":
        rev_file.unlink()
        key_file.unlink()
    elif fault_kind == "corrupted_with_damaged_16b_key_and_staging":
        rev_file.write_text("{damaged", encoding="utf-8")
        key_file.write_bytes(key_file.read_bytes()[:16])
    elif fault_kind == "rolled_back_with_damaged_16b_key_and_staging":
        rev_file.write_text('{"last_rev": 0}', encoding="utf-8")
        key_file.write_bytes(key_file.read_bytes()[:16])

    # Also leave unfinished temporary/staging files to verify stop-mode boot deletes nothing.
    (storage / "state" / ".checkpoint-seal.key.stale.tmp").write_bytes(b"partial")
    (storage / "state" / ".revision-stale.tmp").write_text("partial", encoding="utf-8")
    stale_stage = storage / "checkpoints" / ".normal-r000040-x.staging-deadbeef0123"
    stale_stage.mkdir(parents=True, exist_ok=True)
    (stale_stage / "manifest.json").write_text("{}", encoding="utf-8")

    before = _full_tree_snapshot(storage)

    for seed in (23, 31):
        port = _free_port()
        proc, base, _ = _launch_real_backend(storage, port, hash_seed=seed)
        try:
            sess_code, sess_body = _http_json(base, "/api/session")
            sys_code, sys_body = _http_json(base, "/api/system")
            ckpts_code, ckpts_body = _http_json(base, "/api/checkpoints")
            assert sess_code == 200 and sys_code == 200 and ckpts_code == 200
            status = sess_body["revision_state"]
            assert status["healthy"] is False and status["status"] == expected_status
            assert sys_body["revision_state"] == status
            assert sess_body["session"] is None
            assert [c["checkpoint_id"] for c in ckpts_body["checkpoints"]] == [ckpt["checkpoint_id"]]

            ws_url = base.replace("http:", "ws:") + "/ws"
            ws_msgs = []
            with connect(ws_url, proxy=None, open_timeout=15) as sock:
                while not ws_msgs or ws_msgs[-1]["type"] != "status":
                    ws_msgs.append(json.loads(sock.recv(timeout=15)))
            assert ws_msgs[-1]["revision_state"] == status

            for endpoint, payload in (
                (f"/api/checkpoints/{ckpt['checkpoint_id']}/restore", {}),
                ("/api/session/start", {"scenario": "normal"}),
                ("/api/session/play", {}),
                ("/api/session/pause", {}),
                ("/api/session/speed", {"speed": 32}),
                ("/api/session/seek", {"row": 10}),
                ("/api/session/comm-loss", {"active": True}),
                ("/api/checkpoints", {}),
                ("/api/system/restart", {}),
            ):
                op_code, op_body = _http_json(base, endpoint, payload)
                assert op_code == 409 and op_body["detail"] == status["reason"]
        finally:
            proc.send_signal(signal.SIGKILL)
            assert proc.wait(timeout=10) == -signal.SIGKILL

        after = _full_tree_snapshot(storage)
        assert after == before


# -------------------------------- 4. Bidirectional negative / adversarial mutation matrix


def test_adversarial_control_log_and_kind_mutations_are_all_refused_even_when_resealed(storage):
    """Every inconsistent control-log or checkpoint-kind mutation must be refused (400) with zero
    effect on the running session, even when an attacker re-hashes and re-seals the manifest."""
    with _http_client(storage) as client:
        client.post("/api/session/start", json={"scenario": "checkpoint_restart"})
        client.post("/api/session/seek", json={"row": 700})
        first_scripted = next(
            c
            for c in client.get("/api/checkpoints").json()["checkpoints"]
            if c["kind"] == "scripted" and c["position"]["next_row"] == 360
        )
        client.post(f"/api/checkpoints/{first_scripted['checkpoint_id']}/restore")
        client.post("/api/session/seek", json={"row": 700})
        client.post("/api/session/seek", json={"row": 380})
        mid_rewind_scripted = next(
            c
            for c in client.get("/api/checkpoints").json()["checkpoints"]
            if c["kind"] == "scripted"
            and c["position"]["next_row"] == 360
            and c["checkpoint_id"] != first_scripted["checkpoint_id"]
        )
        manual_at_380 = client.post("/api/checkpoints", json={}).json()

        # Keep an active session running to prove refused restores never mutate live state.
        client.post("/api/session/start", json={"scenario": "load_switch"})
        client.post("/api/session/seek", json={"row": 55})
        live_before = client.get("/api/session").json()["session"]
        records_before = client.get("/api/session/records").json()["records"]

        def assert_refused(ckpt_id: str) -> None:
            resp = client.post(f"/api/checkpoints/{ckpt_id}/restore")
            assert resp.status_code == 400, resp.text
            assert client.get("/api/session").json()["session"] == live_before
            assert client.get("/api/session/records").json()["records"] == records_before

        base_dir = storage / "checkpoints" / mid_rewind_scripted["checkpoint_id"]
        backup = storage / "backup_mid_rewind"
        shutil.copytree(base_dir, backup)

        def reset_target() -> None:
            shutil.rmtree(base_dir)
            shutil.copytree(backup, base_dir)

        rev = mid_rewind_scripted["rev"]
        rows = SCENARIOS["checkpoint_restart"].rows

        mutations = [
            # 1. Empty control log
            lambda entries: entries.clear(),
            # 2. First entry is not session_started
            lambda entries: entries[0].update(type="seek"),
            # 3. First entry is from a foreign scenario
            lambda entries: entries[0].update(scenario="normal"),
            # 4. First entry starts at non-zero row
            lambda entries: entries[0].update(row=1),
            # 5. Current-revision entry exceeds saved position (361 > 360, even though past rev had 700!)
            lambda entries: entries.append(
                {**entries[-1], "index": len(entries), "rev": rev, "row": 361}
            ),
            # 6. Past-revision entry exceeds stream finished bound (rows + 2)
            lambda entries: entries[-1].update(row=rows + 2),
            # 7. Negative row
            lambda entries: entries[-1].update(row=-1),
            # 8. Negative revision
            lambda entries: entries[0].update(rev=-1),
            # 9. Entry revision exceeds manifest revision
            lambda entries: entries.append(
                {**entries[-1], "index": len(entries), "rev": rev + 1, "row": 100}
            ),
            # 10. Revision goes backward
            lambda entries: entries.append(
                {**entries[-1], "index": len(entries), "rev": 0, "row": 360}
            ),
            # 11. Row goes backward within the current revision
            lambda entries: entries.extend(
                [
                    {**entries[-1], "index": len(entries), "rev": rev, "row": 200},
                    {**entries[-1], "index": len(entries) + 1, "rev": rev, "row": 199},
                ]
            ),
            # 12. Missing required control metadata (origin != 'control')
            lambda entries: entries[-1].update(origin="external"),
        ]

        for mutate in mutations:
            reset_target()
            _mutate_control_and_reseal(storage, mid_rewind_scripted["checkpoint_id"], mutate)
            assert_refused(mid_rewind_scripted["checkpoint_id"])

        # 13. Checkpoint kind forged to 'auto' on a session checkpoint (even re-sealed)
        reset_target()
        _reseal_manifest(storage, base_dir, lambda m: m.update(kind="auto"))
        assert_refused(mid_rewind_scripted["checkpoint_id"])

        # 14. Negative manifest revision (even re-sealed)
        reset_target()
        _reseal_manifest(storage, base_dir, lambda m: m.update(rev=-1))
        assert_refused(mid_rewind_scripted["checkpoint_id"])

        # 15. Cross-position member swap into the mid-rewind scripted checkpoint (even re-sealed)
        reset_target()
        donor_dir = storage / "checkpoints" / manual_at_380["checkpoint_id"]
        shutil.copyfile(donor_dir / "core.ckpt", base_dir / "core.ckpt")
        _reseal_manifest(
            storage,
            base_dir,
            lambda m: m["files"]["core.ckpt"].update(
                sha256=sha256_file(base_dir / "core.ckpt"),
                bytes=(base_dir / "core.ckpt").stat().st_size,
                nsad_payload_sha256=manual_at_380["files"]["core.ckpt"]["nsad_payload_sha256"],
            ),
        )
        assert_refused(mid_rewind_scripted["checkpoint_id"])

        # Restoring the untouched genuine backup succeeds (200).
        reset_target()
        shutil.rmtree(backup)
        assert client.post(f"/api/checkpoints/{mid_rewind_scripted['checkpoint_id']}/restore").status_code == 200


def test_row_zero_checkpoint_restores_and_refuses_post_row_zero_member_swaps(storage):
    """Edge boundary: a checkpoint at next_row == 0 restores cleanly, while swapping in row-1
    unobservable members (re-hashed and re-sealed) is refused at the position layer."""
    s0 = Session.start("normal", storage)
    at_zero = s0.save_checkpoint()
    assert Session.restore(at_zero["checkpoint_id"], storage).next_row == 0

    s0.advance(1)  # row 0 delivered: counter rate is unobservable (valid_index is None), watermark advanced
    at_one = s0.save_checkpoint()
    assert Session.restore(at_one["checkpoint_id"], storage).next_row == 1

    zero_dir = storage / "checkpoints" / at_zero["checkpoint_id"]
    one_dir = storage / "checkpoints" / at_one["checkpoint_id"]
    backup = storage / "zero_backup"
    shutil.copytree(zero_dir, backup)

    for member in ("rates.pkl", "core.ckpt", "phase2.ckpt"):
        shutil.rmtree(zero_dir)
        shutil.copytree(backup, zero_dir)
        shutil.copyfile(one_dir / member, zero_dir / member)

        def update(manifest: dict, name: str = member) -> None:
            manifest["files"][name] = dict(at_one["files"][name])

        _reseal_manifest(storage, zero_dir, update)
        with pytest.raises(CheckpointRejected, match="although the timeline has none"):
            Session.restore(at_zero["checkpoint_id"], storage)

    shutil.rmtree(zero_dir)
    shutil.copytree(backup, zero_dir)
    shutil.rmtree(backup)
    assert Session.restore(at_zero["checkpoint_id"], storage).next_row == 0


def test_concurrent_play_seek_and_save_requests_never_expose_half_applied_state(storage):
    """Async Runner property: interleaved play/pause/seek/save/comm-loss commands always publish
    internally consistent snapshots and restorable checkpoints."""

    async def exercise() -> None:
        runner = Runner(storage)
        runner.start_pump()
        try:
            await runner.start_session("checkpoint_restart")
            await runner.play(0.0)
            await asyncio.sleep(0.05)
            await runner.pause()
            await runner.seek(700)
            first_scripted = next(
                c for c in runner.checkpoints if c["kind"] == "scripted" and c["position"]["next_row"] == 360
            )
            await runner.restore(first_scripted["checkpoint_id"])
            await runner.seek(700)
            await runner.seek(380)
            for ckpt in list(runner.checkpoints):
                _verify_session_checkpoint_via_canonical_path(storage, ckpt["checkpoint_id"], resume_steps=15)
        finally:
            await runner.stop()

    asyncio.run(exercise())
