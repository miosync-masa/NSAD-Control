"""Control-P1 (CP1-A / CP1-C / CP1-D) pytest suite for persistence transactions and crash durability."""
from __future__ import annotations

import errno
import importlib.util
import json
import sys
from pathlib import Path

import pytest

import nsad_control.checkpoints as ck
import nsad_control.persistence as persistence
from nsad_control.app import create_app
from nsad_control.session import RevisionCounter, list_checkpoints

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PATH = REPO_ROOT / "scripts" / "cp1_fault_injection_harness.py"


def _load_harness():
    spec = importlib.util.spec_from_file_location("cp1_fault_injection_harness", HARNESS_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_ensure_durable_dir_fsyncs_every_newly_created_ancestor_level(tmp_path, monkeypatch):
    """Newly created parent directories must have both themselves and their parents fsynced (CP1-A)."""
    fsynced: list[Path] = []
    real_fsync_dir = persistence.fsync_dir_strict

    def record_dir_fsync(path: Path) -> None:
        fsynced.append(Path(path))
        real_fsync_dir(path)

    monkeypatch.setattr(persistence, "fsync_dir_strict", record_dir_fsync)
    boundary = tmp_path / "var"
    deep = boundary / "sessions" / "sess-01" / "auto"
    created = persistence.ensure_durable_dir(deep, boundary=boundary)
    assert created == [
        boundary,
        boundary / "sessions",
        boundary / "sessions" / "sess-01",
        deep,
    ]
    for level in created:
        assert level in fsynced
        assert level.parent in fsynced


def test_directory_fsync_failure_is_never_suppressed(storage, monkeypatch):
    """CP1-A: _fsync_dir and _fsync_state_dir must never suppress OSError."""
    from fastapi.testclient import TestClient

    def broken_dir_fsync(_path: Path) -> None:
        raise OSError(errno.EIO, "simulated directory fsync EIO")

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        monkeypatch.setattr(ck, "fsync_dir_strict", broken_dir_fsync)
        resp = client.post("/api/checkpoints", json={})
        assert resp.status_code == 503
        assert client.get("/api/checkpoints").json()["checkpoints"] == []


def test_post_rename_directory_fsync_failure_is_indeterminate_and_fails_closed(storage, monkeypatch):
    """CP1-A / I-10 / I-14: rename succeeded + parent fsync failed -> INDETERMINATE (never 200,
    hidden from live checkpoint listing, runner latches PERSISTENCE_INDETERMINATE 409)."""
    from fastapi.testclient import TestClient

    real_dir_fsync = ck.fsync_dir_strict
    staging_fsyncs = {"n": 0}

    def fail_after_rename(path: Path) -> None:
        if ".staging-" in path.name:
            staging_fsyncs["n"] += 1
            real_dir_fsync(path)
            return
        if path.name == "checkpoints" and staging_fsyncs["n"] >= 2:
            raise OSError(errno.EIO, "post-rename parent directory fsync failed")
        real_dir_fsync(path)

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 15}).status_code == 200
        monkeypatch.setattr(ck, "fsync_dir_strict", fail_after_rename)
        resp = client.post("/api/checkpoints", json={})
        assert resp.status_code == 409
        monkeypatch.undo()

        assert client.get("/api/checkpoints").json()["checkpoints"] == []
        assert list_checkpoints(storage) == []
        rev_state = client.get("/api/system").json()["revision_state"]
        assert rev_state["healthy"] is False and rev_state["status"] == "PERSISTENCE_INDETERMINATE"
        assert client.post("/api/session/seek", json={"row": 20}).status_code == 409


def test_refused_restore_creates_zero_directories_in_storage(storage):
    """CP1-A / I-13: a refused restore must not create empty sessions/<id> directories on disk."""
    from fastapi.testclient import TestClient

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 25}).status_code == 200
        saved = client.post("/api/checkpoints", json={}).json()

        # Tamper manifest session_id & reseal: restore must fail 400 without creating sessions/tampered-id!
        ckpt_dir = storage / "checkpoints" / saved["checkpoint_id"]
        manifest_path = ckpt_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        original_raw = manifest_path.read_text(encoding="utf-8")
        manifest["session_id"] = "tampered-ghost-session"
        manifest["position"]["next_row"] = 999999
        manifest["seal"] = ck.seal_manifest(manifest, ck.seal_key(storage))
        manifest_path.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        try:
            assert client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 400
            assert not (storage / "sessions" / "tampered-ghost-session").exists()
        finally:
            manifest_path.write_text(original_raw, encoding="utf-8")


def test_full_cp1_fault_injection_and_volatile_power_loss_harness():
    """Executes the full CP1-D persistence fault-injection & volatile-cache power-loss crash harness."""
    harness = _load_harness()
    report = harness.run_all()
    assert report["all_passed"] is True
    assert report["volatile_power_loss_simulation"]["crash_images_evaluated"] >= 40
    assert report["volatile_power_loss_simulation"]["crash_images_booted_and_verified"] >= 10
    assert len(report["boundary_fault_cases"]) == 10


def test_short_write_raises_persistence_aborted_error(tmp_path, monkeypatch):
    """Short write (os.write returning 0) is immediately detected as PersistenceAbortedError."""
    monkeypatch.setattr("os.write", lambda _fd, _buf: 0)
    with pytest.raises(persistence.PersistenceAbortedError, match="short write"):
        persistence.create_temp_file_durable(tmp_path, ".probe-", b"0123456789")
    assert list(tmp_path.iterdir()) == []


def test_revision_counter_does_not_advance_memory_on_persist_failure(storage, monkeypatch):
    """I-11: RevisionCounter.value must remain unchanged when _persist fails before os.replace."""
    counter = RevisionCounter(storage)
    assert counter.next() == 0
    monkeypatch.setattr(
        "nsad_control.session.create_temp_file_durable",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            persistence.PersistenceAbortedError("disk full", err_no=errno.ENOSPC)
        ),
    )
    with pytest.raises(persistence.PersistenceAbortedError):
        counter.next()
    assert counter.value == 0
    monkeypatch.undo()
    assert counter.next() == 1
