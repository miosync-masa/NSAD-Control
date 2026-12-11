#!/usr/bin/env python3
"""Independent Control-P1 persistence probes using disposable local storage."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from nsad_control import checkpoints
from nsad_control.app import create_app


def client(storage):
    return TestClient(
        create_app(storage),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
    )


def get(api, path):
    response = api.get(path)
    assert response.status_code == 200, (path, response.text)
    return response.json()


def post(api, path, **payload):
    response = api.post(path, json=payload)
    assert response.status_code == 200, (path, response.text)
    return response.json()


def execution(api, route):
    paths = {
        name: value["execution_path"]
        for name, value in get(api, "/api/session/meta")["integrity"].items()
    }
    assert paths == {"core": route, "phase2": route}, paths
    return paths


def retry_unsynced_ancestor(storage, route):
    real_sync = os.fsync
    calls = []
    failed = False
    ancestor_synced = False
    entry = storage / "checkpoints"

    def trace_sync(fd):
        nonlocal failed, ancestor_synced
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if target == storage and not failed:
            failed = True
            calls.append({"target": ".", "result": "EIO"})
            raise OSError(errno.EIO, "one-shot failure syncing checkpoints ancestor")
        real_sync(fd)
        if target == storage:
            ancestor_synced = True
            calls.append({"target": ".", "result": "ok"})
        elif target.is_relative_to(entry) and target.is_dir():
            calls.append({"target": str(target.relative_to(storage)), "result": "ok"})

    with client(storage) as api:
        post(api, "/api/session/start", scenario="normal")
        actual = execution(api, route)
        post(api, "/api/session/seek", row=25)
        assert not entry.exists()
        with patch("os.fsync", trace_sync):
            first = api.post("/api/checkpoints", json={})
            assert first.status_code == 503, first.text
            assert failed and entry.is_dir() and list(entry.iterdir()) == []
            assert get(api, "/api/checkpoints")["checkpoints"] == []
            retry = api.post("/api/checkpoints", json={})
            assert retry.status_code == 200, retry.text
            checkpoint = retry.json()["checkpoint_id"]
            assert (entry / checkpoint / "manifest.json").is_file()

        assert [item["checkpoint_id"] for item in get(api, "/api/checkpoints")["checkpoints"]] == [checkpoint]

    # Model just the one unsynced parent link as lost. No disk power is interrupted.
    # This deliberately retains every child file; they are unreachable by the public name.
    if not ancestor_synced:
        entry.rename(storage.parent / "unreachable-checkpoints")
    with client(storage) as recovered:
        listed_after = get(recovered, "/api/checkpoints")["checkpoints"]
        restore = recovered.post(f"/api/checkpoints/{checkpoint}/restore", json={})
    return {
        "execution_paths": actual,
        "first_http": first.status_code,
        "retry_http": retry.status_code,
        "ancestor_fsync_confirmed": ancestor_synced,
        "fsync_trace": calls,
        "explicit_single_entry_loss_model": not ancestor_synced,
        "checkpoint_count_after_reopen": len(listed_after),
        "restore_after_reopen_http": restore.status_code,
        "pass": ancestor_synced and restore.status_code == 200,
    }


def member_digests(directory):
    return {
        item.name: hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(directory.iterdir())
        if item.is_file()
    }


def auto_kill_worker(storage, route, evidence):
    real_rename = os.rename
    with client(storage) as api:
        session = post(api, "/api/session/start", scenario="normal")["session"]
        actual = execution(api, route)
        post(api, "/api/session/seek", row=210)
        manual = post(api, "/api/checkpoints")["checkpoint_id"]
        old_auto = storage / "sessions" / session["session_id"] / "auto" / "00000200"
        assert old_auto.is_dir()
        evidence.write_text(json.dumps({
            "manual": manual,
            "auto": str(old_auto.relative_to(storage)),
            "original_members": member_digests(old_auto),
            "execution_paths": actual,
        }))
        post(api, "/api/session/seek", row=190)

        def kill_after_first_rename(source, target, *args, **kwargs):
            result = real_rename(source, target, *args, **kwargs)
            if Path(source) == old_auto and Path(target).name.startswith(".00000200.prev-"):
                os.kill(os.getpid(), signal.SIGKILL)
            return result

        with patch("os.rename", kill_after_first_rename):
            post(api, "/api/session/seek", row=210)
        raise AssertionError("rotation boundary did not execute")


def interrupted_auto_rotation(storage, route):
    evidence = storage.parent / "auto-before-kill.json"
    worker = subprocess.run(
        [sys.executable, __file__, route, "--worker", "auto-kill", str(storage), str(evidence)],
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert worker.returncode == -signal.SIGKILL, (worker.returncode, worker.stderr)
    before = json.loads(evidence.read_text())
    final = storage / before["auto"]
    backups = sorted(final.parent.glob(".00000200.prev-*"))
    assert not final.exists() and len(backups) == 1
    assert member_digests(backups[0]) == before["original_members"]
    staging_before = len(list(final.parent.glob(".00000200.staging-*")))
    with client(storage) as recovered:
        result = recovered.post(f"/api/checkpoints/{before['manual']}/restore", json={})
        assert result.status_code == 200, result.text
        actual = execution(recovered, route)
        preserved = final.is_dir() and member_digests(final) == before["original_members"]
        preserved_in_backup = any(
            member_digests(item) == before["original_members"]
            for item in final.parent.glob(".00000200.prev-*")
        )
        return {
            "worker_execution_paths": before["execution_paths"],
            "recovery_execution_paths": actual,
            "worker_exit": worker.returncode,
            "committed_auto_present_at_backup_before_recovery": True,
            "staging_count_before_recovery": staging_before,
            "manual_restore_http": result.status_code,
            "restored_head": result.json()["session"]["head"],
            "original_auto_present_after_recovery": preserved,
            "original_auto_retained_in_backup_after_recovery": preserved_in_backup,
            "pass": preserved or preserved_in_backup,
        }


def fsync_error_worker(storage, route, evidence):
    with client(storage) as api:
        post(api, "/api/session/start", scenario="normal")
        actual = execution(api, route)
        post(api, "/api/session/seek", row=25)
        prior = post(api, "/api/checkpoints")["checkpoint_id"]
        post(api, "/api/session/seek", row=35)
        original_sync = checkpoints._fsync_dir

        def fail_publication_parent(target):
            if target == storage / "checkpoints":
                raise OSError(errno.EIO, "public checkpoint parent sync failed")
            original_sync(target)

        with patch.object(checkpoints, "_fsync_dir", fail_publication_parent):
            aborted = api.post("/api/checkpoints", json={})
        assert aborted.status_code == 409, aborted.text
        status = get(api, "/api/session")
        assert status["revision_state"]["status"] == "PERSISTENCE_INDETERMINATE"
        assert [item["checkpoint_id"] for item in status["checkpoints"]] == [prior]
        failed = sorted(
            item.name for item in (storage / "checkpoints").iterdir()
            if not item.name.startswith(".") and item.name != prior
        )
        assert len(failed) == 1
        evidence.write_text(json.dumps({
            "checkpoint": failed[0],
            "failure_http": aborted.status_code,
            "same_process_status": status["revision_state"]["status"],
            "same_process_listed": False,
            "execution_paths": actual,
        }))
        os.kill(os.getpid(), signal.SIGKILL)


def unsynced_publication_after_process_death(storage, route):
    evidence = storage.parent / "public-before-kill.json"
    worker = subprocess.run(
        [sys.executable, __file__, route, "--worker", "fsync-error", str(storage), str(evidence)],
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert worker.returncode == -signal.SIGKILL, (worker.returncode, worker.stderr)
    before = json.loads(evidence.read_text())
    real_sync = os.fsync
    sync_calls = []

    def trace_sync(fd):
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if target in {storage, storage / "checkpoints", storage / "checkpoints" / before["checkpoint"]}:
            sync_calls.append(str(target.relative_to(storage)))
        real_sync(fd)

    # A fresh Python process opens the still-live VFS after SIGKILL.
    # Observe publication before restore advances the revision.
    with patch.object(os, "fsync", trace_sync), client(storage) as recovered:
        listed = get(recovered, "/api/checkpoints")["checkpoints"]
        present = any(item["checkpoint_id"] == before["checkpoint"] for item in listed)
        before_restore = sync_calls.copy()
        result = recovered.post(f"/api/checkpoints/{before['checkpoint']}/restore", json={})
        actual = execution(recovered, route) if result.status_code == 200 else None
    return {
        **before,
        "worker_exit": worker.returncode,
        "listed_after_new_process": present,
        "ancestor_or_checkpoint_fsync_before_listing": before_restore,
        "restore_http": result.status_code,
        "recovered_execution_paths": actual,
        "pass": not present or "checkpoints" in before_restore,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--worker", nargs=3, metavar=("ACTION", "STORAGE", "EVIDENCE"))
    options = parser.parse_args()
    os.environ["NSAD_GATE1_PATH"] = options.route
    if options.worker:
        action, storage, evidence = options.worker
        workers = {
            "auto-kill": auto_kill_worker,
            "fsync-error": fsync_error_worker,
        }
        workers[action](Path(storage), options.route, Path(evidence))
        return 0

    with TemporaryDirectory(prefix="independent-cp1-") as location:
        root = Path(location)
        report = {
            "retry_unsynced_ancestor": retry_unsynced_ancestor(root / "retry", options.route),
            "interrupted_auto_rotation": interrupted_auto_rotation(root / "auto", options.route),
            "unsynced_publication_after_process_death": unsynced_publication_after_process_death(
                root / "public", options.route
            ),
        }
    result = {"route": options.route, "cases": report, "all_passed": all(v["pass"] for v in report.values())}
    serialized = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if options.output:
        options.output.write_text(serialized)
    print(serialized, end="")
    return 0 if result["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
