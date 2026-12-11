"""Control-P1 (CP1-B / CP1-C / CP1-D) pytest suite for inter-process storage mutual exclusion."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

from nsad_control.app import create_app
from nsad_control.runner import Runner

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PATH = REPO_ROOT / "scripts" / "cp1_concurrency_harness.py"


def _load_harness():
    spec = importlib.util.spec_from_file_location("cp1_concurrency_harness", HARNESS_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_in_process_second_runner_on_same_storage_fails_closed_with_zero_mutation(storage):
    """I-9 & I-14: even within one process, a second Runner on the same storage root (directly or via
    symlink) enters STORAGE_LOCKED fail-closed mode and rejects all 9 mutating POSTs with 409."""
    from fastapi.testclient import TestClient

    symlink_path = storage.parent / "var_alias_link"
    os.symlink(storage, symlink_path)

    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as owner:
        assert owner.get("/api/system").json()["storage_state"]["owned"] is True
        assert owner.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert owner.post("/api/session/seek", json={"row": 20}).status_code == 200
        saved = owner.post("/api/checkpoints", json={}).json()

        with TestClient(
            create_app(symlink_path), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)
        ) as contender:
            sys_info = contender.get("/api/system").json()
            assert sys_info["revision_state"]["healthy"] is False
            assert sys_info["revision_state"]["status"] == "STORAGE_LOCKED"
            assert sys_info["storage_state"]["owned"] is False
            for path, payload in (
                ("/api/session/start", {"scenario": "normal"}),
                ("/api/session/play", {"speed": 8}),
                ("/api/session/pause", {}),
                ("/api/session/speed", {"speed": 4}),
                ("/api/session/seek", {"row": 10}),
                ("/api/session/comm-loss", {"active": True}),
                ("/api/checkpoints", {}),
                (f"/api/checkpoints/{saved['checkpoint_id']}/restore", {}),
                ("/api/system/restart", {}),
            ):
                assert contender.post(path, json=payload).status_code == 409

        # Owner remains 100% healthy and can still seek/save/restore
        assert owner.post("/api/session/seek", json={"row": 35}).status_code == 200
        assert owner.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore").status_code == 200


def test_non_directory_storage_path_fails_closed_without_overwriting_file(tmp_path):
    """If NSAD_CONTROL_STORAGE points to an existing regular file, Runner fails closed without deleting it."""
    regular_file = tmp_path / "not_a_dir"
    regular_file.write_bytes(b"important-operator-file")
    runner = Runner(regular_file)
    try:
        desc = runner.revisions.describe()
        assert desc["healthy"] is False and desc["status"] == "INVALID_STORAGE_ROOT"
        assert regular_file.read_bytes() == b"important-operator-file"
    finally:
        runner.close()


def test_full_cp1_multi_process_concurrency_harness():
    """Executes the full CP1-D independent-OS-process mutual exclusion verification harness."""
    harness = _load_harness()
    report = harness.run_all()
    assert report["all_passed"] is True
    assert len(report["concurrency_cases"]) == 7
