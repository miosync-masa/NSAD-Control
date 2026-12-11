#!/usr/bin/env python3
"""Control-P1 differential probes for ancestor creation and competing readers."""
from __future__ import annotations

import argparse
import errno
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


def request_client(storage):
    return TestClient(
        create_app(storage), base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
    )


def get(api, endpoint):
    return api.get(endpoint).raise_for_status().json()


def observed_routes(api, route):
    actual = {
        name: meta["execution_path"]
        for name, meta in get(api, "/api/session/meta")["integrity"].items()
    }
    assert actual == {"core": route, "phase2": route}, actual
    return actual


def save(api, route):
    start = api.post("/api/session/start", json={"scenario": "normal"})
    assert start.status_code == 200, start.text
    paths = observed_routes(api, route)
    manual = api.post("/api/checkpoints", json={})
    assert manual.status_code == 200, manual.text
    return paths, manual.json()["checkpoint_id"]


def nested_parent_creation(work, route):
    parent = work / "outer" / "parent"
    storage = parent / "storage"
    real_mkdir, real_sync = os.mkdir, os.fsync
    operations = []

    def trace_mkdir(path, *args, **kwargs):
        result = real_mkdir(path, *args, **kwargs)
        target = Path(path)
        if target.is_absolute() and target.is_relative_to(work):
            operations.append(("mkdir", target.relative_to(work).as_posix()))
        return result

    def trace_sync(fd):
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        real_sync(fd)
        if target.is_relative_to(work) and target.is_dir():
            operations.append(("fsync", target.relative_to(work).as_posix()))

    with patch("os.mkdir", trace_mkdir), patch("os.fsync", trace_sync), request_client(storage) as api:
        paths, checkpoint_id = save(api, route)

    creation = operations.index(("mkdir", "outer/parent"))
    outer_synced_after_creation = ("fsync", "outer") in operations[creation + 1:]
    original_manifest = storage / "checkpoints" / checkpoint_id / "manifest.json"
    assert original_manifest.is_file()
    return {
        "execution_paths": paths,
        "save_http": 200,
        "mkdir_and_fsync_before_save_ack": operations,
        "fsync_created_entry_parent_after_mkdir": outer_synced_after_creation,
        "pass": outer_synced_after_creation,
    }


def die_after_storage_parent_fsync_error(work):
    storage = work / "storage"
    original_sync = os.fsync

    def fail_root_parent(fd):
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if target == work and storage.is_dir():
            raise OSError(errno.EIO, "injected failure syncing storage root parent")
        original_sync(fd)

    with patch("os.fsync", fail_root_parent), request_client(storage) as api:
        status = get(api, "/api/session")["revision_state"]
        assert status["status"] == "INVALID_STORAGE_ROOT", status
        (work / "worker-stop.json").write_text(json.dumps(status))
    os.kill(os.getpid(), signal.SIGKILL)


def cold_restart_after_root_parent_error(work, route):
    process = subprocess.run(
        [sys.executable, __file__, route, "--worker", "root", str(work)],
        capture_output=True, text=True, check=False, timeout=90,
    )
    assert process.returncode == -signal.SIGKILL, (process.returncode, process.stderr)
    status = json.loads((work / "worker-stop.json").read_text())
    storage = work / "storage"
    original_sync = os.fsync
    fsync_paths = []

    def trace_sync(fd):
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        original_sync(fd)
        if target.is_relative_to(work) and target.is_dir():
            fsync_paths.append(target.relative_to(work).as_posix())

    with patch("os.fsync", trace_sync), request_client(storage) as api:
        paths, checkpoint_id = save(api, route)
    parent_synced = "." in fsync_paths
    if not parent_synced:
        # Model the loss of just the unsynced root link while retaining its inode and contents.
        storage.rename(work / "unreachable-storage")
    with request_client(storage) as recovered:
        response = recovered.post(f"/api/checkpoints/{checkpoint_id}/restore", json={})
    return {
        "execution_paths": paths,
        "prior_process_exit": process.returncode,
        "prior_revision_state": status["status"],
        "save_http": 200,
        "directory_fsyncs_before_save_ack": fsync_paths,
        "storage_parent_synced_by_new_process": parent_synced,
        "explicit_single_root_entry_loss_model": not parent_synced,
        "restore_http": response.status_code,
        "pass": parent_synced and response.status_code == 200,
    }


def contender_worker(work):
    source = work / "storage"
    with request_client(source) as api:
        status = get(api, "/api/session")
        direct = get(api, "/api/checkpoints")
        restored = {}
        for checkpoint in direct["checkpoints"]:
            name = checkpoint["checkpoint_id"]
            restored[name] = api.post(f"/api/checkpoints/{name}/restore", json={}).status_code
        result = {
            "revision_state": status["revision_state"]["status"],
            "listed_rest": [item["checkpoint_id"] for item in direct["checkpoints"]],
            "listed_status": [item["checkpoint_id"] for item in status["checkpoints"]],
            "restore_statuses": restored,
        }
        (work / "contender.json").write_text(json.dumps(result))


def contender_during_unresolved_publication(work, route):
    storage = work / "storage"
    root = storage / "checkpoints"
    original_sync = checkpoints._fsync_dir
    evidence = {}

    with request_client(storage) as owner:
        paths, first = save(owner, route)

        def schedule_contender(directory):
            targets = sorted(item.name for item in root.iterdir() if not item.name.startswith("."))
            pending = [name for name in targets if name != first]
            if directory == root and pending and not evidence:
                # The owner has renamed the directory, but has not called successful fsync for it.
                detached = subprocess.run(
                    [sys.executable, __file__, route, "--worker", "contender", str(work)],
                    capture_output=True, text=True, check=False, timeout=90,
                )
                assert detached.returncode == 0, detached.stderr
                evidence.update(pending=pending[0], **json.loads((work / "contender.json").read_text()))
                raise OSError(errno.EIO, "injected post-publication parent fsync EIO")
            original_sync(directory)

        with patch.object(checkpoints, "_fsync_dir", schedule_contender):
            rejected = owner.post("/api/checkpoints", json={})
        assert rejected.status_code == 409, rejected.text
        owner_after = get(owner, "/api/session")
        assert owner_after["revision_state"]["status"] == "PERSISTENCE_INDETERMINATE"
        assert evidence["revision_state"] == "STORAGE_LOCKED"
        assert [item["checkpoint_id"] for item in owner_after["checkpoints"]] == [first]
        pending_visible = any(evidence["pending"] in evidence[key] for key in ("listed_rest", "listed_status"))
        return {
            "owner_execution_paths": paths,
            "owner_save_http": rejected.status_code,
            "owner_immediate_listed": [first],
            "competing_process": evidence,
            "pending_visible_by_contender": pending_visible,
            "pass": not pending_visible,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--worker", nargs=2)
    options = parser.parse_args()
    os.environ["NSAD_GATE1_PATH"] = options.route
    if options.worker:
        kind, work = options.worker
        {"root": die_after_storage_parent_fsync_error, "contender": contender_worker}[kind](Path(work))
        return 0
    cases = {}
    probes = (nested_parent_creation, cold_restart_after_root_parent_error, contender_during_unresolved_publication)
    for probe in probes:
        with TemporaryDirectory(prefix="cp1-reaccept-") as temporary:
            cases[probe.__name__] = probe(Path(temporary), options.route)
    report = {"route": options.route, "cases": cases, "all_passed": all(item["pass"] for item in cases.values())}
    result = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if options.output:
        options.output.write_text(result)
    print(result, end="")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
