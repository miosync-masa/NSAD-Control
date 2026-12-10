"""Independent process-boundary and save-publication probes for PR #3."""

import argparse
import hashlib
import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

KEY = Path("state/checkpoint-seal.key")
CASES = (
    "normal",
    "load_switch",
    "unknown_tag_hold",
    "comm_loss",
    "structural_deviation",
    "checkpoint_restart",
    "full_tour",
)
VOLATILE = {"latency_ms", "returned_wall_utc"}


def call(client, path, body=None, *, post=False):
    response = client.post(path, json=body) if post else client.get(path)
    assert response.status_code == 200, (path, response.status_code, response.text)
    return response.json()


def route_check(client, route):
    actual = {
        name: item["execution_path"]
        for name, item in call(client, "/api/session/meta")["integrity"].items()
    }
    assert actual == {"core": route, "phase2": route}, actual
    return actual


def seek(client, row):
    call(client, "/api/session/seek", {"row": row}, post=True)
    status = call(client, "/api/session")["session"]
    records = call(client, f"/api/session/records?start={max(0, row - 2)}")
    assert status["head"] == records["head"] == row, (status, records)
    assert [entry["row"] for entry in records["records"]] == list(
        range(max(0, row - 2), row)
    )


def saved_id(client):
    return call(client, "/api/checkpoints", post=True)["checkpoint_id"]


def restore(client, checkpoint):
    started = time.perf_counter()
    call(client, f"/api/checkpoints/{checkpoint}/restore", post=True)
    return round(1000 * (time.perf_counter() - started), 3)


def timeline(client):
    response = client.get("/api/export/records.jsonl")
    response.raise_for_status()
    records = [
        {key: value for key, value in json.loads(line).items() if key not in VOLATILE}
        for line in response.text.splitlines()
    ]
    assert [item["row"] for item in records] == list(range(len(records)))
    canon = json.dumps(
        records,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    return len(records), hashlib.sha256(canon).hexdigest()


def wait_for(predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise TimeoutError("stage was not reached")
        time.sleep(0.025)


def key_child(storage, marker, side):
    from nsad_control import checkpoints
    from nsad_control.app import create_app

    link = os.link

    def at_link(source, target, **kwargs):
        if Path(target) != storage / KEY:
            return link(source, target, **kwargs)
        assert Path(source).stat().st_size == 32
        if side == "after":
            link(source, target, **kwargs)
        marker.write_text(Path(source).name)
        signal.pause()
        raise AssertionError("publication hook resumed")

    with patch.object(checkpoints.os, "link", at_link):
        create_app(storage)


def publication(backend, root, route, side):
    storage, marker = root / side, root / f"{side}.txt"
    with subprocess.Popen(
        [sys.executable, __file__, "--key-child", str(storage), str(marker), side]
    ) as child:
        try:

            def stage():
                assert child.poll() is None, child.returncode
                return marker.exists() and marker.stat().st_size > 0

            wait_for(stage)
        finally:
            child.kill()
            assert child.wait(timeout=10) == -signal.SIGKILL

    key = storage / KEY
    temp = key.with_name(marker.read_text())
    assert temp.stat().st_size == 32
    final_bytes = key.read_bytes() if key.exists() else None
    assert (final_bytes is not None) == (side == "after")
    if final_bytes is not None:
        assert len(final_bytes) == 32

    with backend(storage, requested=route) as (client, _):
        assert len(key.read_bytes()) == 32 and not temp.exists()
        assert stat.S_IMODE(key.stat().st_mode) == 0o600
        if final_bytes is not None:
            assert key.read_bytes() == final_bytes
        assert not call(client, "/api/checkpoints")["checkpoints"]
        call(client, "/api/session/start", {"scenario": "normal"}, post=True)
        route_check(client, route)
        seek(client, 20)
        snapshot = timeline(client)
        restore(client, saved_id(client))
        assert timeline(client) == snapshot
    return {
        "temporary_bytes_at_kill": 32,
        "final_bytes_at_kill": 32 if final_bytes else None,
        "existing_key_preserved": final_bytes is not None,
        "temporary_removed": True,
        "recovered_key_mode": "0600",
        "manual_save_http": 200,
        "restore_http": 200,
    }


def save_failure(backend, storage, route):
    with backend(storage, requested=route) as (client, _):
        status = call(client, "/api/session/start", {"scenario": "normal"}, post=True)
        route_check(client, route)
        # A disposable local storage fault. A regular file cannot contain auto/00000200.
        obstructed = storage / "sessions" / status["session"]["session_id"] / "auto"
        obstructed.touch(exist_ok=False)
        seek(client, 201)
        failures = [
            entry
            for entry in call(client, "/api/session/control-log")["entries"]
            if entry["type"] == "auto_checkpoint_failed"
        ]
        assert len(failures) == 1 and failures[0]["base_row"] == 200, failures
        assert failures[0]["row"] == 200
        snapshot = timeline(client)
        assert snapshot[0] == 201
        obstructed.unlink()
        checkpoint = saved_id(client)
        restore(client, checkpoint)
        assert timeline(client) == snapshot
        seek(client, 202)
        return {
            "injected_failure_logged_at": 200,
            "head_status": 201,
            "head_records": 201,
            "post_recovery_head": 202,
            "snapshot_sha256": snapshot[1],
        }


def process_probe(backend, storage, route, latest_only=False):
    scenes = ("full_tour",) if latest_only else CASES
    expected = {}
    with (
        patch.dict(os.environ, {"PYTHONHASHSEED": "11"}),
        backend(storage, requested=route) as (writer, child),
    ):
        writer_boot = call(writer, "/api/health")["boot_id"]
        assert child.pid == call(writer, "/api/health")["pid"]
        for scenario in scenes:
            status = call(
                writer, "/api/session/start", {"scenario": scenario}, post=True
            )
            route_check(writer, route)
            last = status["session"]["rows"]
            point = {}
            if scenario == "full_tour":
                seek(writer, 3)
                point["early_checkpoint"] = saved_id(writer)
                point["early"] = timeline(writer)
            if scenario == "normal":
                seek(writer, 150)
                call(writer, "/api/session/comm-loss", {"active": True}, post=True)
                seek(writer, 190)
                call(writer, "/api/session/comm-loss", {"active": False}, post=True)
                seek(writer, 220)
                point["outage_checkpoint"] = saved_id(writer)
                point["outage"] = timeline(writer)
            seek(writer, last)
            point.update(row=last, checkpoint=saved_id(writer), latest=timeline(writer))
            call(writer, "/api/session/play", {"speed": 0}, post=True)
            wait_for(lambda: call(writer, "/api/session")["session"]["finished"])
            point["end"] = timeline(writer)
            assert point["end"][0] == last + 1
            expected[scenario] = point
        child.kill()
        assert child.wait(timeout=10) == -signal.SIGKILL
    evidence = {}
    with (
        patch.dict(os.environ, {"PYTHONHASHSEED": "29"}),
        backend(storage, requested=route) as (reader, child),
    ):
        assert call(reader, "/api/health")["boot_id"] != writer_boot
        assert child.pid == call(reader, "/api/health")["pid"]
        for scenario, point in expected.items():
            elapsed = restore(reader, point["checkpoint"])
            route_check(reader, route)
            assert timeline(reader) == point["latest"]
            status = call(reader, "/api/session")["session"]
            assert status["head"] == point["row"] and not status["finished"]
            row = {
                "row": point["row"],
                "first_restore_in_reader_ms": elapsed,
                "prefix_sha256": point["latest"][1],
                "end_sha256": point["end"][1],
            }
            if scenario == "full_tour":
                row["warm_latest_ms"] = []
                row["warm_row3_ms"] = []
                for _ in range(3):
                    row["warm_row3_ms"].append(
                        restore(reader, point["early_checkpoint"])
                    )
                    assert timeline(reader) == point["early"]
                    row["warm_latest_ms"].append(restore(reader, point["checkpoint"]))
                    assert timeline(reader) == point["latest"]
            call(reader, "/api/session/play", {"speed": 0}, post=True)
            wait_for(lambda: call(reader, "/api/session")["session"]["finished"])
            assert timeline(reader) == point["end"]
            if scenario == "normal":
                restore(reader, point["outage_checkpoint"])
                assert timeline(reader) == point["outage"]
                seek(reader, point["row"])
                assert timeline(reader) == point["latest"]
                row["operator_outage_row220_and_continuation_match"] = True
            evidence[scenario] = row
    return {
        "process_discontinuity": "writer SIGKILL, distinct reader boot ID",
        "python_hash_seed": [11, 29],
        "scenarios": evidence,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr2_operations", type=Path)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--latest-only", action="store_true")
    options = parser.parse_args()
    sys.path.insert(0, str(options.pr2_operations.parent))
    spec = importlib.util.spec_from_file_location(
        "pr2_operations", options.pr2_operations
    )
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    with tempfile.TemporaryDirectory(prefix="control-replay-qa-") as directory:
        root = Path(directory)
        result = {
            "route": options.route,
            "process": process_probe(
                legacy.backend, root / "process", options.route, options.latest_only
            ),
        }
        if not options.latest_only:
            result["key_publication"] = {
                side: publication(legacy.backend, root, options.route, side)
                for side in ("before", "after")
            }
            result["auto_save_failure"] = save_failure(
                legacy.backend, root / "failure", options.route
            )
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1] == "--key-child":
        key_child(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
    else:
        main()
