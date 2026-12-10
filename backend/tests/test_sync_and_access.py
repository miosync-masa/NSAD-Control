"""M01 / M03 / M07: revisions, command targets, consistent status and the local-only boundary."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nsad_control.app import create_app
from nsad_control.runner import Runner, StaleTarget
from nsad_control.session import RevisionCounter, RevisionStateError, Session

from .conftest import canonical

BASE = "http://127.0.0.1:8765"


def _client(storage, peer="127.0.0.1"):
    return TestClient(create_app(storage), base_url=BASE, client=(peer, 50000))


def _ws(client, query="", headers=None):
    return client.websocket_connect(f"ws://127.0.0.1:8765/ws{query}", headers=headers or {})


# ------------------------------------------------------------------- M01
def test_repeated_restore_resynchronises_a_connected_client(storage):
    with _client(storage) as client:
        client.post("/api/session/start", json={"scenario": "normal"})
        client.post("/api/session/seek", json={"row": 300})
        identifier = client.post("/api/checkpoints").json()["checkpoint_id"]
        first = client.post(f"/api/checkpoints/{identifier}/restore").json()["session"]
        client.post("/api/session/play", json={"speed": 0})
        with _ws(client) as ws:
            assert ws.receive_json()["type"] == "hello"
            rows = []
            while len(rows) < 901:
                message = ws.receive_json()
                if message["type"] == "records":
                    rows.extend(message["records"])
            assert rows[-1]["kind"] == "end"
            second = client.post(f"/api/checkpoints/{identifier}/restore").json()["session"]
            assert second["session_id"] == first["session_id"] and second["rev"] > first["rev"]
            reset = None
            while True:
                message = ws.receive_json()
                if message["type"] == "reset":
                    reset = message
                    rows = rows[: message["keep_until"]]
                elif message["type"] == "records" and reset is not None:
                    assert message["start"] == len(rows)
                    rows.extend(message["records"])
                if reset is not None and len(rows) == second["head"]:
                    break
            assert reset["keep_until"] == 0 and reset["control_keep_until"] == 0
            assert reset["rev"] == second["rev"]
        server = client.get("/api/session/records").json()["records"]
        assert [canonical(r) for r in rows] == [canonical(r) for r in server]


def test_legacy_reconnect_with_a_superseded_revision_is_fully_resent(storage):
    with _client(storage) as client:
        client.post("/api/session/start", json={"scenario": "normal"})
        client.post("/api/session/seek", json={"row": 120})
        identifier = client.post("/api/checkpoints").json()["checkpoint_id"]
        old = client.post(f"/api/checkpoints/{identifier}/restore").json()["session"]
        client.post(f"/api/checkpoints/{identifier}/restore")
        with _ws(client, f"?session={old['session_id']}&rev={old['rev']}&cursor=120&control=5") as ws:
            ws.receive_json()
            message = ws.receive_json()
            assert message["type"] == "reset" and message["keep_until"] == 0
            assert message["control_keep_until"] == 0


def test_revisions_are_never_reissued_across_processes(storage):
    counter = RevisionCounter(storage)
    issued = [counter.next() for _ in range(3)]
    again = RevisionCounter(storage).next()
    assert issued == [0, 1, 2] and again == 3  # a fresh root starts at 0, as the MVP did
    rev_file = storage / "state" / "revision.json"
    rev_file.write_text("{broken", encoding="utf-8")
    broken_counter = RevisionCounter(storage)
    assert broken_counter.healthy is False
    assert broken_counter.describe()["status"] == "CORRUPTED"
    with pytest.raises(RevisionStateError):
        broken_counter.next()  # an untrusted record fails closed instead of synthesizing from time
    assert rev_file.read_text(encoding="utf-8") == "{broken"


# ------------------------------------------------------------------- M03
def test_command_target_is_fixed_inside_the_lock(storage, monkeypatch):
    async def scenario():
        runner = Runner(storage)
        await runner.start_session("normal")
        old = runner.session.session_id
        original = Session.start
        entered, release = threading.Event(), threading.Event()

        def held_start(scenario_id, directory):
            entered.set()
            assert release.wait(30)
            return original(scenario_id, directory)

        monkeypatch.setattr(Session, "start", held_start)
        start = asyncio.create_task(runner.start_session("unknown_tag_hold"))
        assert await asyncio.to_thread(entered.wait, 30)
        stale_save = asyncio.create_task(runner.save_checkpoint(expected=old))
        stale_play = asyncio.create_task(runner.play(None, expected=old))
        plain_save = asyncio.create_task(runner.save_checkpoint())
        await asyncio.sleep(0.05)
        release.set()
        await start
        new = runner.session.session_id
        with pytest.raises(StaleTarget):
            await stale_save
        with pytest.raises(StaleTarget):
            await stale_play
        manifest = await plain_save
        assert new != old and manifest["session_id"] == new  # never the replaced session
        assert runner.playing is False
        runner.executor.shutdown(wait=True)

    asyncio.run(scenario())


def test_status_never_shows_a_half_applied_seek(storage, monkeypatch):
    with _client(storage) as client, ThreadPoolExecutor(max_workers=1) as requests:
        client.post("/api/session/start", json={"scenario": "normal"}).raise_for_status()
        client.post("/api/session/seek", json={"row": 503}).raise_for_status()
        before = client.get("/api/session").raise_for_status().json()["session"]
        assert before["head"] == before["tallies"]["rows_delivered"] == 503

        session = client.app.state.runner.session
        original = session.seek
        midway, release = threading.Event(), threading.Event()

        def slow_seek(row):
            session.advance(5)  # the worker has already moved the head and nested tallies
            midway.set()
            assert release.wait(30)
            return original(row)

        monkeypatch.setattr(session, "seek", slow_seek)
        seek = requests.submit(client.post, "/api/session/seek", json={"row": 700})
        try:
            assert midway.wait(30)
            assert session.next_row == session.tallies["rows_delivered"] == 508
            assert session.tallies["core"]["status"] != before["tallies"]["core"]["status"]
            during = client.get("/api/session").raise_for_status().json()["session"]
            assert during == before
        finally:
            release.set()

        result = seek.result(timeout=30).raise_for_status().json()["session"]
        after = client.get("/api/session").raise_for_status().json()["session"]
        assert after == result
        assert after["head"] == after["tallies"]["rows_delivered"] == 700
        assert sum(after["tallies"]["core"]["status"].values()) == 700


def test_stale_session_commands_are_refused_over_http(storage):
    with _client(storage) as client:
        old = client.post("/api/session/start", json={"scenario": "normal"}).json()["session"]["session_id"]
        client.post("/api/session/start", json={"scenario": "load_switch"})
        for path, body in (("/api/session/play", {}), ("/api/session/pause", {}), ("/api/session/seek", {"row": 3}),
                           ("/api/session/speed", {"speed": 4}), ("/api/session/comm-loss", {"active": True}),
                           ("/api/checkpoints", {})):
            response = client.post(path, json=dict(body, session_id=old))
            assert response.status_code == 409, path
        assert client.get("/api/session").json()["session"]["head"] == 0



def test_stale_revision_commands_are_refused_and_change_nothing(storage):
    """M03 re-audit: the same session after a rewind; a command naming the old revision is refused."""
    with _client(storage) as client:
        sid = client.post("/api/session/start", json={"scenario": "normal"}).json()["session"]["session_id"]
        client.post("/api/session/seek", json={"row": 24, "session_id": sid})
        old_rev = client.get("/api/session").json()["session"]["rev"]
        client.post("/api/session/seek", json={"row": 12, "session_id": sid, "rev": old_rev})
        before = client.get("/api/session").json()
        saved_before = client.get("/api/checkpoints").json()
        assert before["session"]["rev"] != old_rev
        for path, body in (("/api/session/play", {}), ("/api/session/pause", {}), ("/api/session/seek", {"row": 3}),
                           ("/api/session/speed", {"speed": 32}), ("/api/session/comm-loss", {"active": True}),
                           ("/api/checkpoints", {})):
            response = client.post(path, json=dict(body, session_id=sid, rev=old_rev))
            assert response.status_code == 409, path
            assert "no longer current" in response.json()["detail"]
        after = client.get("/api/session").json()
        assert after["session"] == before["session"] and after["playback"] == before["playback"]
        assert client.get("/api/checkpoints").json() == saved_before  # nothing was saved either
        # The current revision is accepted.
        current = after["session"]["rev"]
        ok = client.post("/api/session/speed", json={"speed": 32, "session_id": sid, "rev": current})
        assert ok.status_code == 200 and ok.json()["playback"]["speed"] == 32


# ------------------------------------------------------------------- M07
def test_rest_and_ws_share_one_local_boundary(storage):
    with _client(storage) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health", headers={"Origin": BASE}).status_code == 200
        assert client.get("/api/health", headers={"Origin": "http://localhost:5173"}).status_code == 200
        for headers in ({"Origin": "http://audit.invalid"}, {"Origin": "null"},
                        {"Host": "attacker.example:8765"}, {"Host": "192.168.1.10:8765"}):
            assert client.get("/api/session", headers=headers).status_code == 403, headers
            assert client.post("/api/session/start", json={"scenario": "normal"},
                               headers=headers).status_code == 403
            assert client.options("/api/session/pause", headers={
                **headers, "Access-Control-Request-Method": "POST"}).status_code == 403
            with pytest.raises(WebSocketDisconnect) as refused, _ws(client, headers=headers):
                pass
            assert refused.value.code == 1008
        assert client.get("/api/session").json()["session"] is None  # nothing was started
        with _ws(client, headers={"Origin": BASE}) as ws:
            assert ws.receive_json()["type"] == "hello"


def test_remote_peer_is_refused_even_with_local_headers(storage):
    with _client(storage, peer="10.1.2.3") as client:
        assert client.get("/api/health").status_code == 403
        with pytest.raises(WebSocketDisconnect), _ws(client):
            pass


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.com"])
def test_cli_refuses_a_non_loopback_bind(host):
    done = subprocess.run([sys.executable, "-m", "nsad_control", "--host", host, "--port", "1"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 2 and "loopback" in done.stderr
