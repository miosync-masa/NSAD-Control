"""Exercise the PR #3 checkpoint and command contracts with genuine demo states."""

import argparse
import asyncio
import copy
import hashlib
import importlib.metadata
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event

import httpx
from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect


def response(client, route, **body):
    return client.post(route, json=body)


def post(client, route, **body):
    return response(client, route, **body).raise_for_status().json()


def read(client, route):
    return client.get(route).raise_for_status().json()


def state(client):
    # Use a fresh connection: an unhandled 500 may close the preceding one.
    with httpx.Client(
        base_url=client.base_url, timeout=30, trust_env=False
    ) as snapshot:
        info = read(snapshot, "/api/session")
        return {
            "session": info["session"],
            "playback": info["playback"],
            "records": read(snapshot, "/api/session/records")["records"],
            "control": read(snapshot, "/api/session/control-log")["entries"],
        }


def save(client, row):
    post(client, "/api/session/seek", row=row)
    return post(client, "/api/checkpoints")


def restore_route(saved):
    return f"/api/checkpoints/{saved['checkpoint_id']}/restore"


def result_of(reply):
    return {"http": reply.status_code, "detail": reply.json().get("detail")}


def replace_member(storage, target, incoming, file):
    destination = storage / "checkpoints" / target["checkpoint_id"]
    source = storage / "checkpoints" / incoming["checkpoint_id"]
    original = (destination / file).read_bytes()
    candidate = (source / file).read_bytes()
    (destination / file).write_bytes(candidate)
    updated = copy.deepcopy(target)
    updated["files"][file] = incoming["files"][file]
    assert hashlib.sha256(candidate).hexdigest() == updated["files"][file]["sha256"]
    (destination / "manifest.json").write_text(json.dumps(updated))
    return original


def audit_members(client, storage):
    # Equal-position, same-tag prefixes: metadata counters can coincide while
    # two genuinely saved dynamic observation histories differ.
    post(client, "/api/session/start", scenario="normal")
    before = save(client, 100)
    base = save(client, 110)
    post(client, "/api/session/seek", row=114)
    expected = read(client, "/api/session/records")["records"][110:114]
    post(client, "/api/session/start", scenario="structural_deviation")
    foreign = save(client, 110)
    assert foreign["stream"]["stream_digest"] != base["stream"]["stream_digest"]
    target = storage / "checkpoints" / base["checkpoint_id"]
    manifest_path = target / "manifest.json"
    baseline_manifest = manifest_path.read_bytes()
    findings = {}
    for label, incoming, filename in (
        ("earlier_rates", before, "rates.pkl"),
        ("earlier_core", before, "core.ckpt"),
        ("earlier_phase2", before, "phase2.ckpt"),
        ("earlier_clock", before, "adapter.json"),
        ("other_stream_rates", foreign, "rates.pkl"),
        ("other_stream_core", foreign, "core.ckpt"),
        ("other_stream_phase2", foreign, "phase2.ckpt"),
        ("other_stream_timeline", foreign, "timeline.jsonl"),
    ):
        initial = state(client)
        original = replace_member(storage, base, incoming, filename)
        try:
            loaded = response(client, restore_route(base))
            evidence = result_of(loaded)
            if loaded.is_success:
                saved = state(client)
                evidence["accepted_session"] = saved["session"]["session_id"]
                if filename == "timeline.jsonl":
                    evidence["restored_first_input_from_other_stream"] = saved[
                        "records"
                    ][1]["raw"]
                    with (target / filename).open() as source:
                        evidence["matches_foreign_timeline_first_input"] = (
                            json.loads(source.readlines()[1])["raw"]
                            == saved["records"][1]["raw"]
                        )
                else:
                    post(client, "/api/session/seek", row=114)
                    current = read(client, "/api/session/records")["records"][110:114]
                    evidence["next_rows"] = [
                        {
                            "row": left["row"],
                            "expected_core_score": left["core"]["gate1"]["score"],
                            "restored_core_score": right["core"]["gate1"]["score"],
                            "expected_core_ledger": left["core"]["ledger"],
                            "restored_core_ledger": right["core"]["ledger"],
                            "expected_stage1_ratio": left["core"]["gate2"][
                                "stage1_ratio"
                            ],
                            "restored_stage1_ratio": right["core"]["gate2"][
                                "stage1_ratio"
                            ],
                            "core_equal": left["core"] == right["core"],
                            "phase2_equal": left["phase2"] == right["phase2"],
                        }
                        for left, right in zip(expected, current, strict=True)
                    ]
                post(client, restore_route(foreign))
            else:
                evidence["running_state_unchanged"] = state(client) == initial
            findings[label] = evidence
        finally:
            (target / filename).write_bytes(original)
            manifest_path.write_bytes(baseline_manifest)

    options = {}
    for label in (
        "missing_timeline_digest",
        "wrong_wheel",
        "wrong_source",
        "wrong_engine_payload_digest",
        "missing_member",
        "malformed_member_entry",
    ):
        initial = state(client)
        altered = copy.deepcopy(base)
        path = target / "rates.pkl"
        payload = path.read_bytes()
        if label == "missing_timeline_digest":
            del altered["files"]["timeline.jsonl"]
        elif label == "wrong_wheel":
            altered["nsad"]["wheel_sha256"] = "0" * 64
        elif label == "wrong_source":
            altered["nsad"]["source_commit"] = "0" * 40
        elif label == "wrong_engine_payload_digest":
            altered["files"]["core.ckpt"]["nsad_payload_sha256"] = "0" * 64
        elif label == "missing_member":
            path.unlink()
        else:
            altered["files"]["rates.pkl"] = None
        try:
            manifest_path.write_text(json.dumps(altered))
            reply = response(client, restore_route(base))
            options[label] = {
                "http": reply.status_code,
                "running_state_unchanged": state(client) == initial,
            }
        finally:
            path.write_bytes(payload)
            manifest_path.write_bytes(baseline_manifest)
        if reply.is_success:
            post(client, restore_route(foreign))
    return {"mixes": findings, "manifest": options}


def ws(client, **query):
    url = str(client.base_url).replace("http:", "ws:").rstrip("/") + "/ws"
    args = {k: query.pop(k) for k in ("origin", "additional_headers") if k in query}
    if query:
        url += "?" + str(httpx.QueryParams(query))
    return connect(url, proxy=None, open_timeout=12, max_size=20 * 1024 * 1024, **args)


def receive_until(connection, *, head, revision, promised_records=0):
    messages = []
    seen_status = False
    rows = 0
    while not seen_status or rows < promised_records:
        data = json.loads(connection.recv(timeout=12))
        messages.append(data)
        if data["type"] == "records":
            rows += len(data["records"])
        if data["type"] == "status" and data["session"] is not None:
            status = data["session"]
            if status["head"] == head and status["rev"] == revision:
                seen_status = True
    return messages


def verify_reset(client, stream, snapshot, head):
    messages = receive_until(
        stream, head=head, revision=snapshot["rev"], promised_records=head
    )
    reset = next(message for message in messages if message["type"] == "reset")
    replay = [
        item
        for message in messages
        if message["type"] == "records"
        for item in message["records"]
    ]
    control = [
        item
        for message in messages
        if message["type"] == "control"
        for item in message["entries"]
    ]
    assert reset["keep_until"] == reset["control_keep_until"] == 0
    assert replay == read(client, "/api/session/records")["records"]
    assert control == read(client, "/api/session/control-log")["entries"]
    return {
        "rows_from_zero": len(replay),
        "control_entries_from_zero": len(control),
        "revision": snapshot["rev"],
        "types": [m["type"] for m in messages],
    }


def genuine_positions(client):
    post(client, "/api/session/start", scenario="full_tour")
    snapshots = [save(client, row) for row in (640, 950, 970, 971)]
    post(client, "/api/session/seek", row=1002)
    expected = normalised(read(client, "/api/session/records")["records"])
    results = {}
    for saved in snapshots:
        reply = response(client, restore_route(saved))
        row = saved["position"]["next_row"]
        result = result_of(reply)
        if reply.is_success:
            post(client, "/api/session/seek", row=1002)
            result["tail_equal"] = (
                normalised(read(client, "/api/session/records")["records"]) == expected
            )
        results[str(row)] = result
    return results


def normalised(rows):
    return [
        {k: v for k, v in row.items() if k not in ("returned_wall_utc", "latency_ms")}
        for row in rows
    ]


def revisions(backend, storage, route):
    with backend(storage, requested=route) as (client, process):
        session = post(client, "/api/session/start", scenario="full_tour")["session"]
        origin = save(client, 950)  # Inside the scripted outage.
        post(client, "/api/session/seek", row=1002)
        old = state(client)
        with ws(
            client,
            session=session["session_id"],
            rev=session["rev"],
            cursor=1002,
            control=len(old["control"]),
        ) as stream:
            receive_until(stream, head=1002, revision=session["rev"])
            first = post(client, restore_route(origin))["session"]
            step1 = verify_reset(client, stream, first, 950)
            post(client, "/api/session/seek", row=1002)
            receive_until(stream, head=1002, revision=first["rev"])
            second = post(client, restore_route(origin))["session"]
            step2 = verify_reset(client, stream, second, 950)
        post(client, "/api/session/seek", row=1002)
        assert read(client, "/api/session/records")["records"][949]["kind"] == "lost"
        straight = state(client)
        boot = read(client, "/api/health")["boot_id"]
        process.kill()
        assert process.wait(timeout=12) == -signal.SIGKILL

    with backend(storage, requested=route) as (client, _):
        assert read(client, "/api/health")["boot_id"] != boot
        third = post(client, restore_route(origin))["session"]
        with ws(
            client,
            session=session["session_id"],
            rev=second["rev"],
            cursor=1002,
            control=len(straight["control"]),
        ) as stream:
            step3 = verify_reset(client, stream, third, 950)
        post(client, "/api/session/seek", row=1002)
        now = state(client)
        assert [
            {
                k: v
                for k, v in row.items()
                if k not in ("latency_ms", "returned_wall_utc")
            }
            for row in straight["records"]
        ] == [
            {
                k: v
                for k, v in row.items()
                if k not in ("latency_ms", "returned_wall_utc")
            }
            for row in now["records"]
        ]
    assert session["rev"] < first["rev"] < second["rev"] < third["rev"]
    return {
        "initial_revision": session["rev"],
        "rescans": [step1, step2, step3],
        "outage_tail_equal": True,
    }


async def competing_commands(storage):
    from unittest.mock import patch

    from nsad_control.app import create_app
    from nsad_control.session import Session

    original = Session.start
    entered = Event()
    release = Event()
    app = create_app(storage)

    def delayed(scenario, root):
        entered.set()
        if not release.wait(12):
            raise TimeoutError("test schedule")
        return original(scenario, root)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 58823)),
            base_url="http://127.0.0.1:8765",
        ) as client,
    ):
        old = (
            await client.post("/api/session/start", json={"scenario": "normal"})
        ).json()["session"]
        with patch.object(Session, "start", side_effect=delayed):
            starting = asyncio.create_task(
                client.post("/api/session/start", json={"scenario": "full_tour"})
            )
            assert await asyncio.to_thread(entered.wait, 10)
            generic = asyncio.create_task(client.post("/api/checkpoints"))
            stale = asyncio.create_task(
                client.post("/api/checkpoints", json={"session_id": old["session_id"]})
            )
            try:
                await asyncio.sleep(0.03)
                during = (await client.get("/api/session")).json()["session"]
            finally:
                release.set()
            start, saved, old_request = await asyncio.gather(starting, generic, stale)
        new = start.raise_for_status().json()["session"]
        return {
            "start_published_atomically": during["session_id"] == old["session_id"],
            "untargeted_save_uses_new_session": saved.raise_for_status().json()[
                "session_id"
            ]
            == new["session_id"],
            "stale_id_http": old_request.status_code,
        }


def stale_revision(client):
    started = post(client, "/api/session/start", scenario="normal")["session"]
    post(client, "/api/session/seek", row=24, session_id=started["session_id"])
    rewind = post(
        client, "/api/session/seek", row=12, session_id=started["session_id"]
    )["session"]
    assert (
        rewind["session_id"] == started["session_id"] and rewind["rev"] > started["rev"]
    )
    prior = read(client, "/api/session")["playback"]["speed"]
    stale = response(
        client,
        "/api/session/speed",
        speed=32,
        session_id=started["session_id"],
        rev=started["rev"],
    )
    current = read(client, "/api/session")["playback"]["speed"]
    return {
        "old_revision": started["rev"],
        "active_revision": rewind["rev"],
        "http": stale.status_code,
        "speed_before": prior,
        "speed_after": current,
    }


def access(client):
    own_origin = str(client.base_url).rstrip("/")
    headers = (
        {"Origin": "http://qa.invalid"},
        {"Host": "qa.invalid"},
        {"Origin": own_origin},
    )
    http = [client.get("/api/health", headers=entry).status_code for entry in headers]
    websocket = []
    for origin in ("http://qa.invalid", own_origin):
        try:
            with ws(client, origin=origin) as socket:
                assert json.loads(socket.recv(timeout=10))["type"] == "hello"
                websocket.append(101)
        except InvalidStatus as refused:
            websocket.append(refused.response.status_code)
    return {
        "labels": ["foreign_origin", "nonlocal_host", "same_origin"],
        "http": http,
        "ws_labels": ["foreign_origin", "same_origin"],
        "ws": websocket,
    }


def interrupt_child(storage, marker):
    from nsad_control import checkpoints
    from nsad_control.session import Session

    session = Session.start("normal", storage)
    session.advance(30)
    fsync = checkpoints._fsync_file

    def after_first_member(path):
        fsync(path)
        marker.write_text(path.parent.name)
        signal.pause()

    checkpoints._fsync_file = after_first_member
    session.save_checkpoint()


def interruption(backend, storage, marker, until):
    child = subprocess.Popen(
        [sys.executable, __file__, "--interrupt-child", str(storage), str(marker)]
    )
    try:
        until(lambda: marker.exists(), seconds=40)
        name = marker.read_text()
        parents = list((storage / "checkpoints").iterdir())
        assert [p.name for p in parents] == [name] and name.startswith(".")
        files = sorted(p.name for p in parents[0].iterdir())
    finally:
        child.kill()
        assert child.wait(timeout=12) == -signal.SIGKILL
    left_by_kill = (storage / "checkpoints" / name).exists()
    with backend(storage) as (client, _):
        public_checkpoints = read(client, "/api/checkpoints")["checkpoints"]
        reply = response(client, f"/api/checkpoints/{name}/restore")
    return {
        "stage_members_at_kill": files,
        "staging_left_by_kill": left_by_kill,
        "removed_on_boot": not (storage / "checkpoints" / name).exists(),
        "public_list": public_checkpoints,
        "restore_http": reply.status_code,
    }


def live_refusal(backend, storage):
    with backend(storage) as (client, _):
        post(client, "/api/session/start", scenario="normal")
        saved = save(client, 70)
        checkpoint = storage / "checkpoints" / saved["checkpoint_id"]
        (checkpoint / "rates.pkl").unlink()
        post(client, "/api/session/play", speed=1)
        before = state(client)
        rejected = response(client, restore_route(saved))
        after = state(client)
        assert rejected.status_code == 400
        assert after["session"]["session_id"] == before["session"]["session_id"]
        assert after["session"]["rev"] == before["session"]["rev"]
        assert before["playback"]["playing"] and after["playback"]["playing"]
        assert before["playback"]["speed"] == after["playback"]["speed"]
        assert after["records"][: len(before["records"])] == before["records"]
        assert after["control"] == before["control"]
        return {
            "restore_http": rejected.status_code,
            "same_active_session_and_revision": True,
            "playback_unchanged": True,
            "timeline_prefix_and_control_unchanged": True,
        }


def runtime_provenance(backend, storage):
    """Use only the dedicated disposable venv. Restore its receipt on exit."""
    dist = importlib.metadata.distribution("lambda3-detector")
    receipt = next(
        entry.locate() for entry in dist.files if entry.name == "direct_url.json"
    )
    original = receipt.read_bytes()
    with backend(storage) as (client, _):
        post(client, "/api/session/start", scenario="normal")
        validated = save(client, 30)
        initial = state(client)
        try:
            modified = json.loads(original)
            modified["archive_info"] = {
                "hashes": {"sha256": "0" * 64},
                "hash": "sha256=" + "0" * 64,
            }
            receipt.write_text(json.dumps(modified))
            start = response(client, "/api/session/start", scenario="full_tour")
            restore = response(client, restore_route(validated))
            return {
                "start": result_of(start),
                "restore": result_of(restore),
                "running_state_unchanged": state(client) == initial,
            }
        finally:
            receipt.write_bytes(original)


if __name__ == "__main__":
    if sys.argv[1] == "--interrupt-child":
        interrupt_child(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("pr2_harness", type=Path)
        parser.add_argument("output", type=Path)
        parser.add_argument(
            "--route", choices=("Standard", "Optimized"), default="Standard"
        )
        parser.add_argument("--disposable-provenance", action="store_true")
        parser.add_argument("--live-only", action="store_true")
        args = parser.parse_args()
        # Import only lifecycle helpers from the unchanged PR #2 harness.
        sys.path.append(str(args.pr2_harness.resolve()))
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "pr2_operations", args.pr2_harness / "operations.py"
        )
        legacy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(legacy)
        with tempfile.TemporaryDirectory(prefix="control-reaudit-") as temp:
            root = Path(temp)
            if args.disposable_provenance:
                assert os.environ.get("QA_DISPOSABLE_INSTALL") == "1"
                evidence = runtime_provenance(legacy.backend, root)
            elif args.live_only:
                evidence = live_refusal(legacy.backend, root)
            else:
                with legacy.backend(root / "members", requested=args.route) as (
                    client,
                    _,
                ):
                    evidence = {
                        "members": audit_members(client, root / "members"),
                        "revision_target": stale_revision(client),
                        "access": access(client),
                        "genuine_positions": genuine_positions(client),
                    }
                print(json.dumps(evidence, indent=2, ensure_ascii=False), flush=True)
                evidence["revisions"] = revisions(
                    legacy.backend, root / "revisions", args.route
                )
                evidence["concurrency"] = asyncio.run(
                    competing_commands(root / "concurrent")
                )
                evidence["interruption"] = interruption(
                    legacy.backend, root / "interrupted", root / "marker", legacy.until
                )
        args.output.write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n"
        )
        print(json.dumps(evidence, indent=2, ensure_ascii=False))
