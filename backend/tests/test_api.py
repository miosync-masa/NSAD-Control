"""REST and WebSocket connection tests against the in-process app."""
import pytest
from fastapi.testclient import TestClient

from nsad_control.app import create_app

from .conftest import canonical


@pytest.fixture()
def client(storage):
    # The app serves this machine only: present a loopback peer and Host like a local browser.
    with TestClient(create_app(storage), base_url="http://127.0.0.1:8765",
                    client=("127.0.0.1", 50000)) as test_client:
        connect = test_client.websocket_connect
        test_client.websocket_connect = lambda url, **kw: connect("ws://127.0.0.1:8765" + url, **kw)
        yield test_client


def _drain(ws, until_rows: int) -> tuple[list[dict], list[str]]:
    records, types = [], []
    while len(records) < until_rows:
        message = ws.receive_json()
        types.append(message["type"])
        if message["type"] == "records":
            assert message["start"] == len(records) or not records
            records.extend(message["records"])
    return records, types


def test_health_reports_shadow_mode(client):
    body = client.get("/api/health").json()
    assert body["mode"] == "DEMO_SHADOW" and body["control_outputs"] == "none"


def test_controls_require_a_session(client):
    assert client.post("/api/session/play", json={}).status_code == 409
    assert client.post("/api/session/start", json={"scenario": "nope"}).status_code == 404


def test_websocket_reconnect_resumes_without_duplicates(client):
    client.post("/api/session/start", json={"scenario": "normal"})
    client.post("/api/session/play", json={"speed": 0})
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        first, _ = _drain(ws, 100)
    session_id = client.get("/api/session").json()["session"]["session_id"]
    cursor = len(first)
    with client.websocket_connect(f"/ws?session={session_id}&rev=0&cursor={cursor}") as ws:
        ws.receive_json()
        rest = []
        while True:
            message = ws.receive_json()
            if message["type"] == "records":
                assert message["start"] == cursor + len(rest)
                rest.extend(message["records"])
            if rest and rest[-1]["kind"] == "end":
                break
    rows = [r["row"] for r in first + rest]
    assert rows == list(range(len(rows))) and len(rows) == 901
    server = client.get("/api/session/records").json()["records"]
    assert [canonical(r) for r in server] == [canonical(r) for r in first + rest]


def test_seek_sends_reset_and_keeps_order(client):
    client.post("/api/session/start", json={"scenario": "normal"})
    client.post("/api/session/play", json={"speed": 0})
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        _drain(ws, 901)
    seek = client.post("/api/session/seek", json={"row": 250}).json()["seek"]
    assert seek["method"] == "checkpoint_restore_and_recompute" and seek["to"] == 250
    session_id = client.get("/api/session").json()["session"]["session_id"]
    with client.websocket_connect(f"/ws?session={session_id}&rev=0&cursor=901") as ws:
        ws.receive_json()
        while True:
            message = ws.receive_json()
            if message["type"] == "reset":
                # recomputed rows are re-delivered from the restored base
                assert message["keep_until"] == seek["restored_row"] == 200 and message["rev"] == 1
                break


def test_exports_are_strict_jsonl(client):
    client.post("/api/session/start", json={"scenario": "comm_loss"})
    client.post("/api/session/play", json={"speed": 0})
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        _drain(ws, 901)
    records = client.get("/api/export/records.jsonl").text.splitlines()
    events = client.get("/api/export/events.jsonl").text.splitlines()
    assert len(records) == 901
    assert events and all("NaN" not in line for line in records + events)


def test_restore_rejects_unknown_and_malformed_ids(client):
    assert client.post("/api/checkpoints/does-not-exist/restore").status_code == 400
    # Whatever layer refuses it (router or ID validation), nothing may be restored.
    assert client.post("/api/checkpoints/..%2Fx/restore").status_code in (400, 404, 405)
    assert client.get("/api/session").json()["session"] is None
