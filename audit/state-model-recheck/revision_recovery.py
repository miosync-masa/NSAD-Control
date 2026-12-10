"""Check recovery of a local demo session after loss of the persisted revision file."""

import argparse
import hashlib
import importlib.util
import json
import signal
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from websockets.sync.client import connect


def read(client, endpoint):
    return client.get(endpoint).raise_for_status().json()


def operate(client, endpoint, **body):
    return client.post(endpoint, json=body).raise_for_status().json()


def verify_route(client, route):
    engines = read(client, "/api/session/meta")["integrity"]
    actual = {name: result["execution_path"] for name, result in engines.items()}
    assert actual == {"core": route, "phase2": route}, actual


def timeline(client):
    rows = read(client, "/api/session/records")["records"]
    omit = {"returned_wall_utc", "latency_ms"}
    return [
        {key: value for key, value in row.items() if key not in omit} for row in rows
    ]


def serial(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def reconnect(client, saved_cursor):
    query = urlencode(saved_cursor)
    url = str(client.base_url).replace("http:", "ws:").rstrip("/") + "/ws?" + query
    output = []
    with connect(url, proxy=None, open_timeout=15) as socket:
        while not output or output[-1]["type"] != "status":
            output.append(json.loads(socket.recv(timeout=15)))
    return output


def observe(backend, root, route, counter_condition):
    with backend(root, requested=route) as (writer, process):
        boot = read(writer, "/api/health")["boot_id"]
        operate(writer, "/api/session/start", scenario="normal")
        verify_route(writer, route)
        operate(writer, "/api/session/seek", row=90)
        checkpoint = operate(writer, "/api/checkpoints")
        operate(writer, "/api/session/seek", row=20)
        operate(writer, "/api/session/comm-loss", active=True)
        current = operate(writer, "/api/session/seek", row=55)["session"]
        cached = timeline(writer)
        cursor = {
            "session": current["session_id"],
            "rev": current["rev"],
            "cursor": len(cached),
            "control": len(read(writer, "/api/session/control-log")["entries"]),
        }
        assert cursor["rev"] > checkpoint["rev"] and len(cached) == 55
        assert cached[20]["kind"] == "lost"
        assert len(read(writer, "/api/checkpoints")["checkpoints"]) == 1
        process.kill()
        assert process.wait(timeout=10) == -signal.SIGKILL

    counter = root / "state" / "revision.json"
    assert json.loads(counter.read_text())["last_rev"] == cursor["rev"]
    if counter_condition == "missing":
        counter.unlink()
    with backend(root, requested=route) as (reader, _):
        assert read(reader, "/api/health")["boot_id"] != boot
        restored = operate(
            reader, f"/api/checkpoints/{checkpoint['checkpoint_id']}/restore"
        )
        verify_route(reader, route)
        session = restored["session"]
        assert session["session_id"] == cursor["session"] and session["head"] == 90
        authoritative = timeline(reader)
        assert len(authoritative) == 90 and authoritative[20]["kind"] == "frame"
        ws = reconnect(reader, cursor)
        types = [message["type"] for message in ws]
        resets = [m for m in ws if m["type"] == "reset"]
        sent = [m for m in ws if m["type"] == "records"]
        keep = resets[0]["keep_until"] if resets else cursor["cursor"]
        selected = cached[:keep]
        for message in sent:
            assert message["start"] == len(selected)
            selected.extend(
                {
                    key: value
                    for key, value in row.items()
                    if key not in {"returned_wall_utc", "latency_ms"}
                }
                for row in message["records"]
            )
        assert len(selected) == len(authoritative)
        differences = [
            i
            for i, (a, b) in enumerate(zip(selected, authoritative, strict=True))
            if serial(a) != serial(b)
        ]
        speed_before = read(reader, "/api/session")["playback"]["speed"]
        pending_action = reader.post(
            "/api/session/speed",
            json={"session_id": cursor["session"], "rev": cursor["rev"], "speed": 32},
        )
        speed_after = read(reader, "/api/session")["playback"]["speed"]
        return {
            "counter": counter_condition,
            "old_target_http": pending_action.status_code,
            "speed_before": speed_before,
            "speed_after": speed_after,
            "actual_route": route,
            "checkpoint_revision": checkpoint["rev"],
            "client_revision_before_restart": cursor["rev"],
            "restored_revision": session["rev"],
            "same_session_id": True,
            "restore_http": 200,
            "cached_count": cursor["cursor"],
            "restored_count": len(authoritative),
            "websocket_types": types,
            "websocket_keep_until": keep,
            "websocket_control_keep_until": resets[0]["control_keep_until"]
            if resets
            else None,
            "first_record_index": sent[0]["start"] if sent else None,
            "mismatched_client_rows": differences,
            "first_mismatched_kind": (
                {
                    "client": selected[differences[0]]["kind"],
                    "restored": authoritative[differences[0]]["kind"],
                }
                if differences
                else None
            ),
            "restored_records_sha256": hashlib.sha256(
                serial(authoritative).encode()
            ).hexdigest(),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr2_operations", type=Path)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.pr2_operations.parent))
    spec = importlib.util.spec_from_file_location(
        "legacy_operations", args.pr2_operations
    )
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    with tempfile.TemporaryDirectory(prefix="nsad-revision-recovery-") as directory:
        result = {
            case: observe(legacy.backend, Path(directory) / case, args.route, case)
            for case in ("intact", "missing")
        }
    assert (
        result["intact"]["restored_records_sha256"]
        == result["missing"]["restored_records_sha256"]
    )
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
