"""Control-P1 (CP1-A / CP1-C / CP1-D) pytest suite for persistence transactions and crash durability."""
from __future__ import annotations

import errno
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

# isort: split
import nsad_control.checkpoints as ck
import nsad_control.persistence as persistence
from nsad_control.app import create_app
from nsad_control.observer import ObservationHost
from nsad_control.session import RevisionCounter, Session, list_checkpoints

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


def test_cp1_m01_retry_after_failed_parent_fsync_resyncs_ancestor_before_success(tmp_path, monkeypatch):
    """CP1-M01 / I-10: if parent fsync fails after mkdir(child), a retry when child already exists
    in VFS must still fsync the parent directory before returning."""
    import pytest

    boundary = tmp_path / "var"
    persistence.ensure_durable_dir(boundary, boundary=boundary)
    child = boundary / "checkpoints"
    real_fsync_dir = persistence.fsync_dir_strict
    failed_once = {"done": False}
    post_fail_fsyncs: list[Path] = []

    def fail_parent_once(path: Path) -> None:
        resolved = Path(os.path.abspath(path))
        if resolved == Path(os.path.abspath(boundary)) and child.exists() and not failed_once["done"]:
            failed_once["done"] = True
            raise OSError(errno.EIO, "simulated parent directory fsync EIO")
        real_fsync_dir(path)
        if failed_once["done"]:
            post_fail_fsyncs.append(resolved)

    monkeypatch.setattr(persistence, "fsync_dir_strict", fail_parent_once)
    with pytest.raises(persistence.PersistenceAbortedError):
        persistence.ensure_durable_dir(child, boundary=boundary)
    assert child.is_dir()

    # Retry when child already exists MUST fsync both boundary (parent) and child!
    persistence.ensure_durable_dir(child, boundary=boundary)
    assert Path(os.path.abspath(boundary)) in post_fail_fsyncs
    assert Path(os.path.abspath(child)) in post_fail_fsyncs


def test_cp1_m02_remove_stale_staging_restores_intact_prev_backup_when_canonical_missing(storage):
    """CP1-M02 / I-13 / I-15: interrupted auto-checkpoint rotation leaving .00000200.prev-<id> and
    .00000200.staging-<id> must restore the committed .prev-* backup instead of deleting it."""
    from fastapi.testclient import TestClient

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/session/start", json={"scenario": "checkpoint_restart"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 210}).status_code == 200
        saved = client.post("/api/checkpoints", json={}).json()
        auto_dir = client.app.state.runner.session.session_dir / "auto"
        target = auto_dir / "00000200"
        manifest_bytes = (target / "manifest.json").read_bytes()

        backup = auto_dir / ".00000200.prev-interrupted01"
        staging = auto_dir / ".00000200.staging-interrupted01"
        os.rename(target, backup)
        staging.mkdir()
        (staging / "partial.tmp").write_bytes(b"incomplete")

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as rec:
        assert (target / "manifest.json").read_bytes() == manifest_bytes
        assert not backup.exists()
        assert not staging.exists()
        assert rec.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 200
        assert (target / "manifest.json").read_bytes() == manifest_bytes


def test_cp1_m03_startup_withholds_checkpoints_when_durability_reconciliation_fails(storage, monkeypatch):
    """CP1-M03 / I-10 / I-14 / I-15: a new process booting over storage must fsync checkpoints/ before
    listing; if that fsync fails, Runner fails closed (STORAGE_IO_ERROR) and lists zero checkpoints."""
    from fastapi.testclient import TestClient

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 20}).status_code == 200
        assert client.post("/api/checkpoints", json={}).status_code == 200

    real_fsync_dir = persistence.fsync_dir_strict

    def fail_ckpts_fsync(path: Path) -> None:
        if Path(os.path.abspath(path)) == Path(os.path.abspath(storage / "checkpoints")):
            raise OSError(errno.EIO, "persistent startup checkpoints fsync EIO")
        real_fsync_dir(path)

    monkeypatch.setattr(persistence, "fsync_dir_strict", fail_ckpts_fsync)
    monkeypatch.setattr(ck, "fsync_dir_strict", fail_ckpts_fsync)
    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as blocked:
        rev_state = blocked.get("/api/system").json()["revision_state"]
        assert rev_state["healthy"] is False and rev_state["status"] == "STORAGE_IO_ERROR"
        assert blocked.get("/api/checkpoints").json()["checkpoints"] == []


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


def test_cp1_r01_reconcile_syncs_existing_storage_parent_and_fails_closed_on_parent_eio(tmp_path, monkeypatch):
    """CP1-R01 / I-10 / I-15: when empty storage/ already exists in VFS after an interrupted root
    creation, a new owner must fsync storage.parent before accepting operations, and fail closed if
    storage.parent fsync continues to fail."""
    from fastapi.testclient import TestClient

    parent = tmp_path / "unsynced_parent"
    parent.mkdir()
    storage_root = parent / "storage"
    storage_root.mkdir(mode=0o700)

    real_fsync_dir = persistence.fsync_dir_strict

    def fail_parent(path: Path) -> None:
        if Path(os.path.abspath(path)) == Path(os.path.abspath(parent)):
            raise OSError(errno.EIO, "persistent storage.parent fsync EIO")
        real_fsync_dir(path)

    monkeypatch.setattr(persistence, "fsync_dir_strict", fail_parent)
    monkeypatch.setattr(ck, "fsync_dir_strict", fail_parent)
    with TestClient(create_app(storage_root), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as stopped:
        rev_state = stopped.get("/api/system").json()["revision_state"]
        assert rev_state["healthy"] is False and rev_state["status"] == "STORAGE_IO_ERROR"
        assert stopped.post("/api/session/start", json={"scenario": "normal"}).status_code == 409
    monkeypatch.undo()

    synced: list[Path] = []

    def record_fsync(path: Path) -> None:
        real_fsync_dir(path)
        synced.append(Path(os.path.abspath(path)))

    monkeypatch.setattr(persistence, "fsync_dir_strict", record_fsync)
    monkeypatch.setattr(ck, "fsync_dir_strict", record_fsync)
    with TestClient(create_app(storage_root), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as active:
        assert Path(os.path.abspath(parent)) in synced
        assert active.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert active.post("/api/checkpoints", json={}).status_code == 200


def test_cp1_r02_non_owning_locked_reader_never_lists_unfsynced_renamed_checkpoint(storage, monkeypatch):
    """CP1-R02 / I-10: between os.rename(staging, final) and parent fsync completion, a STORAGE_LOCKED
    reader must not include the pending checkpoint in GET /api/checkpoints or GET /api/session."""
    from fastapi.testclient import TestClient

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as owner:
        assert owner.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        first_id = owner.post("/api/checkpoints", json={}).json()["checkpoint_id"]
        ckpts_dir = storage / "checkpoints"
        real_ck_fsync = ck._fsync_dir
        observed: dict[str, object] = {}

        def pause_before_parent_fsync(directory: Path) -> None:
            if Path(os.path.abspath(directory)) == Path(os.path.abspath(ckpts_dir)) and not observed:
                pending = [p.name for p in ckpts_dir.iterdir() if not p.name.startswith(".") and p.name != first_id]
                if pending:
                    with TestClient(
                        create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)
                    ) as contender:
                        st = contender.get("/api/session").json()
                        direct = contender.get("/api/checkpoints").json()
                        observed["status"] = st["revision_state"]["status"]
                        observed["rest"] = [c["checkpoint_id"] for c in direct["checkpoints"]]
                        observed["session_ckpts"] = [c["checkpoint_id"] for c in st["checkpoints"]]
                        observed["pending"] = pending[0]
                        observed["restore_pending"] = contender.post(
                            f"/api/checkpoints/{pending[0]}/restore", json={}
                        ).status_code
                    raise OSError(errno.EIO, "injected post-rename parent fsync EIO")
            real_ck_fsync(directory)

        monkeypatch.setattr(ck, "_fsync_dir", pause_before_parent_fsync)
        assert owner.post("/api/session/seek", json={"row": 12}).status_code == 200
        assert owner.post("/api/checkpoints", json={}).status_code == 409
        monkeypatch.undo()

        assert observed["status"] == "STORAGE_LOCKED"
        assert observed["rest"] == [first_id]
        assert observed["session_ckpts"] == [first_id]
        assert observed["restore_pending"] == 409
        assert [c["checkpoint_id"] for c in owner.get("/api/checkpoints").json()["checkpoints"]] == [first_id]


def test_full_cp1_fault_injection_and_volatile_power_loss_harness():
    """Executes the full CP1-D persistence fault-injection & volatile-cache power-loss crash harness."""
    harness = _load_harness()
    report = harness.run_all()
    assert report["all_passed"] is True
    assert report["volatile_power_loss_simulation"]["crash_images_evaluated"] >= 40
    assert report["volatile_power_loss_simulation"]["crash_images_booted_and_verified"] >= 10
    assert len(report["boundary_fault_cases"]) == 15


def test_short_write_raises_persistence_aborted_error(tmp_path, monkeypatch):
    """Short write (os.write returning 0) is immediately detected as PersistenceAbortedError."""
    import pytest

    monkeypatch.setattr("os.write", lambda _fd, _buf: 0)
    with pytest.raises(persistence.PersistenceAbortedError, match="short write"):
        persistence.create_temp_file_durable(tmp_path, ".probe-", b"0123456789")
    assert list(tmp_path.iterdir()) == []


def test_revision_counter_does_not_advance_memory_on_persist_failure(storage, monkeypatch):
    """I-11: RevisionCounter.value must remain unchanged when _persist fails before os.replace."""
    import pytest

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


def test_catalog_fsync_failure_keeps_previous_snapshot_until_owner_recovers(storage, monkeypatch):
    from fastapi.testclient import TestClient

    def connect():
        return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    def ids(client, endpoint):
        return {item["checkpoint_id"] for item in client.get(endpoint).json()["checkpoints"]}

    with connect() as owner:
        assert owner.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        first = owner.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
        catalog = storage / ck.PUBLISHED_CHECKPOINTS_PATH
        sync_dir = ck._fsync_dir

        def fail_catalog_parent(path: Path) -> None:
            if path == catalog.parent and len(json.loads(catalog.read_text())["published"]) == 2:
                with connect() as contender:
                    assert contender.get("/api/session").json()["revision_state"]["status"] == "STORAGE_LOCKED"
                    assert ids(contender, "/api/checkpoints") == ids(contender, "/api/session") == {first}
                raise OSError(errno.EIO, "catalog replaced before state directory fsync")
            sync_dir(path)

        with monkeypatch.context() as patch:
            patch.setattr(ck, "_fsync_dir", fail_catalog_parent)
            assert owner.post("/api/checkpoints", json={}).status_code == 409

        catalog_ids = set(json.loads(catalog.read_text())["published"])
        assert len(catalog_ids) == 2
        assert owner.get("/api/session").json()["revision_state"]["status"] == "PERSISTENCE_INDETERMINATE"
        assert ids(owner, "/api/checkpoints") == {first}
        with connect() as contender:
            assert ids(contender, "/api/checkpoints") == ids(contender, "/api/session") == {first}

    with connect() as recovered:
        assert ids(recovered, "/api/checkpoints") == catalog_ids
        for saved_id in catalog_ids:
            assert recovered.post(f"/api/checkpoints/{saved_id}/restore", json={}).status_code == 200


def test_alias_owner_syncs_real_parent_and_publishes_manual_save(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    real_parent = tmp_path / "real-parent"
    storage = real_parent / "storage"
    storage.mkdir(parents=True)
    alias_parent = tmp_path / "alias-parent"
    alias_parent.mkdir()
    alias = alias_parent / "storage"
    alias.symlink_to(storage, target_is_directory=True)

    def connect():
        return TestClient(create_app(alias), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    sync_dir = persistence.fsync_dir_strict

    def fail_real_parent(path: Path) -> None:
        if path == real_parent:
            raise OSError(errno.EIO, "canonical root parent is not durable")
        sync_dir(path)

    with monkeypatch.context() as patch:
        patch.setattr(persistence, "fsync_dir_strict", fail_real_parent)
        with connect() as stopped:
            assert stopped.get("/api/session").json()["revision_state"]["status"] == "STORAGE_IO_ERROR"
            assert stopped.post("/api/session/start", json={"scenario": "normal"}).status_code == 409

    with connect() as owner:
        assert owner.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        saved = owner.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
        assert ck.read_published_checkpoint_ids(storage) == {saved}
        assert [item["checkpoint_id"] for item in owner.get("/api/checkpoints").json()["checkpoints"]] == [saved]
        assert owner.post(f"/api/checkpoints/{saved}/restore", json={}).status_code == 200

        replacement = tmp_path / "replacement"
        replacement.mkdir()
        alias.unlink()
        alias.symlink_to(replacement, target_is_directory=True)
        assert owner.post("/api/checkpoints", json={}).status_code == 409
        assert owner.get("/api/session").json()["revision_state"]["status"] == "OWNERSHIP_LOST"
        assert not list(replacement.iterdir())


def test_missing_derived_snapshot_is_rebuilt_before_legacy_checkpoint_is_served(storage):
    from fastapi.testclient import TestClient

    def connect():
        return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    with connect() as owner:
        assert owner.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        saved = owner.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
    (storage / ck.CHECKPOINT_LIST_SNAPSHOT_PATH).unlink()

    # An old-format storage root or a crash can leave only the durable catalog.
    assert ck.has_checkpoint_publication_history(storage)
    assert list_checkpoints(storage) == []
    with connect() as recovered:
        assert [item["checkpoint_id"] for item in recovered.get("/api/checkpoints").json()["checkpoints"]] == [saved]
        assert recovered.post(f"/api/checkpoints/{saved}/restore", json={}).status_code == 200


@pytest.mark.parametrize(
    ("scenario", "checkpoint_row", "replace_root"),
    [("normal", 200, False), ("checkpoint_restart", 360, True)],
)
def test_seek_keeps_owner_lease_after_storage_root_moves(storage, monkeypatch, scenario, checkpoint_row, replace_root):
    from fastapi.testclient import TestClient

    moved = storage.with_name("moved")
    advance_one = Session._advance_one
    moved_files = {}

    def relocate_before_checkpoint(session):
        if session.next_row + 1 == checkpoint_row:
            storage.rename(moved)
            moved_files.update(
                {path.relative_to(moved): path.read_bytes() for path in moved.rglob("*") if path.is_file()}
            )
            if replace_root:
                storage.mkdir()
        return advance_one(session)

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as owner:
        assert owner.post("/api/session/start", json={"scenario": scenario}).status_code == 200
        assert owner.post("/api/checkpoints", json={}).status_code == 200
        monkeypatch.setattr(Session, "_advance_one", relocate_before_checkpoint)

        assert owner.post("/api/session/seek", json={"row": checkpoint_row + 20}).status_code == 409
        end = owner.get("/api/session").json()
        assert end["storage_state"]["status"] == end["revision_state"]["status"] == "OWNERSHIP_LOST"
        assert owner.post("/api/checkpoints", json={}).status_code == 409
        assert moved_files
        files_after = {path.relative_to(moved): path.read_bytes() for path in moved.rglob("*") if path.is_file()}
        assert files_after == moved_files
        assert storage.exists() == replace_root
        if replace_root:
            assert list(storage.iterdir()) == []


def test_engine_serializer_cannot_recreate_storage_root_during_staging(storage, monkeypatch):
    from fastapi.testclient import TestClient

    moved = storage.with_name("moved")
    save_host = ObservationHost.save

    def relocate_during_staging(host, directory):
        storage.rename(moved)
        return save_host(host, directory)

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as owner:
        assert owner.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        saved_id = owner.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
        monkeypatch.setattr(ObservationHost, "save", relocate_during_staging)

        assert owner.post("/api/checkpoints", json={}).status_code == 409
        status = owner.get("/api/session").json()
        assert status["storage_state"]["status"] == status["revision_state"]["status"] == "OWNERSHIP_LOST"
        assert not storage.exists()
        assert ck.read_published_checkpoint_ids(moved) == {saved_id}
        assert {path.name for path in (moved / "checkpoints").iterdir() if not path.name.startswith(".")} == {saved_id}
