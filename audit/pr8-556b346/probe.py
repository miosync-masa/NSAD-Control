"""Audit read-only stop and healthy checkpoint recovery on local demo processes."""

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

from websockets.sync.client import connect

KEY = Path("state/checkpoint-seal.key")
REVISION = Path("state/revision.json")
VOLATILE = {"latency_ms", "returned_wall_utc"}
TARGETED = {
    "/api/session/play": {},
    "/api/session/pause": {},
    "/api/session/speed": {"speed": 32},
    "/api/session/seek": {"row": 10},
    "/api/session/comm-loss": {"active": True},
    "/api/checkpoints": {},
}


def call(client, endpoint, payload=None):
    response = (
        client.get(endpoint) if payload is None else client.post(endpoint, json=payload)
    )
    return response.raise_for_status().json()


def sigkill(child):
    child.kill()
    assert child.wait(timeout=10) == -signal.SIGKILL


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


def clean(records):
    return [
        {key: value for key, value in row.items() if key not in VOLATILE}
        for row in records
    ]


def verify_route(client, route):
    actual = {
        engine: details["execution_path"]
        for engine, details in call(client, "/api/session/meta")["integrity"].items()
    }
    assert actual == {"core": route, "phase2": route}


def snapshot(root):
    return {
        str(file.relative_to(root)): {
            "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
            "mode": stat.S_IMODE(file.stat().st_mode),
            "mtime_ns": file.stat().st_mtime_ns,
            "bytes": file.stat().st_size,
        }
        for file in root.rglob("*")
        if file.is_file()
    }


def prepare(backend, root, route):
    with backend(root, requested=route) as (client, child):
        initial = call(client, "/api/session")
        assert initial["revision_state"]["status"] == "FRESH"
        assert initial["revision_state"]["last_rev"] is None
        started = call(
            client, "/api/session/start", {"scenario": "checkpoint_restart"}
        )["session"]
        assert started["rev"] == 0
        verify_route(client, route)
        call(client, "/api/session/seek", {"row": 700})
        manual = call(client, "/api/checkpoints", {})
        scripts = [
            c
            for c in call(client, "/api/checkpoints")["checkpoints"]
            if c["kind"] == "scripted"
        ]
        assert len(scripts) == 1 and scripts[0]["position"]["next_row"] == 360
        before = clean(call(client, "/api/session/records")["records"])
        call(client, "/api/session/seek", {"row": 20})
        call(client, "/api/session/comm-loss", {"active": True})
        last = call(client, "/api/session/seek", {"row": 55})["session"]
        assert last["rev"] == 1
        stale = call(client, "/api/session/records")["records"]
        assert stale[20]["kind"] == "lost" and before[20]["kind"] == "frame"
        control = call(client, "/api/session/control-log")["entries"]
        sigkill(child)
    return {
        "session": last,
        "checkpoints": {"manual": manual, "scripted": scripts[0]},
        "expected": before,
        "stale_rows": len(stale),
        "stale_control": len(control),
        "boot_id": initial["server"]["boot_id"],
    }


def socket_messages(client, query, *, minimum_rows=0, minimum_control=0):
    url = (
        str(client.base_url).replace("http:", "ws:").rstrip("/")
        + "/ws?"
        + urlencode(query)
    )
    messages, rows, control, status = [], 0, 0, False
    with connect(url, proxy=None, open_timeout=15) as socket:
        while not status or rows < minimum_rows or control < minimum_control:
            entry = json.loads(socket.recv(timeout=15))
            messages.append(entry)
            if entry["type"] == "records":
                rows += len(entry["records"])
            elif entry["type"] == "control":
                control += len(entry["entries"])
            elif entry["type"] == "status":
                status = True
    return messages


def healthy(backend, root, route, case):
    saved = case["session"]
    query = {
        "session": saved["session_id"],
        "rev": saved["rev"],
        "cursor": case["stale_rows"],
        "control": case["stale_control"],
    }
    results = {}
    with backend(root, requested=route) as (client, _):
        assert call(client, "/api/health")["boot_id"] != case["boot_id"]
        last = saved["rev"]
        for kind, checkpoint in case["checkpoints"].items():
            restore_path = f"/api/checkpoints/{checkpoint['checkpoint_id']}/restore"
            status = call(client, restore_path, {})
            assert status["revision_state"]["healthy"]
            session = status["session"]
            assert (
                session["session_id"] == saved["session_id"] and session["rev"] > last
            )
            last = session["rev"]
            verify_route(client, route)
            row = checkpoint["position"]["next_row"]
            assert session["head"] == row
            authoritative = clean(call(client, "/api/session/records")["records"])
            assert canonical(authoritative) == canonical(case["expected"][:row])
            log = call(client, "/api/session/control-log")["entries"]
            saved_log = (
                root / "checkpoints" / checkpoint["checkpoint_id"] / "control.jsonl"
            )
            prior = [json.loads(line) for line in saved_log.read_text().splitlines()]
            assert log[: len(prior)] == prior and log[-1]["type"] == "restored"
            messages = socket_messages(
                client, query, minimum_rows=row, minimum_control=len(log)
            )
            reset = [m for m in messages if m["type"] == "reset"]
            assert (
                len(reset) == 1
                and reset[0]["keep_until"] == reset[0]["control_keep_until"] == 0
            )
            records, control = [], []
            for message in messages:
                if message["type"] == "records":
                    assert message["start"] == len(records)
                    records.extend(clean(message["records"]))
                if message["type"] == "control":
                    control.extend(message["entries"])
            assert canonical(records) == canonical(authoritative) and control == log
            rejected = {}
            for endpoint, payload in TARGETED.items():
                response = client.post(
                    endpoint,
                    json={
                        **payload,
                        "session_id": saved["session_id"],
                        "rev": saved["rev"],
                    },
                )
                rejected[endpoint] = response.status_code
                assert response.status_code == 409, response.text
            assert call(client, "/api/session") == status
            assert (
                clean(call(client, "/api/session/records")["records"]) == authoritative
            )
            assert call(client, "/api/session/control-log")["entries"] == log
            results[kind] = {
                "restore_http": 200,
                "row": row,
                "revision": last,
                "ws_records": len(records),
                "ws_control_entries": len(control),
                "ws_reset_both_from_zero": True,
                "stale_actions": rejected,
            }
    return results


def unhealthy(backend, root, route, case, name, expected, browser, evidence_dir):
    before = snapshot(root)
    results = []
    boots = {case["boot_id"]}
    repetitions = 2 if name.startswith("missing") else 1
    for attempt in range(repetitions):
        with backend(root, requested=route) as (client, child):
            session = call(client, "/api/session")
            status = session["revision_state"]
            assert session["server"]["boot_id"] not in boots
            boots.add(session["server"]["boot_id"])
            assert (
                session["session"] is None
                and status["healthy"] is False
                and status["status"] == expected
            )
            assert call(client, "/api/system")["revision_state"] == status
            checkpoints = call(client, "/api/checkpoints")["checkpoints"]
            assert len(checkpoints) >= 2
            assert socket_messages(client, {})[-1]["revision_state"] == status
            checks = {
                **TARGETED,
                "/api/system/restart": {},
                "/api/session/start": {"scenario": "normal"},
                f"/api/checkpoints/{case['checkpoints']['manual']['checkpoint_id']}/restore": {},
            }
            rejected = {}
            for endpoint, payload in checks.items():
                response = client.post(endpoint, json=payload)
                assert (
                    response.status_code == 409
                    and response.json()["detail"] == status["reason"]
                )
                rejected[endpoint] = response.status_code
            screen = None
            if attempt == 0 and name != "missing_with_damaged_key":
                process = subprocess.run(
                    [
                        "node",
                        str(browser),
                        str(client.base_url).rstrip("/"),
                        expected,
                        status["reason"],
                        str(evidence_dir / f"{route}-{name}.png"),
                    ],
                    text=True,
                    capture_output=True,
                    timeout=60,
                    check=True,
                )
                screen = json.loads(process.stdout)
            after = snapshot(root)
            changes = {
                label: [before.get(label), after.get(label)]
                for label in sorted(before.keys() | after.keys())
                if before.get(label) != after.get(label)
            }
            assert all(not label.startswith("checkpoints/") for label in changes), (
                changes
            )
            results.append(
                {
                    "revision_state": status,
                    "session_absent": True,
                    "operations": sorted(rejected.values()),
                    "artifact_changes": changes,
                    "checkpoints_unchanged": True,
                    "seal_key_unchanged": KEY.as_posix() not in changes,
                    "counter_unchanged": REVISION.as_posix() not in changes,
                    "browser": screen,
                }
            )
            sigkill(child)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr2_operations", type=Path)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.pr2_operations.parent))
    spec = importlib.util.spec_from_file_location("pr2_operations", args.pr2_operations)
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    browser = Path(__file__).with_name("stop.cjs")
    with tempfile.TemporaryDirectory(prefix="control-stop-audit-") as tmp:
        work = Path(tmp)
        base = work / "base"
        case = prepare(legacy.backend, base, args.route)
        results = {
            "route": args.route,
            "fresh_first_revision": 0,
            "healthy": {},
            "unhealthy": {},
        }
        tests = {
            "missing": "MISSING",
            "missing_future_mtime": "MISSING",
            "corrupted": "CORRUPTED",
            "rolled_back": "ROLLED_BACK",
            "missing_with_damaged_key": "MISSING",
        }
        ready = work / "healthy"
        shutil.copytree(base, ready, copy_function=shutil.copy2)
        results["healthy"] = healthy(legacy.backend, ready, args.route, case)
        for name, expected in tests.items():
            root = work / name
            shutil.copytree(base, root, copy_function=shutil.copy2)
            if name.startswith("missing"):
                (root / REVISION).unlink()
            if name == "missing_future_mtime":
                key = root / KEY
                os.utime(
                    key, ns=(key.stat().st_atime_ns, time.time_ns() + 3_600_000_000_000)
                )
            elif name == "corrupted":
                (root / REVISION).write_text("{damaged")
            elif name == "rolled_back":
                with legacy.backend(root, requested=args.route) as (client, _):
                    checkpoint = case["checkpoints"]["manual"]["checkpoint_id"]
                    call(client, f"/api/checkpoints/{checkpoint}/restore", {})
                    newer = call(client, "/api/checkpoints", {})
                    assert newer["rev"] > 1
                (root / REVISION).write_text('{"last_rev": 1}')
            elif name == "missing_with_damaged_key":
                key = root / KEY
                key.write_bytes(key.read_bytes()[:16])
            results["unhealthy"][name] = unhealthy(
                legacy.backend,
                root,
                args.route,
                case,
                name,
                expected,
                browser,
                args.output.parent,
            )
    args.output.write_text(
        json.dumps(results, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
