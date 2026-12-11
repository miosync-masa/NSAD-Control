"""Residual publication and bootstrap regressions, through the real storage interfaces."""
from __future__ import annotations

import errno
import json
import os
import shutil

import pytest
from fastapi.testclient import TestClient

# isort: split
import nsad_control.checkpoints as checkpoints
from nsad_control.app import create_app
from nsad_control.session import RevisionCounter


def client_for(storage):
    return TestClient(create_app(storage), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def post(client, path, body=None):
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def save_at(client, row):
    post(client, "/api/session/seek", {"row": row})
    return post(client, "/api/checkpoints")["checkpoint_id"]


def catalog_ids(storage):
    return set(json.loads((storage / checkpoints.PUBLISHED_CHECKPOINTS_PATH).read_bytes())["published"])


@pytest.mark.parametrize("view_state", ["missing", "corrupt", "stale"])
def test_live_save_retains_catalog_ids_when_view_is_lost(tmp_path, view_state):
    storage = tmp_path / "storage"
    with client_for(storage) as client:
        post(client, "/api/session/start", {"scenario": "normal"})
        a = save_at(client, 15)
        view = storage / checkpoints.CHECKPOINT_LIST_SNAPSHOT_PATH
        stale = view.read_bytes()
        b = save_at(client, 25)
        if view_state == "missing":
            view.unlink()
        else:
            view.write_bytes(stale if view_state == "stale" else b"[")
        c = save_at(client, 35)
        ids = {a, b, c}
        assert catalog_ids(storage) == checkpoints.read_published_checkpoint_ids(storage) == ids
        assert {item["checkpoint_id"] for item in client.get("/api/checkpoints").json()["checkpoints"]} == ids
        for checkpoint in (a, b, c):
            post(client, f"/api/checkpoints/{checkpoint}/restore")


@pytest.mark.parametrize("failure", [errno.EIO, errno.ENOSPC])
def test_view_repair_fault_leaves_catalog_and_active_session_untouched(tmp_path, monkeypatch, failure):
    storage = tmp_path / "storage"
    with client_for(storage) as client:
        post(client, "/api/session/start", {"scenario": "normal"})
        a, b = save_at(client, 15), save_at(client, 25)
        view = storage / checkpoints.CHECKPOINT_LIST_SNAPSHOT_PATH
        view.unlink()
        catalog = storage / checkpoints.PUBLISHED_CHECKPOINTS_PATH
        before = catalog.stat().st_mtime_ns, catalog.read_bytes()
        session_before = client.get("/api/session").json()["session"]
        replace = os.replace

        def fail_view(src, dst, *args, **kwargs):
            if dst == view:
                raise OSError(failure, "injected view replacement failure")
            return replace(src, dst, *args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(os, "replace", fail_view)
            assert client.post(f"/api/checkpoints/{a}/restore").status_code == 503
            assert not view.exists()
            assert (catalog.stat().st_mtime_ns, catalog.read_bytes()) == before
            assert client.get("/api/session").json()["session"] == session_before
        post(client, f"/api/checkpoints/{a}/restore")
        assert checkpoints.read_published_checkpoint_ids(storage) == {a, b}
        assert (catalog.stat().st_mtime_ns, catalog.read_bytes()) == before
        c = save_at(client, 35)
        assert catalog_ids(storage) == checkpoints.read_published_checkpoint_ids(storage) == {a, b, c}
        for checkpoint in (a, b, c):
            post(client, f"/api/checkpoints/{checkpoint}/restore")


@pytest.mark.parametrize("catalog_state", ["missing", "corrupt"])
def test_live_untrusted_catalog_does_not_use_view_or_promote_save(tmp_path, catalog_state):
    storage = tmp_path / "storage"
    with client_for(storage) as client:
        post(client, "/api/session/start", {"scenario": "normal"})
        a, b = save_at(client, 15), save_at(client, 25)
        catalog = storage / checkpoints.PUBLISHED_CHECKPOINTS_PATH
        if catalog_state == "missing":
            catalog.unlink()
        else:
            catalog.write_bytes(b"{")
        post(client, "/api/session/seek", {"row": 35})
        assert client.post("/api/checkpoints").status_code == 503
        assert checkpoints.read_published_checkpoint_ids(storage) == {a, b}
        assert {p.name for p in (storage / "checkpoints").iterdir()} == {a, b}
        if catalog_state == "missing":
            assert not catalog.exists()
        else:
            assert catalog.read_bytes() == b"{"
    if catalog_state == "corrupt":
        with client_for(storage) as client:
            assert client.get("/api/session").json()["revision_state"]["status"] == "STORAGE_IO_ERROR"
            assert client.get("/api/checkpoints").json()["checkpoints"] == []
            assert client.post(f"/api/checkpoints/{a}/restore").status_code == 409
        assert catalog.read_bytes() == b"{"


def test_missing_catalog_cold_recovery_requires_a_valid_seal(tmp_path):
    storage = tmp_path / "storage"
    with client_for(storage) as client:
        post(client, "/api/session/start", {"scenario": "normal"})
        original = save_at(client, 15)
    root = storage / "checkpoints"
    candidate = "normal-unauthenticated"
    shutil.copytree(root / original, root / candidate)
    manifest_path = root / candidate / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["checkpoint_id"] = candidate
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (storage / checkpoints.PUBLISHED_CHECKPOINTS_PATH).unlink()
    with client_for(storage) as client:
        assert catalog_ids(storage) == checkpoints.read_published_checkpoint_ids(storage) == {original}
        assert client.post(f"/api/checkpoints/{candidate}/restore").status_code == 400
        post(client, f"/api/checkpoints/{original}/restore")
    assert manifest_path.is_file()


@pytest.mark.parametrize("old_marker,old_tmp", [
    (False, b""), (False, b"initialized\n"), (True, None), (True, b""), (True, b'{"last_rev": 0}'),
])
def test_d33_legacy_crash_images_remain_ambiguous(tmp_path, old_marker, old_tmp):
    state = tmp_path / "state"
    state.mkdir()
    (state / "checkpoint-seal.key").write_bytes(bytes(32))
    (tmp_path / "sessions" / "checkpoint_restart-old").mkdir(parents=True)
    if old_marker:
        (state / ".revision-initialized").write_bytes(b"initialized\n")
    if old_tmp is not None:
        name = ".revision-1325-token.tmp" if old_marker else ".revision-init-1325-token.tmp"
        (state / name).write_bytes(old_tmp)
    before = {p.name: p.stat().st_mtime_ns for p in state.iterdir()}
    for _ in range(2):
        with client_for(tmp_path) as client:
            assert client.get("/api/session").json()["revision_state"]["status"] == "MISSING"
            assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 409
    assert {p.name: p.stat().st_mtime_ns for p in state.iterdir()} == before


def test_issued_revision_without_checkpoint_cannot_be_reinitialized(tmp_path):
    counter = RevisionCounter(tmp_path)
    assert counter.next() == 0
    assert counter.next() == 1
    counter.path.unlink()
    for _ in range(2):
        with client_for(tmp_path) as client:
            assert client.get("/api/session").json()["revision_state"]["status"] == "MISSING"
            assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 409
    assert not counter.path.exists()
    assert counter.marker_path.read_bytes() == b"initialized\n"


def test_bootstrap_intent_with_real_saved_history_fails_closed(tmp_path):
    storage = tmp_path / "storage"
    with client_for(storage) as client:
        post(client, "/api/session/start", {"scenario": "normal"})
        a = save_at(client, 15)
    state = storage / "state"
    (state / ".revision-initialized").write_bytes(b"initializing-control-p1.1\n")
    (state / "revision.json").unlink()
    with client_for(storage) as client:
        assert client.get("/api/session").json()["revision_state"]["status"] == "CORRUPTED"
        assert client.post(f"/api/checkpoints/{a}/restore").status_code == 409
