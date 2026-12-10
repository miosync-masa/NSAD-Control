"""Observe read-only startup with static and in-flight local storage faults."""

import argparse
import hashlib
import json
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from nsad_control.app import create_app
from nsad_control.checkpoints import ensure_seal_key, remove_stale_staging
from nsad_control.session import RevisionCounter

KEY = Path("state/checkpoint-seal.key")
COUNTER = Path("state/revision.json")
STAGING = Path("checkpoints/.normal-r000020-x.staging-audit")
ABSENT = "missing_at_entry"
IN_FLIGHT = "missing_at_second_health_check"


def http(storage):
    return TestClient(
        create_app(storage),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
    )


def snapshot(root):
    tree = {}
    for path in sorted([root, *root.rglob("*")]):
        metadata = path.lstat()
        kind = "file" if stat.S_ISREG(metadata.st_mode) else "directory"
        tree[path.relative_to(root).as_posix()] = {
            "kind": kind,
            "mode": stat.S_IMODE(metadata.st_mode),
            "inode": metadata.st_ino,
            "mtime_ns": metadata.st_mtime_ns,
            "bytes": metadata.st_size if kind == "file" else None,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()
            if kind == "file"
            else None,
        }
    return tree


def seed(root, route):
    with http(root) as client:
        response = client.post("/api/session/start", json={"scenario": "normal"})
        assert response.status_code == 200
        assert response.json()["session"]["rev"] == 0
        meta = client.get("/api/session/meta").raise_for_status().json()
        engines = {
            name: row["execution_path"] for name, row in meta["integrity"].items()
        }
        assert engines == {"core": route, "phase2": route}
        client.post("/api/session/seek", json={"row": 20}).raise_for_status()
        saved = (
            client.post("/api/checkpoints").raise_for_status().json()["checkpoint_id"]
        )
    return saved, engines


def artifacts(root):
    key = root / KEY
    key.write_bytes(key.read_bytes()[:16])
    stage = root / STAGING
    stage.mkdir()
    (stage / "manifest.json").write_text("{}\n", encoding="utf-8")
    (root / "state" / ".revision-audit.tmp").write_text("partial\n", encoding="utf-8")
    (root / "state" / ".checkpoint-seal.key.audit.tmp").write_bytes(b"partial")


def check_boot(root, scenario, checkpoint_id):
    artifacts(root)
    if scenario == ABSENT:
        (root / COUNTER).unlink()
    baseline = snapshot(root)
    steps = []
    counter = None

    def profiler(frame, event, _argument):
        nonlocal baseline, counter
        code = frame.f_code
        if code == RevisionCounter.cleanup_temporaries.__code__:
            if event == "call":
                counter = frame.f_locals["self"]
                assert counter.storage == root and counter._status == "HEALTHY"
                if scenario == IN_FLIGHT:
                    # Drop the audit fixture exactly at the second health check.
                    # The production method and its result run unchanged.
                    (root / COUNTER).unlink()
                    baseline = snapshot(root)
                    steps.append(["fixture: counter removed", counter._status])
            elif event == "return":
                steps.append(["cleanup_temporaries returned", counter._status])
        elif event == "call" and code in (
            remove_stale_staging.__code__,
            ensure_seal_key.__code__,
        ):
            steps.append([code.co_name, counter._status])

    before_profile = sys.getprofile()
    sys.setprofile(profiler)
    try:
        client = http(root)
    finally:
        sys.setprofile(before_profile)

    with client:
        status = client.get("/api/session").raise_for_status().json()
        revision_state = status["revision_state"]
        assert status["session"] is None
        health = scenario == "healthy_control"
        assert revision_state["healthy"] is health
        assert revision_state["status"] == ("HEALTHY" if health else "MISSING")
        assert (
            client.get("/api/system").raise_for_status().json()["revision_state"]
            == revision_state
        )
        assert [
            c["checkpoint_id"]
            for c in client.get("/api/checkpoints")
            .raise_for_status()
            .json()["checkpoints"]
        ] == [checkpoint_id]
        operations = {}
        if not health:
            for endpoint, payload in (
                ("/api/session/start", {"scenario": "normal"}),
                (f"/api/checkpoints/{checkpoint_id}/restore", {}),
                ("/api/session/play", {}),
                ("/api/session/pause", {}),
                ("/api/session/speed", {"speed": 32}),
                ("/api/session/seek", {"row": 1}),
                ("/api/session/comm-loss", {"active": True}),
                ("/api/checkpoints", {}),
                ("/api/system/restart", {}),
            ):
                response = client.post(endpoint, json=payload)
                assert (
                    response.status_code == 409
                    and response.json()["detail"] == revision_state["reason"]
                )
                operations[endpoint] = response.status_code

    after = snapshot(root)
    differences = {
        path: [baseline.get(path), after.get(path)]
        for path in sorted(baseline.keys() | after.keys())
        if baseline.get(path) != after.get(path)
    }
    assert all(
        path == "checkpoints"
        or path.startswith(str(STAGING))
        or not path.startswith("checkpoints/")
        for path in differences
    )
    return {
        "revision_state": revision_state,
        "observed_calls": steps,
        "mutation_responses": operations,
        "tree_changes": differences,
        "same_finalized_checkpoints": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="control-readonly-order-") as directory:
        root = Path(directory)
        seed_path = root / "seed"
        checkpoint, paths = seed(seed_path, args.route)
        results = {}
        for name in ("healthy_control", ABSENT, IN_FLIGHT):
            target = root / name
            shutil.copytree(seed_path, target)
            results[name] = check_boot(target, name, checkpoint)
    args.output.write_text(
        json.dumps({"routes": paths, "cases": results}, indent=2, allow_nan=False)
        + "\n"
    )


if __name__ == "__main__":
    main()
