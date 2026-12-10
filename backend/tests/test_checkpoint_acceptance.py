"""C01 / M02 / M08: a checkpoint is one transaction and is accepted only as a whole.

Acceptance is layered: the manifest seal (a keyed MAC over the whole manifest,
member entries included) refuses anything combined or edited after the save,
and the decoded state must still agree with the timeline. Most negative cases
below re-hash the swapped member and then *re-seal* the manifest with the
storage's own key, i.e. they model an attacker who holds the key, so the
refusal must come from the decoded state itself (its position, its stream and
its own history totals), not from a file hash, the seal or a shared identifier.
The seal layer is tested separately without re-sealing.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from nsad_control import checkpoints as ck
from nsad_control import provenance
from nsad_control.checkpoints import CheckpointRejected
from nsad_control.observer import sha256_file
from nsad_control.runner import Runner
from nsad_control.session import RevisionCounter, Session, list_checkpoints

from .conftest import canonical


def _save_at(storage: Path, scenario: str, rows: list[int]) -> tuple[Session, list[dict]]:
    session = Session.start(scenario, storage)
    saved = []
    for row in rows:
        session.advance(row - session.next_row)
        saved.append(session.save_checkpoint())
    return session, saved


def _directory(storage: Path, manifest: dict) -> Path:
    return storage / "checkpoints" / manifest["checkpoint_id"]


def _reseal(storage: Path, manifest_path: Path) -> None:
    """Re-seal an edited manifest with the storage key, as only the server itself could."""
    manifest = json.loads(manifest_path.read_text())
    manifest["seal"] = ck.seal_manifest(manifest, ck.seal_key(storage))
    manifest_path.write_text(json.dumps(manifest))


def _swap_member(storage: Path, donor: dict, target: dict, member: str, *, reseal: bool = True) -> None:
    """Put the donor's genuine member into the target and re-hash it in the target manifest."""
    source, destination = _directory(storage, donor) / member, _directory(storage, target) / member
    shutil.copyfile(source, destination)
    manifest_path = _directory(storage, target) / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"][member] = dict(manifest["files"][member], sha256=sha256_file(destination),
                                     bytes=destination.stat().st_size)
    if member in ("core.ckpt", "phase2.ckpt"):
        manifest["files"][member]["nsad_payload_sha256"] = donor["files"][member]["nsad_payload_sha256"]
    manifest_path.write_text(json.dumps(manifest))
    if reseal:
        _reseal(storage, manifest_path)


@pytest.mark.parametrize("member", ["rates.pkl", "core.ckpt", "phase2.ckpt", "adapter.json"])
def test_mixed_position_member_is_refused(storage, member):
    """C01: a genuine member saved at row 100 inside the row-110 checkpoint."""
    _, (early, late) = _save_at(storage, "normal", [100, 110])
    _swap_member(storage, early, late, member)
    with pytest.raises(CheckpointRejected, match="positions|position|identity"):
        Session.restore(late["checkpoint_id"], storage)


def test_mixed_timeline_is_refused(storage):
    """A timeline from another position, re-hashed, still disagrees with the members."""
    _, (early, late) = _save_at(storage, "normal", [100, 110])
    _swap_member(storage, early, late, "timeline.jsonl")
    with pytest.raises(CheckpointRejected):
        Session.restore(late["checkpoint_id"], storage)


def test_member_from_another_scenario_is_refused(storage):
    """Same position, different stream: the preprocessor holds another frame."""
    _, (normal,) = _save_at(storage, "normal", [300])
    _, (switching,) = _save_at(storage, "load_switch", [300])
    _swap_member(storage, switching, normal, "rates.pkl")
    with pytest.raises(CheckpointRejected, match="preprocessor"):
        Session.restore(normal["checkpoint_id"], storage)


def test_consistent_checkpoint_restores_bit_identically(storage):
    original, (saved,) = _save_at(storage, "comm_loss", [330])  # inside the scripted outage
    restored = Session.restore(saved["checkpoint_id"], storage)
    assert restored.restored_from["accepted_after"][-1] == "timeline_continuity"
    original.advance(10_000)
    restored.advance(10_000)
    assert [canonical(r) for r in restored.records] == [canonical(r) for r in original.records]


def _rewrite_manifest(storage: Path, manifest: dict, change, *, reseal: bool = True) -> None:
    path = _directory(storage, manifest) / "manifest.json"
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))
    if reseal and isinstance(data, dict):
        _reseal(storage, path)


@pytest.mark.parametrize("case", [
    "missing_timeline_entry", "missing_control_entry", "wrong_wheel", "wrong_commit",
    "missing_payload_digest", "missing_state", "old_format", "renamed",
])
def test_incomplete_or_mismatched_metadata_is_refused(storage, case):
    """M02: required member set, wheel identity and verification metadata are enforced."""
    _, (saved,) = _save_at(storage, "normal", [120])
    changes = {
        "missing_timeline_entry": lambda m: m["files"].pop("timeline.jsonl"),
        "missing_control_entry": lambda m: m["files"].pop("control.jsonl"),
        "wrong_wheel": lambda m: m["nsad"].update(wheel_sha256="0" * 64),
        "wrong_commit": lambda m: m["nsad"].update(source_commit="0" * 40),
        "missing_payload_digest": lambda m: m["files"]["core.ckpt"].pop("nsad_payload_sha256"),
        "missing_state": lambda m: m.pop("state"),
        "old_format": lambda m: m.update(format="nsad_control_checkpoint_v1"),
        "renamed": lambda m: m.update(checkpoint_id="normal-other"),
    }
    _rewrite_manifest(storage, saved, changes[case])
    with pytest.raises(CheckpointRejected):
        Session.restore(saved["checkpoint_id"], storage)


def test_unexpected_or_missing_member_files_are_refused(storage):
    _, (first, second) = _save_at(storage, "normal", [60, 80])
    (_directory(storage, first) / "extra.bin").write_bytes(b"x")
    with pytest.raises(CheckpointRejected, match="expected exactly"):
        Session.restore(first["checkpoint_id"], storage)
    (_directory(storage, second) / "control.jsonl").unlink()
    with pytest.raises(CheckpointRejected):
        Session.restore(second["checkpoint_id"], storage)


def test_interrupted_save_leaves_nothing_restorable(storage, monkeypatch):
    session = Session.start("normal", storage)
    session.advance(40)

    def broken_dump(*args, **kwargs):
        raise OSError("disk full while writing the timeline")

    monkeypatch.setattr("nsad_control.session.dumps", broken_dump)
    with pytest.raises(OSError):
        session.save_checkpoint()
    monkeypatch.undo()
    root = storage / "checkpoints"
    assert [p.name for p in root.iterdir()] == []  # staging removed, no final directory
    assert list_checkpoints(storage) == []
    # A staging directory left by a crash is never listed, restorable, and is cleaned at start-up.
    stale = root / ".normal-r000040-x.staging-0123456789ab"
    stale.mkdir()
    (stale / "manifest.json").write_text("{}")
    assert list_checkpoints(storage) == []
    with pytest.raises(ValueError):
        Session.restore(stale.name, storage)
    Runner(storage)
    assert not stale.exists()


def test_tampered_auto_checkpoint_is_not_used_for_seek(storage):
    """Seek accepts an auto checkpoint only after the same member checks; else it replays."""
    reference = Session.start("normal", storage / "a")
    reference.advance(450)
    reference.seek(430)
    expected = [canonical(r) for r in reference.records]

    session = Session.start("normal", storage / "b")
    session.advance(450)
    auto = session.session_dir / "auto"
    shutil.copyfile(auto / "00000200" / "rates.pkl", auto / "00000400" / "rates.pkl")
    manifest_path = auto / "00000400" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    target = auto / "00000400" / "rates.pkl"
    manifest["files"]["rates.pkl"] = {"sha256": sha256_file(target), "bytes": target.stat().st_size}
    manifest_path.write_text(json.dumps(manifest))
    session.auto_checkpoints[400] = manifest
    result = session.seek(430)
    assert result["restored_row"] == 200  # the inconsistent row-400 base was refused
    assert any(e["type"] == "auto_checkpoint_rejected" and e["base_row"] == 400 for e in session.control_log)
    assert [canonical(r) for r in session.records] == expected


def test_unverified_nsad_refuses_start_and_restore_without_touching_the_session(storage, monkeypatch):
    """M08: provenance or RECORD mismatch gates start and restore; the active session survives."""
    import asyncio

    async def scenario():
        runner = Runner(storage)
        await runner.start_session("normal")
        await runner.seek(150)
        manifest = await runner.save_checkpoint()
        before = runner.status()["session"]
        bad = dict(provenance._measure(), status="INSTALLED_FILES_DIFFER_FROM_RECORD")
        monkeypatch.setattr(provenance, "_measure", lambda: bad)
        for call in (lambda: runner.start_session("load_switch"),
                     lambda: runner.restore(manifest["checkpoint_id"])):
            with pytest.raises(provenance.ProvenanceRefused):
                await call()
            assert runner.status()["session"] == before
        monkeypatch.undo()
        runner.executor.shutdown(wait=True)

    asyncio.run(scenario())


def test_refused_restore_keeps_the_running_session(storage):
    import asyncio

    async def scenario():
        runner = Runner(storage)
        await runner.start_session("normal")
        await runner.seek(100)
        early = await runner.save_checkpoint()
        await runner.seek(110)
        late = await runner.save_checkpoint()
        await runner.start_session("load_switch")
        await runner.seek(57)
        runner.playing = True
        before = runner.status()["session"]
        _swap_member(storage, early, late, "rates.pkl")
        with pytest.raises(CheckpointRejected):
            await runner.restore(late["checkpoint_id"])
        assert runner.playing is True
        assert runner.status()["session"] == before
        assert runner.session.session_id == before["session_id"] and runner.session.next_row == 57
        runner.executor.shutdown(wait=True)

    asyncio.run(scenario())


def test_staging_names_cannot_be_checkpoint_ids():
    assert ck.is_staging_name(".x.staging-1")
    with pytest.raises(ValueError):
        from nsad_control.session import safe_id
        safe_id(".hidden")


# ------------------------------------------------------------- QA#2 re-audit


def test_unsealed_combination_is_refused_by_the_seal(storage):
    """C01 re-audit: copying a member *and* its manifest entry from another save breaks the seal."""
    _, (early, late) = _save_at(storage, "normal", [100, 110])
    _swap_member(storage, early, late, "core.ckpt", reseal=False)
    with pytest.raises(CheckpointRejected, match="checkpoint seal rejected"):
        Session.restore(late["checkpoint_id"], storage)


@pytest.mark.parametrize("seal", [None, "x", {}, {"algorithm": "hmac-sha256", "key_id": "0" * 16, "mac": "0" * 64}])
def test_missing_or_forged_seal_is_refused(storage, seal):
    _, (saved,) = _save_at(storage, "normal", [120])
    _rewrite_manifest(storage, saved, lambda m: m.update(seal=seal), reseal=False)
    with pytest.raises(CheckpointRejected):
        Session.restore(saved["checkpoint_id"], storage)


@pytest.mark.parametrize("member", ["core.ckpt", "phase2.ckpt"])
def test_engine_state_from_another_scenario_at_the_same_row_is_refused(storage, member):
    """C01 re-audit: a genuine CORE/PHASE2 state of another stream, saved at the same row,
    re-hashed and re-sealed. Position and clocks coincide; its own history totals do not."""
    _, (normal,) = _save_at(storage, "normal", [110])
    _, (foreign,) = _save_at(storage, "structural_deviation", [110])
    _swap_member(storage, foreign, normal, member)
    with pytest.raises(CheckpointRejected, match="differs from the timeline|differ from the timeline"):
        Session.restore(normal["checkpoint_id"], storage)


def test_declared_payload_digest_must_match_the_engine_file(storage):
    """M02 re-audit: a sealed manifest whose NSAD payload digest is not the file's own is refused."""
    _, (saved,) = _save_at(storage, "normal", [120])
    _rewrite_manifest(storage, saved,
                      lambda m: m["files"]["core.ckpt"].update(nsad_payload_sha256="0" * 64))
    with pytest.raises(CheckpointRejected, match="NSAD payload rejected"):
        Session.restore(saved["checkpoint_id"], storage)


@pytest.mark.parametrize("entry", [None, "x", 3, []])
def test_malformed_member_entry_is_a_rejection_not_a_crash(storage, entry):
    """M02 re-audit: a verification entry of the wrong type is refused as such (HTTP 400)."""
    _, (saved,) = _save_at(storage, "normal", [120])
    _rewrite_manifest(storage, saved, lambda m: m["files"].update({"rates.pkl": entry}))
    with pytest.raises(CheckpointRejected, match="not an object"):
        Session.restore(saved["checkpoint_id"], storage)


def test_seal_key_is_private_and_stable(storage):
    with pytest.raises(CheckpointRejected, match="no seal key"):
        ck.seal_key(storage)  # reading never creates a key
    key, replaced = ck.ensure_seal_key(storage)
    assert replaced is None
    path = storage / ck.SEAL_KEY_PATH
    assert len(key) == 32 and ck.seal_key(storage) == key
    assert path.stat().st_mode & 0o777 == 0o600


def test_malformed_checkpoint_is_refused_over_http_with_400(storage):
    """M02 re-audit: no malformed manifest reaches an unhandled error (was HTTP 500)."""
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        client.post("/api/session/start", json={"scenario": "normal"})
        client.post("/api/session/seek", json={"row": 120})
        saved = client.post("/api/checkpoints", json={}).json()
        before = client.get("/api/session").json()["session"]
        path = _directory(storage, saved) / "manifest.json"
        original = path.read_text()
        for change, reseal in ((lambda m: m["files"].update({"rates.pkl": None}), True),
                               (lambda m: m["files"]["core.ckpt"].update(nsad_payload_sha256="0" * 64), True),
                               (lambda m: m.update(seal="x"), False)):
            path.write_text(original)
            _rewrite_manifest(storage, saved, change, reseal=reseal)
            response = client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore")
            assert response.status_code == 400, response.text
            assert client.get("/api/session").json()["session"] == before
        path.write_text(original)
        assert client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 200


# ------------------------------------------------------- independent re-check


@pytest.mark.parametrize("member", ["core.ckpt", "phase2.ckpt", "rates.pkl", "adapter.json", "timeline.jsonl"])
def test_resealed_state_of_another_stream_with_equal_totals_is_refused(storage, member):
    """Re-check C01: at row 3 both streams' positions and history totals coincide; the member,
    re-hashed and re-sealed with the storage key, is refused by the same-stream replay."""
    _, (normal,) = _save_at(storage, "normal", [3])
    _, (foreign,) = _save_at(storage, "structural_deviation", [3])
    if (_directory(storage, foreign) / member).read_bytes() == (_directory(storage, normal) / member).read_bytes():
        # Same bytes in both streams (the adapter's clocks at row 3): the swap changes nothing.
        _swap_member(storage, foreign, normal, member)
        assert Session.restore(normal["checkpoint_id"], storage).next_row == 3
        return
    _swap_member(storage, foreign, normal, member)
    with pytest.raises(CheckpointRejected) as refused:
        Session.restore(normal["checkpoint_id"], storage)
    if member == "core.ckpt":  # the re-check's case: nothing but the replay tells them apart
        assert "replay of the stream" in str(refused.value)


def test_genuine_checkpoints_equal_a_replay_of_their_stream(storage):
    """No false refusal: genuine saves (incl. an operator outage and a restored session) are accepted."""
    session = Session.start("comm_loss", storage)
    session.advance(150)
    session.set_comm_loss(True)
    session.advance(40)
    session.set_comm_loss(False)
    session.advance(30)
    first = session.save_checkpoint()
    restored = Session.restore(first["checkpoint_id"], storage)
    assert restored.restored_from["accepted_after"][-2:] == ["stream_replay", "timeline_continuity"]
    restored.advance(377)
    second = restored.save_checkpoint()
    again = Session.restore(second["checkpoint_id"], storage)
    assert ck.state_fingerprint(again.host) == ck.state_fingerprint(restored.host)


def test_auto_checkpoint_state_must_equal_what_this_process_saved(storage):
    session = Session.start("normal", storage)
    session.advance(450)
    foreign = Session.start("structural_deviation", storage / "other")
    foreign.advance(400)
    auto = session.session_dir / "auto" / "00000400"
    shutil.copyfile(foreign.session_dir / "auto" / "00000400" / "core.ckpt", auto / "core.ckpt")
    manifest = json.loads((auto / "manifest.json").read_text())
    manifest["files"]["core.ckpt"] = dict(foreign.auto_checkpoints[400]["files"]["core.ckpt"])
    manifest["seal"] = ck.seal_manifest(manifest, ck.seal_key(storage))
    session.auto_checkpoints[400] = manifest
    result = session.seek(430)
    assert result["restored_row"] == 200
    assert any(e["type"] == "auto_checkpoint_rejected" and e["base_row"] == 400 for e in session.control_log)


# ------------------------------------------------------------ seal key lifecycle


def test_interrupted_first_key_creation_never_publishes_a_partial_key(storage, tmp_path):
    """Re-check Major: SIGKILL while the first key is being created (as in the re-check harness)."""
    import signal
    import subprocess
    import sys
    import time

    marker = tmp_path / "marker"
    child = subprocess.Popen([sys.executable, "-c", f"""
import os, signal
from pathlib import Path
from nsad_control import checkpoints
from nsad_control.session import Session
storage, marker = Path({str(storage)!r}), Path({str(marker)!r})
session = Session.start("normal", storage)
session.advance(30)
random = checkpoints.os.urandom
def paused(size):
    if size == 32:
        marker.write_text("before the key bytes")
        signal.pause()
    return random(size)
checkpoints.os.urandom = paused
session.save_checkpoint()
"""])
    try:
        deadline = time.monotonic() + 60
        while not marker.exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        child.kill()
        assert child.wait(timeout=15) == -signal.SIGKILL  # killed mid-creation, not finished
    key = storage / ck.SEAL_KEY_PATH
    assert not key.exists()  # only a temporary existed when the process died
    assert list(key.parent.glob(".checkpoint-seal.key.*.tmp"))
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
        assert not list(key.parent.glob(".checkpoint-seal.key.*.tmp"))
        assert key.stat().st_size == 32 and key.stat().st_mode & 0o777 == 0o600
        c.post("/api/session/start", json={"scenario": "normal"})
        assert c.post("/api/checkpoints", json={}).status_code == 200
        assert c.post("/api/session/seek", json={"row": 201}).status_code == 200
        assert c.get("/api/session").json()["session"]["head"] == c.get("/api/session/records").json()["head"]


def test_damaged_key_is_replaced_for_saving_and_lost_key_keeps_old_saves_refused(storage):
    _, (saved,) = _save_at(storage, "normal", [40])
    key = storage / ck.SEAL_KEY_PATH
    key.write_bytes(b"")  # what an interrupted first save of an earlier version left behind
    with pytest.raises(CheckpointRejected, match="damaged"):
        Session.restore(saved["checkpoint_id"], storage)
    # Without a trusted revision record, start-up is strictly read-only and never touches the key.
    stopped = Runner(storage)
    assert stopped.revisions.healthy is False and stopped.seal_key_replaced is None
    assert key.read_bytes() == b"" and not list(key.parent.glob(f"{key.name}.damaged-*"))
    stopped.executor.shutdown(wait=True)
    # With a trusted revision record, start-up moves the damaged key aside and prepares a fresh one.
    (storage / "state" / "revision.json").write_text(json.dumps({"last_rev": 0}), encoding="utf-8")
    RevisionCounter(storage)
    runner = Runner(storage)
    assert runner.seal_key_replaced and (key.parent / runner.seal_key_replaced).exists()
    with pytest.raises(CheckpointRejected, match="seal"):
        Session.restore(saved["checkpoint_id"], storage)  # sealed with the old key: stays refused
    _, (fresh,) = _save_at(storage, "normal", [41])
    assert Session.restore(fresh["checkpoint_id"], storage).next_row == 41
    key.unlink()  # a lost key is never silently recreated on the restore path
    with pytest.raises(CheckpointRejected, match="no seal key"):
        Session.restore(fresh["checkpoint_id"], storage)
    runner.executor.shutdown(wait=True)


def test_a_failed_save_while_advancing_keeps_state_and_timeline_together(storage, monkeypatch):
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    def broken(self):
        raise OSError("disk full while writing an auto checkpoint")

    monkeypatch.setattr(Session, "_save_auto", broken)
    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
        c.post("/api/session/start", json={"scenario": "normal"})
        response = c.post("/api/session/seek", json={"row": 201})
        assert response.status_code == 200 and response.json()["session"]["head"] == 201
        assert c.get("/api/session").json()["session"]["head"] == c.get("/api/session/records").json()["head"] == 201
        log = c.get("/api/session/control-log").json()["entries"]
        assert any(e["type"] == "auto_checkpoint_failed" and e["base_row"] == 200 for e in log)


def _http(storage: Path):
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def test_a_save_right_after_a_backward_seek_restores_in_this_and_a_new_runner(storage):
    """Independent re-check of 0fa389f: 310 -> 250, save, restore was refused (400)."""
    with _http(storage) as c:
        c.post("/api/session/start", json={"scenario": "normal"})
        for row in (310, 250):
            assert c.post("/api/session/seek", json={"row": row}).json()["session"]["head"] == row
        saved = c.post("/api/checkpoints").json()
        assert saved["position"]["next_row"] == 250
        log = c.get("/api/session/control-log").json()["entries"]
        assert max(e["row"] for e in log) == 310  # the earlier revision stays in the history
        records = c.get("/api/session/records").json()["records"]
        assert c.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 200
        assert c.get("/api/session/records").json()["records"] == records
        c.post("/api/session/seek", json={"row": 320})
        live = c.get("/api/session/records").json()["records"]
    with _http(storage) as c:  # a runner that did not make the save
        assert c.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 200
        assert c.get("/api/session").json()["session"]["head"] == 250
        c.post("/api/session/seek", json={"row": 320})
        resumed = c.get("/api/session/records").json()["records"]
    assert [_volatile_free(r) for r in resumed] == [_volatile_free(r) for r in live]


def _volatile_free(record: dict) -> dict:
    return {key: value for key, value in record.items() if key not in ("returned_wall_utc", "latency_ms")}


def _rewrite_control(storage: Path, manifest: dict, change) -> None:
    directory = _directory(storage, manifest)
    path = directory / "control.jsonl"
    entries = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    change(entries)
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
    _rewrite_manifest(storage, manifest, lambda data: data["files"]["control.jsonl"].update(
        sha256=sha256_file(path), bytes=path.stat().st_size))


@pytest.mark.parametrize("case", ["latest_revision_beyond_position", "revision_goes_back",
                                  "row_goes_back_within_revision", "revision_after_checkpoint",
                                  "row_not_an_integer", "gap_in_numbering"])
def test_a_control_log_that_is_not_this_sessions_history_is_refused(storage, case):
    session = Session.start("normal", storage)
    for row in (40, 130, 70, 75):  # 130 -> 70 starts a new revision; the earlier one stays in the log
        session.seek(row)
    manifest = session.save_checkpoint()
    assert Session.restore(manifest["checkpoint_id"], storage).next_row == 75

    def change(entries):
        last = entries[-1]
        if case == "latest_revision_beyond_position":
            last["row"] = 76
        elif case == "revision_goes_back":
            entries[1]["rev"] = last["rev"]
        elif case == "row_goes_back_within_revision":
            entries.append(dict(last, index=len(entries), row=last["row"] - 1))
        elif case == "revision_after_checkpoint":
            last["rev"] = manifest["rev"] + 1
        elif case == "row_not_an_integer":
            last["row"] = True
        else:
            del entries[1]

    _rewrite_control(storage, manifest, change)
    with pytest.raises(CheckpointRejected):
        Session.restore(manifest["checkpoint_id"], storage)
