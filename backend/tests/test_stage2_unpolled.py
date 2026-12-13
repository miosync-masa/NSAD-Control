"""F07: every tested entry point must be the first operation to observe the fault."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nsad_control import replay
from nsad_control.app import create_app
from nsad_control.persistence import RevisionStateError

from .test_replay import csv_spec
from .test_stage2_admission import drained

HTTP = ("session/records", "session/control-log", "export/records.jsonl", "export/events.jsonl")
INTERNAL = {
    "cached": lambda h: h.records[0],
    "slice": lambda h: h.control[:1],
    "snapshot": lambda h: h.records.snapshot(),
    "control": lambda h: h.control.snapshot(),
    "range": lambda h: h.iterate("records", 0, 1),
    "events": lambda h: next(h.events(h.parts[-1], "decision", 0, 1)),
    "clock": lambda h: h.index.clocks["core"].coordinate(0),
}


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    folder = tmp_path_factory.mktemp("unpolled")
    spec, csv_path, _ = csv_spec(folder)
    replay.prepare(spec, csv_path, folder)
    return folder


@pytest.fixture
def live(catalog, monkeypatch, tmp_path):
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(catalog))
    root = tmp_path / "store"
    with TestClient(create_app(root), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        api.post("/api/session/start", json={"scenario": "replay-test"}).raise_for_status()
        for n in (13, 8):
            api.post("/api/session/seek", json={"row": n}).raise_for_status()
        runner = api.app.state.runner
        assert runner.session.rev > 0
        yield api, runner, root


@pytest.mark.parametrize("first", [*HTTP, "ws", *INTERNAL])
@pytest.mark.parametrize("status", ["MISSING", "CORRUPTED", "ROLLED_BACK", "OWNERSHIP_LOST"])
def test_first_reader(live, status, first):
    api, runner, root = live
    h = runner.session.history
    head = dict(h.frontier)
    assert h.records[0]["row"] == 0
    rev = root / "state/revision.json"
    if status == "MISSING":
        rev.unlink()
    elif status == "CORRUPTED":
        rev.write_text("{")
    elif status == "ROLLED_BACK":
        rev.write_text('{"last_rev":0}')
    else:
        root.rename(root.with_name("moved"))
    assert runner.revisions.admission.error is None
    if first in HTTP:
        response = api.get("/api/" + first)
        assert response.status_code == 409 and set(response.json()) == {"detail"}
    elif first == "ws":
        with pytest.raises(WebSocketDisconnect) as closed, api.websocket_connect("ws://127.0.0.1:8765/ws"):
            pytest.fail("accepted untrusted history")
        assert closed.value.code == 1013
    else:
        with pytest.raises(RevisionStateError) as refused:
            INTERNAL[first](h)
        assert refused.value.status == status
    assert runner.revisions.admission.error.status == status
    assert h.failed and not h.read_failed
    api.portal.call(drained, runner)
    view = api.get("/api/session").raise_for_status().json()
    assert view["revision_state"]["status"] == status
    assert view["history_access"] == {"stopped": True, "read_fault": None, "readers": 0}
    assert api.post("/api/checkpoints").status_code == 409
    assert head == h.frontier
    if status == "OWNERSHIP_LOST":
        assert not root.exists()


@pytest.mark.parametrize("swap", [True, False])
def test_move_during_pin_does_not_damage_projection(live, swap):
    api, runner, root = live
    h = runner.session.history
    pin = h.records.snapshot()
    assert next(pin)["row"] == 0
    root.rename(root.with_name("moved"))
    if swap:
        root.mkdir()
    with pytest.raises(RevisionStateError) as refused:
        next(pin)  # same segment is in RAM
    assert refused.value.status == "OWNERSHIP_LOST"
    assert runner.revisions.admission.error.status == "OWNERSHIP_LOST"
    assert not h.read_failed
    assert api.get("/api/session/records").status_code == 409
    assert not list(root.iterdir()) if swap else not root.exists()
