"""Audit genuine manual and scripted rewind saves with independent server processes."""

import argparse
import hashlib
import importlib.util
import json
import os
import signal
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

VOLATILE = {"latency_ms", "returned_wall_utc"}
SCRIPTED_ROW = 360


def get(client, path):
    return client.get(path).raise_for_status().json()


def post(client, path, **body):
    return client.post(path, json=body).raise_for_status().json()


def actual_route(client, requested):
    paths = {
        engine: entry["execution_path"]
        for engine, entry in get(client, "/api/session/meta")["integrity"].items()
    }
    assert paths == {"core": requested, "phase2": requested}, paths
    return paths


def seek(client, row):
    status = post(client, "/api/session/seek", row=row)
    assert status["session"]["head"] == row
    return status["seek"]["method"]


def records(client):
    response = client.get("/api/export/records.jsonl").raise_for_status()
    rows = [json.loads(line) for line in response.text.splitlines()]
    assert [entry["row"] for entry in rows] == list(range(len(rows)))
    return [
        {key: value for key, value in entry.items() if key not in VOLATILE}
        for entry in rows
    ]


def digest(rows):
    data = json.dumps(rows, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def snapshot(client):
    return {
        "status": get(client, "/api/session"),
        "control": get(client, "/api/session/control-log")["entries"],
        "records": records(client),
    }


def scripted_checkpoints(client):
    return [
        item
        for item in get(client, "/api/checkpoints")["checkpoints"]
        if item["kind"] == "scripted" and item["position"]["next_row"] == SCRIPTED_ROW
    ]


def capture_case(client, case, route):
    scenario = "normal" if case == "manual" else "checkpoint_restart"
    post(client, "/api/session/start", scenario=scenario)
    paths = actual_route(client, route)
    if case == "manual":
        seek(client, 310)
        rewind = seek(client, 250)
        checkpoint = post(client, "/api/checkpoints")
        prefix = records(client)
        tail = 320
    else:
        seek(client, 700)
        post(
            client, "/api/checkpoints"
        )  # refresh public list after scheduled saves made during seek
        initial = scripted_checkpoints(client)
        assert len(initial) == 1, initial
        post(client, f"/api/checkpoints/{initial[0]['checkpoint_id']}/restore")
        seek(client, 700)
        rewind = seek(client, 380)
        post(
            client, "/api/checkpoints"
        )  # refresh list without changing the scripted checkpoint
        created = [item for item in scripted_checkpoints(client) if item not in initial]
        assert rewind == "epoch_start_full_replay" and len(created) == 1, (
            rewind,
            created,
        )
        checkpoint = created[0]
        prefix = records(client)[:SCRIPTED_ROW]
        tail = 720
    seek(client, tail)
    return checkpoint, prefix, records(client), paths, rewind


def try_restore(client, checkpoint, prefix, full, control, route):
    checkpoint_id = checkpoint["checkpoint_id"]
    before = snapshot(client)
    response = client.post(f"/api/checkpoints/{checkpoint_id}/restore")
    assert response.status_code in (200, 400), response.text
    result = {"http": response.status_code}
    if response.status_code == 400:
        assert snapshot(client) == before, (
            "rejected restore modified the running session"
        )
        result["detail"] = response.json()["detail"]
        result["running_state_equal"] = True
    else:
        actual_route(client, route)
        assert digest(records(client)) == digest(prefix)
        accepted_control = get(client, "/api/session/control-log")["entries"]
        assert accepted_control[: len(control)] == control
        assert get(client, "/api/session")["session"]["head"] == len(prefix)
        seek(client, len(full))
        assert digest(records(client)) == digest(full)
        result.update(
            prefix_equal=True, control_prefix_equal=True, continued_equal=True
        )
    return result


def exercise(backend, root, route, case):
    with (
        patch.dict(os.environ, {"PYTHONHASHSEED": "11"}),
        backend(root, requested=route) as (writer, child),
    ):
        origin = get(writer, "/api/health")
        checkpoint, prefix, full, paths, rewind = capture_case(writer, case, route)
        pos = checkpoint["position"]["next_row"]
        directory = root / "checkpoints" / checkpoint["checkpoint_id"]
        control = [
            json.loads(line)
            for line in (directory / "control.jsonl").read_text().splitlines()
        ]
        assert len(prefix) == pos and max(item["row"] for item in control) > pos
        if case == "scripted":
            assert control[-1]["row"] == 700 and control[-1]["rev"] < checkpoint["rev"]
        else:
            assert control[-1]["row"] == pos and control[-1]["rev"] == checkpoint["rev"]
        warm = try_restore(writer, checkpoint, prefix, full, control, route)
        child.kill()
        assert child.wait(timeout=10) == -signal.SIGKILL
    with (
        patch.dict(os.environ, {"PYTHONHASHSEED": "29"}),
        backend(root, requested=route) as (reader, _),
    ):
        assert get(reader, "/api/health")["boot_id"] != origin["boot_id"]
        # A live session also makes the no-side-effect assertion observable after a cold boot.
        post(reader, "/api/session/start", scenario="normal")
        actual_route(reader, route)
        seek(reader, 17)
        cold = try_restore(reader, checkpoint, prefix, full, control, route)
    return {
        "route": paths,
        "saved_row": pos,
        "listed_after_save": True,
        "seek_method": rewind,
        "manifest_revision": checkpoint["rev"],
        "saved_control": [
            {key: item[key] for key in ("index", "type", "row", "rev")}
            for item in control
        ],
        "prefix_sha256": digest(prefix),
        "continued_sha256": digest(full),
        "continued_through": len(full),
        "warm": warm,
        "cold": cold,
        "different_process": True,
        "python_hash_seed": [11, 29],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr2_operations", type=Path)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    sys.path.insert(0, str(arguments.pr2_operations.parent))
    spec = importlib.util.spec_from_file_location(
        "legacy_operations", arguments.pr2_operations
    )
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    with tempfile.TemporaryDirectory(prefix="control-scripted-qa-") as directory:
        result = {
            case: exercise(
                legacy.backend, Path(directory) / case, arguments.route, case
            )
            for case in ("manual", "scripted")
        }
    arguments.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
