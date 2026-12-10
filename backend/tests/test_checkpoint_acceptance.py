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
from nsad_control.session import Session, list_checkpoints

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
    key = ck.seal_key(storage)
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
