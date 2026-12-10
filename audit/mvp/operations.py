"""Independent REST/WS, process recovery, and defensive boundary audit."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import httpx
from oracle import canonical, strict_json
from websockets.sync.client import connect


def until(predicate, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise TimeoutError("audit predicate timed out")


def records(client):
    res = client.get("/api/export/records.jsonl")
    res.raise_for_status()
    return [strict_json(line) for line in res.text.splitlines()]


def stable(rows):
    return canonical(
        [
            {
                k: v
                for k, v in row.items()
                if k not in ("latency_ms", "returned_wall_utc")
            }
            for row in rows
        ]
    )


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    response.raise_for_status()
    return strict_json(response.text)


def command(client, path, **body):
    return request(client, "POST", path, json=body)


def head(client):
    return request(client, "GET", "/api/session")["session"]["head"]


def finished(client):
    return request(client, "GET", "/api/session")["session"]["finished"]


def subscribe(client, cursor=0, rev=-1, session=None, origin=None):
    query = f"?cursor={cursor}&rev={rev}"
    if session:
        query += f"&session={session}"
    url = str(client.base_url).replace("http:", "ws:").rstrip("/") + "/ws" + query
    return connect(
        url, origin=origin, proxy=None, open_timeout=15, max_size=20 * 1024 * 1024
    )


def drain(connection, start, stop):
    rows = []
    while start + len(rows) < stop:
        message = strict_json(connection.recv(timeout=35))
        if message["type"] == "records":
            assert message["start"] == start + len(rows)
            rows.extend(message["records"])
    return rows


@contextmanager
def backend(storage, *, hostname="127.0.0.1", requested="Standard"):
    with socket.socket() as listener:
        listener.bind((hostname, 0))
        port = listener.getsockname()[1]
    env = dict(
        os.environ,
        NSAD_CONTROL_STORAGE=str(storage),
        NSAD_GATE1_PATH=requested,
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    env.pop("NSAD_CONTROL_ALLOW_RESTART", None)
    process = subprocess.Popen(
        [sys.executable, "-m", "nsad_control", "--host", hostname, "--port", str(port)],
        env=env,
    )
    try:
        with httpx.Client(
            base_url=f"http://{hostname}:{port}", timeout=90, trust_env=False
        ) as client:

            def ready():
                if process.poll() is not None:
                    raise RuntimeError(f"backend exited {process.returncode}")
                try:
                    return client.get("/api/health").status_code == 200
                except httpx.TransportError:
                    return False

            until(ready)
            yield client, process
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


async def concurrent_start_and_save(storage):
    """Hold a genuine start in its worker to reproduce a legal request ordering."""
    from nsad_control.app import create_app
    from nsad_control.session import Session

    original = Session.start
    entered = Event()
    continue_start = Event()

    def wait_then_start(scenario, directory):
        entered.set()
        if not continue_start.wait(15):
            raise TimeoutError("missing release")
        return original(scenario, directory)

    app = create_app(storage)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://audit.local",
        ) as client,
    ):
        old = (
            await client.post("/api/session/start", json={"scenario": "normal"})
        ).json()["session"]["session_id"]
        with patch.object(Session, "start", side_effect=wait_then_start):
            start = asyncio.create_task(
                client.post("/api/session/start", json={"scenario": "unknown_tag_hold"})
            )
            assert await asyncio.to_thread(entered.wait, 10)
            save = asyncio.create_task(client.post("/api/checkpoints"))
            try:
                for _ in range(100):
                    if not save.done() and app.state.runner.lock.locked():
                        await asyncio.sleep(0.01)
                        break
            finally:
                continue_start.set()
            result, saved = await asyncio.gather(start, save)
        result.raise_for_status()
        saved.raise_for_status()
        new = result.json()["session"]["session_id"]
        manifest = saved.json()
        return {
            "before": old,
            "after": new,
            "saved_session": manifest["session_id"],
            "pending_save_used_current_session": manifest["session_id"] == new,
        }


def exercise(directory, route):
    results = {}
    with backend(directory, requested=route) as (client, process):
        health = request(client, "GET", "/api/health")
        results["mode"] = {
            k: health[k] for k in ("mode", "control_outputs", "restart_allowed")
        }
        result = command(client, "/api/session/start", scenario="full_tour")["session"]
        assert (
            request(client, "GET", "/api/session/meta")["integrity"]["phase2"][
                "execution_path"
            ]
            == route
        )
        with subscribe(client) as first:
            command(client, "/api/session/play", speed=64)
            until(lambda: head(client) >= 32)
            command(client, "/api/session/pause")
            position = head(client)
            time.sleep(0.35)
            assert head(client) == position and position < result["rows"]
            before = records(client)
            assert all(record["kind"] != "end" for record in before)
            left = drain(first, 0, position)
            assert left == before
        results["pause"] = {"stable_head": position, "flush_before_end": False}
        command(client, "/api/session/speed", speed=0)
        with (
            subscribe(
                client, cursor=position, rev=0, session=result["session_id"]
            ) as resumed,
            subscribe(client) as second,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            full = pool.submit(drain, second, 0, result["rows"] + 1)
            suffix = pool.submit(drain, resumed, position, result["rows"] + 1)
            command(client, "/api/session/play")
            fresh = full.result(timeout=90)
            caught_up = suffix.result(timeout=90)
        continuous = records(client)
        assert fresh == continuous == left + caught_up
        assert [row["row"] for row in continuous] == list(range(result["rows"] + 1))
        assert [row["row"] for row in continuous if row["kind"] == "end"] == [
            result["rows"]
        ]
        results["parallel_ws_reconnect"] = {
            "rows": len(continuous),
            "first_cursor": position,
            "complete_and_ordered": True,
        }
        command(client, "/api/session/start", scenario="full_tour")
        command(client, "/api/session/play", speed=0)
        until(lambda: finished(client))
        assert stable(continuous) == stable(records(client))
        results["speed"] = {
            "mixed_64_pause_MAX_vs_MAX": True,
            "compared_rows": len(continuous),
        }

        seek = command(client, "/api/session/seek", row=950)
        assert seek["session"]["head"] == 950 and not seek["session"]["finished"]
        before_save = records(client)
        assert stable(before_save) == stable(continuous[:950])
        results["backward_seek"] = seek["seek"]
        saved = command(client, "/api/checkpoints")
        assert (
            saved["position"]["next_row"] == 950
            and saved["position"]["last_frame_id"] == continuous[929]["frame_id"]
        )
        identifier = saved["checkpoint_id"]
        process.kill()
        assert process.wait(timeout=10) == -9
        original_pid = health["pid"]

    with backend(directory, requested=route) as (client, _):
        health = request(client, "GET", "/api/health")
        assert health["pid"] != original_pid
        assert request(client, "GET", "/api/session")["session"] is None
        restored = command(client, f"/api/checkpoints/{identifier}/restore")["session"]
        assert restored["head"] == 950 and restored["epoch_id"] == 0
        assert all(restored["restored_from"]["identity_match"].values())
        assert restored["restored_from"]["phase2_ledger_bit_identical"]
        assert restored["restored_from"]["wheel_sha256_match"]
        assert stable(records(client)) == stable(continuous[:950])
        command(client, "/api/session/play", speed=0)
        until(lambda: finished(client))
        assert stable(records(client)) == stable(continuous)
        results["cold_restart_during_outage"] = {
            "save_position": saved["position"],
            "identities_equal": True,
            "all_rows_equal_except_wall_and_latency": len(continuous),
            "epochs": [0],
        }

        # The repeated restore is a normal UI operation. Keep the live client caught
        # up at the prior finite end, then restore exactly the same saved position.
        with subscribe(
            client,
            cursor=len(continuous),
            rev=restored["rev"],
            session=restored["session_id"],
        ) as ws:
            while strict_json(ws.recv(timeout=10))["type"] != "status":
                pass
            second_restore = command(client, f"/api/checkpoints/{identifier}/restore")[
                "session"
            ]
            messages = []
            while True:
                msg = strict_json(ws.recv(timeout=10))
                messages.append(msg["type"])
                if (
                    msg["type"] == "status"
                    and msg["session"]["head"] == saved["position"]["next_row"]
                ):
                    break
        results["repeat_restore_cursor"] = {
            "before_head": len(continuous),
            "after_head": second_restore["head"],
            "before_rev": restored["rev"],
            "after_rev": second_restore["rev"],
            "messages": messages,
            "reset_received": "reset" in messages,
        }

        checkpoint = directory / "checkpoints" / identifier
        path = checkpoint / "manifest.json"
        encoded_manifest = path.read_text()
        files = saved["files"]
        corrupt = checkpoint / "rates.pkl"
        original = corrupt.read_bytes()
        route_restore = f"/api/checkpoints/{identifier}/restore"
        try:
            corrupt.write_bytes(original + b"\n")
            corrupted_payload = client.post(route_restore).status_code
        finally:
            corrupt.write_bytes(original)
        bogus = client.post(
            "/api/checkpoints/nonexistent-audit-record/restore"
        ).status_code
        # A legitimate payload with incomplete metadata must fail validation as
        # well. No untrusted pickle or filesystem target is supplied.
        try:
            reduced = dict(
                saved, files={k: v for k, v in files.items() if k != "timeline.jsonl"}
            )
            path.write_text(json.dumps(reduced))
            incomplete_file_list = client.post(route_restore).status_code
            path.write_text(
                json.dumps(dict(saved, nsad=dict(saved["nsad"], wheel_sha256="0" * 64)))
            )
            incorrect_wheel_declaration = client.post(route_restore)
        finally:
            path.write_text(encoded_manifest)
        results["checkpoint_validation"] = {
            "damaged_hashed_file_http": corrupted_payload,
            "absent_checkpoint_http": bogus,
            "missing_timeline_hash_http": incomplete_file_list,
            "wrong_wheel_hash_http": incorrect_wheel_declaration.status_code,
            "wrong_wheel_hash_report_flag": (
                incorrect_wheel_declaration.json()["session"]["restored_from"][
                    "wheel_sha256_match"
                ]
                if incorrect_wheel_declaration.is_success
                else None
            ),
        }

        # Simulate an inconsistent backup assembled from two genuine saves of
        # the same stream. Each member still has its original, valid file hash.
        command(client, "/api/session/start", scenario="normal")
        command(client, "/api/session/seek", row=100)
        first_save = command(client, "/api/checkpoints")
        command(client, "/api/session/seek", row=110)
        second_save = command(client, "/api/checkpoints")
        command(client, "/api/session/seek", row=111)
        expected = records(client)[110]
        first_dir = directory / "checkpoints" / first_save["checkpoint_id"]
        second_dir = directory / "checkpoints" / second_save["checkpoint_id"]
        old_file = second_dir / "rates.pkl"
        old_data = old_file.read_bytes()
        old_manifest = (second_dir / "manifest.json").read_text()
        try:
            old_file.write_bytes((first_dir / "rates.pkl").read_bytes())
            mixed = dict(
                second_save,
                files=dict(
                    second_save["files"],
                    **{"rates.pkl": first_save["files"]["rates.pkl"]},
                ),
            )
            (second_dir / "manifest.json").write_text(json.dumps(mixed))
            loaded = client.post(
                f"/api/checkpoints/{second_save['checkpoint_id']}/restore"
            )
            if loaded.is_success:
                command(client, "/api/session/seek", row=111)
                actual = records(client)[110]
                results["mixed_checkpoint"] = {
                    "source_rows": [100, 110],
                    "restore_http": loaded.status_code,
                    "next_row": actual["row"],
                    "expected": expected["phase2"]["status"],
                    "actual": actual["phase2"]["status"],
                    "same_observation": stable([expected]) == stable([actual]),
                    "expected_rates_observable": expected["preprocessor"]["observable"],
                    "actual_rates_observable": actual["preprocessor"]["observable"],
                    "engine_identity_verification": loaded.json()["session"][
                        "restored_from"
                    ]["identity_match"],
                }
            else:
                results["mixed_checkpoint"] = {"restore_http": loaded.status_code}
        finally:
            old_file.write_bytes(old_data)
            (second_dir / "manifest.json").write_text(old_manifest)

        # A legitimate read with a different Origin establishes whether the server
        # has an Origin check. Use only the disposable audit server.
        with subscribe(client, origin="http://audit.invalid") as ws:
            hello = strict_json(ws.recv(timeout=10))
        preflight = client.options(
            "/api/session/pause",
            headers={
                "Origin": "http://audit.invalid",
                "Access-Control-Request-Method": "POST",
            },
        )
        authless_rest = client.get("/api/session")
        results["access_boundary"] = {
            "unauthenticated_read_http": authless_rest.status_code,
            "unlisted_origin_preflight_http": preflight.status_code,
            "unlisted_origin_ws_message": hello["type"],
        }

    # 127.0.0.2 is physically isolated to the audit host. It takes the same
    # CLI bind-name branch as any address outside the three permitted defaults.
    with backend(
        directory / "isolated-bind", hostname="127.0.0.2", requested=route
    ) as (client, _):
        verified = request(client, "GET", "/api/health")["restart_allowed"]
        results["non_default_bind_restart"] = {
            "bind": "127.0.0.2",
            "restart_allowed": verified,
            "restart_http": client.post("/api/system/restart").status_code,
        }
    results["concurrent_start_save"] = asyncio.run(
        concurrent_start_and_save(directory / "concurrency")
    )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--route", choices=["Standard", "Optimized"], default="Standard"
    )
    options = parser.parse_args()
    with TemporaryDirectory(prefix="control-independent-") as tmp:
        evidence = exercise(Path(tmp), options.route)
    options.output.write_text(json.dumps(evidence, indent=2) + "\n")
    print(json.dumps(evidence, indent=2))
