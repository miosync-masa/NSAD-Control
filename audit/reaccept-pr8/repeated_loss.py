"""Check two local restart recoveries with a preserved storage timestamp."""

import argparse
import importlib.util
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

VOLATILE_FIELDS = {"latency_ms", "returned_wall_utc"}
HOUR_NS = 60 * 60 * 1_000_000_000


def load_helper(path, name):
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stop(child):
    child.kill()
    assert child.wait(timeout=10) == -signal.SIGKILL


def storage_fault(root, future_mtime):
    (root / "state" / "revision.json").unlink()
    anchor = root / "state" / "checkpoint-seal.key"
    if future_mtime:
        now_ns = time.time_ns()
        desired_ns = now_ns + HOUR_NS
        os.utime(anchor, ns=(anchor.stat().st_atime_ns, desired_ns))
        assert anchor.stat().st_mtime_ns > now_ns
    return anchor.stat().st_mtime_ns // 1000


def observe(backend, protocol, root, route, *, future_mtime):
    with backend(root, requested=route) as (fresh, fresh_process):
        boot0 = protocol.read(fresh, "/api/health")["boot_id"]
        protocol.operate(fresh, "/api/session/start", scenario="normal")
        protocol.verify_route(fresh, route)
        protocol.operate(fresh, "/api/session/seek", row=20)
        checkpoint = protocol.operate(fresh, "/api/checkpoints")
        assert checkpoint["rev"] == 0 and checkpoint["position"]["next_row"] == 20
        stop(fresh_process)

    anchor_us = storage_fault(root, future_mtime)
    restore_path = f"/api/checkpoints/{checkpoint['checkpoint_id']}/restore"
    with backend(root, requested=route) as (writer, writer_process):
        boot1 = protocol.read(writer, "/api/health")["boot_id"]
        assert boot0 != boot1
        prior = protocol.operate(writer, restore_path)["session"]
        protocol.verify_route(writer, route)
        assert prior["head"] == 20
        protocol.operate(writer, "/api/session/comm-loss", active=True)
        protocol.operate(writer, "/api/session/seek", row=55)
        cached = protocol.timeline(writer)
        assert len(cached) == 55 and cached[20]["kind"] == "lost"
        resume_request = {
            "session": prior["session_id"],
            "rev": prior["rev"],
            "cursor": len(cached),
            "control": len(
                protocol.read(writer, "/api/session/control-log")["entries"]
            ),
        }
        stop(writer_process)

    assert storage_fault(root, False) == anchor_us
    with backend(root, requested=route) as (reader, _):
        boot2 = protocol.read(reader, "/api/health")["boot_id"]
        assert len({boot0, boot1, boot2}) == 3
        current = protocol.operate(reader, restore_path)["session"]
        protocol.verify_route(reader, route)
        assert current["head"] == 20 and current["session_id"] == prior["session_id"]
        protocol.operate(reader, "/api/session/seek", row=90)
        authoritative = protocol.timeline(reader)
        assert len(authoritative) == 90 and authoritative[20]["kind"] == "frame"
        messages = protocol.reconnect(reader, resume_request)
        resets = [message for message in messages if message["type"] == "reset"]
        keep = resets[0]["keep_until"] if resets else len(cached)
        rebuilt = cached[:keep]
        batches = [msg for msg in messages if msg["type"] == "records"]
        for batch in batches:
            assert batch["start"] == len(rebuilt)
            rebuilt.extend(
                {key: value for key, value in row.items() if key not in VOLATILE_FIELDS}
                for row in batch["records"]
            )
        assert len(rebuilt) == len(authoritative)
        differences = [
            i
            for i, (earlier, actual) in enumerate(
                zip(rebuilt, authoritative, strict=True)
            )
            if protocol.serial(earlier) != protocol.serial(actual)
        ]
        prior_speed = protocol.read(reader, "/api/session")["playback"]["speed"]
        stale = reader.post(
            "/api/session/speed",
            json={
                "session_id": prior["session_id"],
                "rev": prior["rev"],
                "speed": 32,
            },
        )
        result = {
            "route": route,
            "two_revision_file_losses": True,
            "future_mtime_fixture": future_mtime,
            "mtime_source": "state/checkpoint-seal.key",
            "anchor_mtime_us": anchor_us,
            "wallclock_us_after_second_restore": time.time_ns() // 1000,
            "checkpoint_revision": checkpoint["rev"],
            "revisions_after_first_and_second_loss": [prior["rev"], current["rev"]],
            "websocket_types": [message["type"] for message in messages],
            "websocket_keep_until": keep,
            "websocket_first_record_index": batches[0]["start"],
            "client_rows_mismatching_rest": differences,
            "first_mismatching_kind": (
                [rebuilt[differences[0]]["kind"], authoritative[differences[0]]["kind"]]
                if differences
                else None
            ),
            "stale_action_http": stale.status_code,
            "speed_before_and_after_stale_action": [
                prior_speed,
                protocol.read(reader, "/api/session")["playback"]["speed"],
            ],
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr2_operations", type=Path)
    parser.add_argument("pr9_revision_recovery", type=Path)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    legacy = load_helper(args.pr2_operations, "legacy_operations")
    protocol = load_helper(args.pr9_revision_recovery, "revision_protocol")
    with tempfile.TemporaryDirectory(prefix="nsad-repeated-loss-audit-") as directory:
        root = Path(directory)
        results = {
            label: observe(
                legacy.backend, protocol, root / label, args.route, future_mtime=future
            )
            for label, future in (("current_mtime", False), ("future_mtime", True))
        }
    args.output.write_text(json.dumps(results, allow_nan=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
