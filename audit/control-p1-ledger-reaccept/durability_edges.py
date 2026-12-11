#!/usr/bin/env python3
"""Independent D-32 tests for the ledger barrier and aliased storage roots."""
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

LEDGER = Path("state/published-checkpoints.json")


def client(storage):
    return TestClient(
        create_app(storage), base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
    )


def get(api, path):
    return api.get(path).raise_for_status().json()


def listed(payload):
    return sorted(item["checkpoint_id"] for item in payload["checkpoints"])


def start(api, route):
    started = api.post("/api/session/start", json={"scenario": "normal"})
    assert started.status_code == 200, started.text
    paths = {
        name: value["execution_path"]
        for name, value in get(api, "/api/session/meta")["integrity"].items()
    }
    assert paths == {"core": route, "phase2": route}, paths
    return paths


def save(api):
    response = api.post("/api/checkpoints", json={})
    assert response.status_code == 200, response.text
    return response.json()["checkpoint_id"]


def tree(root):
    result = {}
    for entry in (root, *root.rglob("*")):
        st = entry.lstat()
        result[entry.relative_to(root).as_posix()] = (
            st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns,
            hashlib.sha256(entry.read_bytes()).hexdigest() if entry.is_file() else None,
        )
    return result


def run_worker(worker, route, work):
    return subprocess.run(
        [sys.executable, __file__, route, "--worker", worker, str(work)],
        capture_output=True, text=True, check=False, timeout=90,
    )


def list_as_contender(work):
    storage = work / "storage"
    before = tree(storage)
    with client(storage) as api:
        status = get(api, "/api/session")
        direct = listed(get(api, "/api/checkpoints"))
        rest = {
            name: api.post(f"/api/checkpoints/{name}/restore", json={}).status_code
            for name in direct
        }
    after = tree(storage)
    result = {
        "revision_status": status["revision_state"]["status"],
        "by_rest": direct,
        "by_status": listed(status),
        "restore_http": rest,
        "tree_unchanged": before == after,
    }
    print(json.dumps(result))


def contender_snapshot(route, work):
    result = run_worker("contender", route, work)
    assert result.returncode == 0, result.stderr
    captured = json.loads(result.stdout)
    assert captured["revision_status"] == "STORAGE_LOCKED", captured
    assert all(status == 409 for status in captured["restore_http"].values()), captured
    assert captured["tree_unchanged"]
    return captured


def contend_at_catalog_commit(work, route):
    storage = work / "storage"
    state = storage / "state"
    ledger = storage / LEDGER
    public = storage / "checkpoints"
    original_sync = checkpoints._fsync_dir
    boundary = {}

    with client(storage) as owner:
        paths = start(owner, route)
        first = save(owner)
        synced_parents = []

        def fault_after_catalog_replace(target):
            if target == public:
                original_sync(target)
                synced_parents.append("checkpoints")
                return
            if target == state and ledger.is_file():
                ids = json.loads(ledger.read_text())["published"]
                pending = sorted(set(ids) - {first})
                if pending and not boundary:
                    assert len(pending) == 1 and (public / pending[0] / "manifest.json").is_file()
                    assert synced_parents, "the checkpoint parent barrier has not executed"
                    boundary.update(pending=pending[0], contender=contender_snapshot(route, work))
                    raise OSError(errno.EIO, "injected state directory fsync failure after catalog replace")
            original_sync(target)

        with patch.object(checkpoints, "_fsync_dir", fault_after_catalog_replace):
            response = owner.post("/api/checkpoints", json={})
        assert response.status_code == 409, response.text
        status = get(owner, "/api/session")
        assert status["revision_state"]["status"] == "PERSISTENCE_INDETERMINATE"
        assert listed(status) == [first]
        pending = boundary["pending"]
        after_error = contender_snapshot(route, work)
    (work / "recover-id").write_text(pending)
    new_owner = run_worker("recover", route, work)
    assert new_owner.returncode == 0, new_owner.stderr
    restored = json.loads(new_owner.stdout)
    assert restored["http"] == 200, restored

    during = boundary["contender"]
    leaks = any(pending in sample[key] for sample in (during, after_error) for key in ("by_rest", "by_status"))
    return {
        "execution_paths": paths,
        "prior_checkpoint": first,
        "pending": pending,
        "checkpoint_parent_sync_succeeded": bool(synced_parents),
        "contender_before_ledger_parent_fsync": during,
        "contender_after_ledger_parent_fsync_error": after_error,
        "owner_save_http": response.status_code,
        "owner_revision_status": status["revision_state"]["status"],
        "owner_list_after_failure": listed(status),
        "post_reconciliation": restored,
        "pass": not leaks,
    }


def reconcile_and_restore(work):
    storage = work / "storage"
    pending = (work / "recover-id").read_text()
    with client(storage) as api:
        response = api.post(f"/api/checkpoints/{pending}/restore", json={})
        print(json.dumps({"http": response.status_code, "listed": listed(get(api, "/api/checkpoints"))}))


def fail_real_root_creation(work):
    parent = work / "real-parent"
    storage = parent / "storage"
    real_fsync = os.fsync

    def inject(fd):
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if target == parent and storage.is_dir():
            raise OSError(errno.EIO, "injected fsync failure in canonical parent")
        real_fsync(fd)

    with patch("os.fsync", inject), client(storage) as api:
        seen = get(api, "/api/session")["revision_state"]["status"]
        assert seen == "INVALID_STORAGE_ROOT", seen
        (work / "worker-status.json").write_text(json.dumps(seen))
    os.kill(os.getpid(), signal.SIGKILL)


def alias_after_failed_root_parent(work, route):
    parent = work / "real-parent"
    parent.mkdir()
    alias_parent = work / "alias-parent"
    alias_parent.mkdir()
    canonical = parent / "storage"
    alias = alias_parent / "stable-alias"
    alias.symlink_to(canonical, target_is_directory=True)
    failed = run_worker("root", route, work)
    assert failed.returncode == -signal.SIGKILL, (failed.returncode, failed.stderr)
    assert canonical.is_dir() and alias.is_dir()
    status = json.loads((work / "worker-status.json").read_text())
    real_fsync = os.fsync
    calls = []

    def trace(fd):
        target = Path(os.readlink(f"/proc/self/fd/{fd}"))
        real_fsync(fd)
        if target.is_dir() and target.is_relative_to(work):
            calls.append(target.relative_to(work).as_posix())

    with patch("os.fsync", trace), client(alias) as api:
        paths = start(api, route)
        checkpoint = save(api)
    assert (canonical / "checkpoints" / checkpoint / "manifest.json").is_file()
    canonical_synced = parent.name in calls
    alias_synced = alias_parent.name in calls
    if not canonical_synced:
        # Simulate the loss of only the unsynced canonical root directory entry.
        canonical.rename(work / "unreachable-storage")
    with client(alias) as next_owner:
        restore = next_owner.post(f"/api/checkpoints/{checkpoint}/restore", json={})
    return {
        "execution_paths": paths,
        "first_process_exit": failed.returncode,
        "first_process_revision_status": status,
        "save_http": 200,
        "fsync_dirs_before_ack": calls,
        "alias_parent_synced": alias_synced,
        "canonical_parent_synced": canonical_synced,
        "canonical_entry_loss_model": not canonical_synced,
        "restore_after_reopen_http": restore.status_code,
        "pass": canonical_synced and restore.status_code == 200,
    }


def healthy_alias_immediate_restore(work, route):
    canonical = work / "real-storage"
    canonical.mkdir()
    alias = work / "alias"
    alias.symlink_to(canonical, target_is_directory=True)
    with client(alias) as owner:
        paths = start(owner, route)
        checkpoint = save(owner)
        rest_ids = listed(get(owner, "/api/checkpoints"))
        status_ids = listed(get(owner, "/api/session"))
        restored = owner.post(f"/api/checkpoints/{checkpoint}/restore", json={})
        assert (canonical / "checkpoints" / checkpoint / "manifest.json").is_file()
        ledger = canonical / LEDGER
        ledger_ids = json.loads(ledger.read_text())["published"] if ledger.is_file() else []
    return {
        "execution_paths": paths,
        "save_http": 200,
        "checkpoint": checkpoint,
        "ledger_ids": ledger_ids,
        "rest_ids": rest_ids,
        "status_ids": status_ids,
        "restore_http": restored.status_code,
        "pass": checkpoint in rest_ids and checkpoint in status_ids and restored.status_code == 200,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--worker", nargs=2)
    args = parser.parse_args()
    os.environ["NSAD_GATE1_PATH"] = args.route
    if args.worker:
        action, work = args.worker
        workers = {"contender": list_as_contender, "root": fail_real_root_creation, "recover": reconcile_and_restore}
        workers[action](Path(work))
        return 0
    cases = {}
    for probe in (contend_at_catalog_commit, alias_after_failed_root_parent, healthy_alias_immediate_restore):
        with TemporaryDirectory(prefix="cp1-ledger-audit-") as work:
            cases[probe.__name__] = probe(Path(work), args.route)
    passed = all(result["pass"] for result in cases.values())
    result = json.dumps({"route": args.route, "cases": cases, "all_passed": passed}, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(result + "\n")
    print(result)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
