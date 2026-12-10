"""Probe publication barriers on real REST and WebSocket connections."""

import argparse
import json
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

import httpx
import uvicorn
from nsad_control.app import create_app
from websockets.sync.client import connect

SCENARIO = "checkpoint_restart"
BATCH_ROWS = 32
WAIT = 30


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


def api(client, path, body=None):
    response = client.get(path) if body is None else client.post(path, json=body)
    response.raise_for_status()
    return response.json()


@contextmanager
def serve(app):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{port}", timeout=WAIT, trust_env=False
        ) as client:
            for _ in range(200):
                if server.started:
                    break
                assert thread.is_alive(), "server stopped before startup"
                time.sleep(0.025)
            assert server.started
            yield app.state.runner, client, f"ws://127.0.0.1:{port}/ws"
    finally:
        server.should_exit = True
        thread.join(WAIT)
        listener.close()
        assert not thread.is_alive()


def route_check(client, mode):
    meta = api(client, "/api/session/meta")
    paths = {
        engine: details["execution_path"]
        for engine, details in meta["integrity"].items()
    }
    assert paths == {"core": mode, "phase2": mode}, paths
    return paths


def realtime_notification(event):
    return (
        event["type"] == "decision"
        and event["channel"] == "realtime"
        and event["emits_notification"]
    )


def find_row(client):
    api(client, "/api/session/start", {"scenario": SCENARIO})
    api(client, "/api/session/seek", {"row": 700})
    for record in api(client, "/api/session/records")["records"]:
        if 32 <= record["row"] < 650 and any(
            map(realtime_notification, record["events"])
        ):
            return int(record["row"])
    raise AssertionError("the synthetic input did not produce a realtime notification")


def notifications(session):
    return {
        engine: session["tallies"][engine]["notifications"]
        for engine in ("core", "phase2")
    }


def counts_match_trace(session, records):
    tally = session["tallies"]
    frames = [item for item in records if item["kind"] == "frame"]
    assert session["head"] == len(records)
    assert tally["rows_delivered"] == len(frames)
    assert tally["rows_lost"] == sum(item["kind"] == "lost" for item in records)
    for engine in ("core", "phase2"):
        status = {}
        for frame in frames:
            kind = frame[engine]["status"]
            status[kind] = status.get(kind, 0) + 1
        assert tally[engine]["status"] == status
        assert tally[engine]["notifications"] == sum(
            realtime_notification(event) and event["engine"] == engine
            for item in records
            for event in item["events"]
        )


def read_committed(ws, start, head):
    records = []
    other_heads = []
    while True:
        item = json.loads(ws.recv(timeout=WAIT))
        if item["type"] == "records":
            assert item["start"] == start + len(records)
            records.extend(item["records"])
        if item["type"] == "status":
            current = item["session"]
            other_heads.append(current["head"])
            if current["head"] == head:
                assert len(records) == head - start
                return current, records, other_heads


def exercise(runner, client, url, mode, event_row, operation):
    api(client, "/api/session/start", {"scenario": SCENARIO})
    actual = route_check(client, mode)
    start = event_row - 4
    head = start + (BATCH_ROWS if operation == "play_batch" else 12)
    before = api(client, "/api/session/seek", {"row": start})["session"]
    prefix = api(client, "/api/session/records")["records"]
    counts_match_trace(before, prefix)
    retained = runner.status()["session"]
    retained_wire = encode(retained)
    query = urlencode(
        {
            "session": before["session_id"],
            "rev": before["rev"],
            "cursor": start,
            "control": len(api(client, "/api/session/control-log")["entries"]),
        }
    )
    session = runner.session
    original_step = session._advance_one
    original_pause = runner.pause
    midway = threading.Event()
    resume = threading.Event()
    pause_entered = threading.Event()

    def gated_step():
        record = original_step()
        if record["row"] == event_row:
            midway.set()
            assert resume.wait(WAIT)
        return record

    async def observe_pause(*args, **kwargs):
        pause_entered.set()
        return await original_pause(*args, **kwargs)

    session._advance_one = gated_step
    if operation == "play_batch":
        runner.pause = observe_pause
    try:
        with ThreadPoolExecutor(max_workers=2) as requests:
            if operation == "play_batch":
                api(client, "/api/session/play", {"speed": 0})
                move = None
            else:
                move = requests.submit(api, client, "/api/session/seek", {"row": head})
            try:
                assert midway.wait(WAIT), (operation, "worker barrier did not run")
                live = session.describe()
                assert live["head"] == event_row + 1 and live["head"] < head
                assert notifications(live) != notifications(before)
                assert (
                    live["tallies"]["core"]["status"]
                    != before["tallies"]["core"]["status"]
                )
                before_release = {
                    "worker_head": live["head"],
                    "worker_notifications": notifications(live),
                    "rest_heads": [],
                    "rest_tallies_rows": [],
                    "rest_notifications": [],
                    "rest_session_unchanged": True,
                    "retained_session_unchanged": encode(retained) == retained_wire,
                }
                with connect(url + "?" + query, proxy=None, open_timeout=WAIT) as ws:
                    assert json.loads(ws.recv(timeout=WAIT))["type"] == "hello"
                    try:
                        pending = json.loads(ws.recv(timeout=0.2))
                    except TimeoutError:
                        pending = None
                    for _ in range(3):
                        observed = api(client, "/api/session")["session"]
                        before_release["rest_heads"].append(observed["head"])
                        before_release["rest_tallies_rows"].append(
                            observed["tallies"]["rows_delivered"]
                        )
                        before_release["rest_notifications"].append(
                            notifications(observed)
                        )
                        before_release["rest_session_unchanged"] &= observed == before
                    before_release["ws_message_while_locked"] = (
                        None if pending is None else pending["type"]
                    )
                    if operation == "play_batch":
                        move = requests.submit(api, client, "/api/session/pause", {})
                        assert pause_entered.wait(WAIT), "pause was not queued"
                    resume.set()
                    move_status = move.result(timeout=WAIT)["session"]
                    wire_status, suffix, published_heads = read_committed(
                        ws, start, head
                    )
            finally:
                resume.set()
    finally:
        session._advance_one = original_step
        if operation == "play_batch":
            runner.pause = original_pause

    rest = api(client, "/api/session")["session"]
    final_records = api(client, "/api/session/records")["records"]
    counts_match_trace(rest, final_records)
    assert notifications(rest) != notifications(before)
    assert rest == move_status == wire_status
    assert encode(final_records) == encode(prefix + suffix)
    assert rest["head"] == head
    after = {
        "head": head,
        "notifications": notifications(rest),
        "rest_and_websocket_session_equal": True,
        "rest_and_websocket_records_equal": True,
        "published_ws_heads": published_heads,
        "retained_session_unchanged": encode(retained) == retained_wire,
    }
    passed = (
        before_release["rest_session_unchanged"]
        and before_release["retained_session_unchanged"]
        and before_release["ws_message_while_locked"] is None
        and after["retained_session_unchanged"]
    )
    return {
        "execution_paths": actual,
        "initial_head": start,
        "initial_notifications": notifications(before),
        "during": before_release,
        "after": after,
        "pass": passed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    with (
        tempfile.TemporaryDirectory(prefix="control-concurrent-audit-") as path,
        serve(create_app(Path(path))) as (runner, client, url),
    ):
        row = find_row(client)
        results = {
            operation: exercise(runner, client, url, arguments.route, row, operation)
            for operation in ("forward_seek", "play_batch")
        }
    evidence = {
        "route": arguments.route,
        "first_notification_row_used": row,
        "cases": results,
    }
    arguments.output.write_text(json.dumps(evidence, allow_nan=False, indent=2) + "\n")
    return 0 if all(result["pass"] for result in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
