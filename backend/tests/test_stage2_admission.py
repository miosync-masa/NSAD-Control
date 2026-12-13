"""Stage 2 F05/F06. Order the two sides of each race, including server teardown."""
import asyncio
import errno
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from nsad_control import history, replay
from nsad_control.app import create_app
from nsad_control.persistence import PersistenceIndeterminateError, RevisionStateError

from .test_replay import csv_spec
from .test_stage2_history import META, add, initial, reopen


def frame(h, i):
    row = {"row": i, "seq": i, "kind": "frame", "events": [], "frame_id": 80 + i, "timestamp": float(i)}
    for engine in history.ENGINES:
        row[engine] = {"valid_index": i - 1}
    h.records.append(row)


def damage(h):
    with h.index.lock:
        h.index.db.execute("UPDATE clocks SET fid=-1 WHERE engine='phase2' AND idx=0")


async def drained(runner):
    # Client-side close is not a server-side barrier.
    async with asyncio.timeout(10):
        while runner.readers:
            await asyncio.sleep(0)


@pytest.mark.parametrize("reason", ["state", "coordinate", "sqlite", "indeterminate", "revision", "ownership"])
def test_admission_and_restart(tmp_path, monkeypatch, reason):
    spec, csv_path, _ = csv_spec(tmp_path)
    replay.prepare(spec, csv_path, tmp_path)
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    root = tmp_path / "store"
    url = "http://127.0.0.1:8765"
    with TestClient(create_app(root), base_url=url, client=("127.0.0.1", 50000)) as api:
        runner = api.app.state.runner
        api.post("/api/session/start", json={"scenario": "replay-test"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 13}).raise_for_status()
        session = runner.session
        h = session.history
        head = dict(h.frontier)
        pin = h.records.snapshot()
        assert next(pin)["row"] == 0
        corrupted = reason in ("state", "coordinate", "sqlite")
        if corrupted:
            if reason == "sqlite":
                with h.index.lock:
                    h.index.db.execute("DROP TABLE clocks")
            else:
                damage(h)
            if reason == "state":
                assert api.post("/api/checkpoints").status_code == 409
            else:
                with pytest.raises(RevisionStateError):
                    h.index.clocks["phase2"].coordinate(0)
            with pytest.raises(RevisionStateError):
                next(pin)
        elif reason == "indeterminate":
            def fail(*args):
                raise PersistenceIndeterminateError("cut after rename")
            monkeypatch.setattr(session, "save_checkpoint", fail)
            assert api.post("/api/checkpoints").status_code == 409
            assert [row["row"] for row in pin] == list(range(1, 13))
        elif reason == "revision":
            (root / "state/revision.json").unlink()
        else:
            root.rename(tmp_path / "moved")
        before = api.get("/api/session").json()
        assert not before["revision_state"]["healthy"]
        assert before["revision_state"]["status"] == {
            "indeterminate": "PERSISTENCE_INDETERMINATE", "revision": "MISSING", "ownership": "OWNERSHIP_LOST",
        }.get(reason, "STORAGE_IO_ERROR")
        assert bool(before["history_access"]["read_fault"]) == corrupted
        assert session.history_failed and h.failed and h.read_failed == corrupted
        for path in ("session/records", "session/control-log", "export/records.jsonl", "export/events.jsonl"):
            assert api.get("/api/" + path).status_code == 409
        for fn in (h.records.snapshot, h.control.snapshot, lambda: h.records[0],
                   lambda: h.iterate("records", 0, 1), lambda: session.advance(1)):
            with pytest.raises(RevisionStateError):
                fn()
        for suffix in ("", f"?session={session.session_id}&rev={session.rev}&cursor=1"):
            with pytest.raises(WebSocketDisconnect) as closed, api.websocket_connect("ws://127.0.0.1:8765/ws" + suffix):
                pytest.fail("stopped stream accepted")
            assert closed.value.code == 1013
        api.portal.call(drained, runner)
        assert api.get("/api/session").json()["history_access"]["readers"] == 0
        assert api.get("/api/system").status_code == api.get("/api/health").status_code == 200
        assert api.post("/api/checkpoints").status_code == 409
        assert api.post("/api/session/seek", json={"row": 14}).status_code == 409
        assert h.frontier == head
        if reason == "ownership":
            assert not root.exists()
    if corrupted:
        with TestClient(create_app(root), base_url=url, client=("127.0.0.1", 50000)) as fresh:
            assert fresh.get("/api/session").json()["revision_state"]["healthy"]
            rebuilt = history.History.recover(root, session.session_id, h.parts[-1])
            assert rebuilt.frontier == head
            assert len(list(rebuilt.records.snapshot())) == 13
            assert rebuilt.index.clocks["phase2"].coordinate(0)[0] >= 0
            fresh.post("/api/session/start", json={"scenario": "replay-test"}).raise_for_status()
            assert fresh.app.state.runner.session.rev > session.rev


@pytest.mark.parametrize("first", ["stop", "pin"])
def test_stop_and_snapshot_order(tmp_path, first):
    h = initial(tmp_path)
    add(h)
    ready = threading.Barrier(2, timeout=10)

    def other():
        ready.wait()
        if first == "stop":
            return h.records.snapshot()
        h.admission.stop(PersistenceIndeterminateError("test"))

    with ThreadPoolExecutor(1) as pool:
        with h.index.lock:
            task = pool.submit(other)
            ready.wait()
            if first == "stop":
                h.admission.stop(PersistenceIndeterminateError("test"))
            else:
                pin = h.records.snapshot()
        if first == "stop":
            with pytest.raises(RevisionStateError):
                task.result(timeout=10)
        else:
            task.result(timeout=10)
            assert [r["row"] for r in pin] == [0, 1]
    with pytest.raises(RevisionStateError):
        h.control.snapshot()


@pytest.mark.parametrize("race", ["append", "write_and_damage"])
def test_clock_scan_releases_lock_between_pages(tmp_path, monkeypatch, race):
    h = initial(tmp_path)
    for i in range(1, 161):
        frame(h, i)
        if i % 32 == 0:
            h.commit(META)
    clock = h.index.clocks["phase2"]
    expected = clock.state()
    pin = h.records.snapshot()
    assert next(pin)["row"] == 0
    if race == "write_and_damage":
        damage(h)
    started = threading.Barrier(2, timeout=10)
    release = threading.Barrier(2, timeout=10)
    original = history.dumps

    def paused(value):
        if isinstance(value, tuple) and len(value) == 3 and value[2] == 1:
            started.wait()
            release.wait()
        return original(value)

    monkeypatch.setattr(history, "dumps", paused)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(clock.state)
        started.wait()
        # Offset, nested locate/coordinate and append all progress while the scan is suspended.
        assert next(pin)["row"] == 1
        assert clock.locate(2)["row"] == 3
        frame(h, 161)
        if race == "write_and_damage":
            def full(*args):
                raise OSError(errno.ENOSPC, "write stop")
            monkeypatch.setattr(h, "_write", full)
            with pytest.raises(RevisionStateError):
                h.commit(META)
            assert h.failed and not h.read_failed
        else:
            h.commit(META)
        release.wait()
        monkeypatch.setattr(history, "dumps", original)
        if race == "append":
            assert task.result(timeout=10) == expected
            assert len(clock.state()["rows"]) == 161
            assert list(pin)[-1]["row"] == 160
        else:
            with pytest.raises(RevisionStateError):
                task.result(timeout=10)
            assert h.read_failed
            with pytest.raises(RevisionStateError):
                next(pin)
            assert reopen(h).frontier == h.frontier


def test_suspended_export_does_not_hold_lock_and_releases_reader(tmp_path):
    from types import SimpleNamespace

    h = initial(tmp_path)
    frame(h, 1)
    h.commit(META)
    app = create_app(tmp_path)
    runner = app.state.runner
    runner.session = SimpleNamespace(session_id="test", history=h, records=h.records, control_log=h.control)
    export = next(r.endpoint for r in app.routes if getattr(r, "path", "") == "/api/export/records.jsonl")

    async def exercise():
        arrived, release = asyncio.Event(), asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body":
                arrived.set()
                await release.wait()

        response = await export()
        task = asyncio.create_task(response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send))
        await asyncio.wait_for(arrived.wait(), 10)
        assert runner.readers == 1
        damage(h)
        with pytest.raises(RevisionStateError):
            h.index.clocks["phase2"].state()
        release.set()
        with pytest.raises(RevisionStateError):
            await asyncio.wait_for(task, 10)
        await drained(runner)
        assert not runner.readers

    asyncio.run(exercise())


def test_healthy_ws_resync_then_clock_revocation(tmp_path, monkeypatch):
    spec, csv_path, _ = csv_spec(tmp_path)
    replay.prepare(spec, csv_path, tmp_path)
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    app = create_app(tmp_path / "store")
    runner = app.state.runner
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        api.post("/api/session/start", json={"scenario": "replay-test"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 13}).raise_for_status()
        h = runner.session.history
        with api.websocket_connect("ws://127.0.0.1:8765/ws") as ws:
            rows = []
            while True:
                msg = ws.receive_json()
                if msg["type"] == "records":
                    rows.extend(msg["records"])
                if msg["type"] == "status":
                    break
            assert rows == list(h.records.snapshot())
            damage(h)
            with pytest.raises(RevisionStateError):
                h.index.clocks["phase2"].coordinate(0)
            api.portal.call(runner.touch)
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    assert ws.receive_json()["type"] == "status"
            assert closed.value.code == 1011
        api.portal.call(drained, runner)
        assert runner.readers == 0


def test_auto_reference_uses_no_history_scan(tmp_path):
    h = initial(tmp_path)
    for i in range(1, 130):
        frame(h, i)
        if i % 32 == 0:
            h.commit(META)
    h.commit(META)
    statements = []
    h.index.db.set_trace_callback(statements.append)
    refs = h.index.reference()
    assert not statements
    assert refs["phase2"]["count"] == 129
    assert refs == reopen(h).index.reference()
