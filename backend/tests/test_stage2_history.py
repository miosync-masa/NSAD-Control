"""Stage 2 commit cuts, private projections and deployment-envelope tests."""

import errno
import io
import os
import signal
import sqlite3

import pytest

from nsad_control import history, replay
from nsad_control.checkpoints import ensure_seal_key
from nsad_control.history import History
from nsad_control.persistence import RevisionStateError, StorageLease
from nsad_control.session import RevisionCounter

META = {"session": "test", "rev": 0, "epoch": 0, "stream": "x", "reference": "y"}


def initial(root):
    RevisionCounter(root).next()
    key, _ = ensure_seal_key(root)
    (root / "sessions/test").mkdir(parents=True)
    h = History.create(root, "test", key)
    h.records.append({"kind": "lost", "row": 0, "seq": 0, "events": []})
    h.commit(META)
    return h


def add(h):
    h.records.append({"kind": "end", "row": 1, "seq": 1, "events": [{"type": "decision"}]})
    h.commit(META)


def reopen(h):
    return History.recover(h.storage, "test", h.parts[-1])


CUTS = ["segment", "rename", "committed", "indexed", "rechecked", "before_publish", "published"]


@pytest.mark.parametrize("point", CUTS)
@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC, signal.SIGKILL])
def test_commit_boundaries(tmp_path, monkeypatch, point, code):
    h = initial(tmp_path)

    def cut(where):
        if where == point:
            if code == signal.SIGKILL:
                os.kill(os.getpid(), signal.SIGKILL)
            raise OSError(code, "injected")

    if code == signal.SIGKILL:
        pid = os.fork()
        if not pid:
            try:
                history.boundary = cut
                add(h)
            finally:
                os._exit(9)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -signal.SIGKILL
    else:
        monkeypatch.setattr(history, "boundary", cut)
        with pytest.raises(RevisionStateError):
            add(h)
        assert h.frontier["head"] == (2 if point == "published" else 1)
        assert h.failed
    restored = reopen(h)
    expected = 1 if point == "segment" else 2
    assert [e["seq"] for e in restored.records.snapshot()] == list(range(expected))
    assert restored.frontier["head"] == expected


@pytest.mark.parametrize("failure", ["short", "file", "directory", "head_file", "head_parent", "index"])
def test_io_failure(tmp_path, monkeypatch, failure):
    h = initial(tmp_path)
    real = os.fsync
    calls = []

    def sync(fd):
        calls.append(fd)
        if len(calls) == {"file": 1, "directory": 2, "head_file": 3, "head_parent": 4}.get(failure):
            raise OSError(errno.EIO, "injected sync")
        real(fd)

    def broken(*args):
        raise sqlite3.OperationalError("full")

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", sync)
        if failure == "short":
            m.setattr(os, "write", lambda fd, data: 0)
        if failure == "index":
            m.setattr(h.index, "add", broken)
        with pytest.raises(RevisionStateError):
            add(h)
    assert h.failed and h.frontier["head"] == 1
    assert reopen(h).frontier["head"] == (2 if failure in ("head_parent", "index") else 1)


@pytest.mark.parametrize("part", ["storage", "generation"])
@pytest.mark.parametrize("point", ["segment", "committed", "before_publish"])
def test_replacement(tmp_path, monkeypatch, point, part):
    root = tmp_path / "storage"
    h = initial(root)
    victim = root if part == "storage" else root.joinpath(*h.parts)

    def cut(where):
        if where == point:
            victim.rename(tmp_path / "moved")
            victim.mkdir()

    monkeypatch.setattr(history, "boundary", cut)
    with pytest.raises(RevisionStateError):
        add(h)
    assert h.frontier["head"] == 1 and not list(victim.iterdir())


def test_rebuild_does_not_promote_corruption(tmp_path):
    h = initial(tmp_path)
    add(h)
    h.index.db.execute("DELETE FROM offsets")
    with pytest.raises(RevisionStateError):
        h.read("records", 0)
    good = reopen(h)
    assert good.read("records", 1)["kind"] == "end"
    directory = tmp_path.joinpath(*h.parts)
    (directory / "0.jsonl").write_bytes(b"{}\n")
    with pytest.raises(RevisionStateError):
        history.inspect_histories(tmp_path)


def test_contender_no_rebuild(tmp_path):
    h = initial(tmp_path)
    owner = StorageLease.acquire_owner(tmp_path)
    try:
        pid = os.fork()
        if not pid:
            try:
                reopen(h)
            except RevisionStateError:
                os._exit(0)
            finally:
                os._exit(1)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    finally:
        owner.release()


@pytest.mark.parametrize(
    "upper,width,status", [(2, 3, "within"), (1, 3, "outside"), (2, 2, "outside"), (0, 0, "unspecified")]
)
def test_envelope_does_not_change_acceptance(monkeypatch, upper, width, status):
    monkeypatch.setenv("NSAD_CONTROL_U_MAX", str(upper))
    monkeypatch.setenv("NSAD_CONTROL_L_MAX", str(width))
    data = "source_id,timestamp,x,tag,tag_available_at\na,0,1,薄,0\nb,1,2,x,1\nc,2,3,薄,2\n"
    sample = replay.samples(
        io.StringIO(data), {"tag_source": "command"}, type("D", (), {"feature_names": ["x"]}), (0, 3)
    )
    assert sample.trace.tags[:] == ["薄", "x", "薄"]
    assert sample.envelope["tag_envelope"] == status


def test_replay_stream_pin_and_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    from .test_replay import csv_spec

    spec, csv_path, _ = csv_spec(tmp_path)
    replay.prepare(spec, csv_path, tmp_path)
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    root = tmp_path / "store"

    def client():
        return TestClient(create_app(root), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    with client() as api:
        assert api.post("/api/session/start", json={"scenario": "replay-test"}).status_code == 200
        runner = api.app.state.runner
        assert api.post("/api/session/seek", json={"row": 13}).status_code == 200
        session = runner.session
        original = session.records.snapshot()
        old = session.rev
        expected = api.get("/api/session/records").json()["records"]
        assert api.get("/api/session/records?start=5&end=11").json()["records"] == expected[5:11]
        assert len(api.get("/api/export/records.jsonl").text.splitlines()) == 13
        assert api.get("/api/session/control-log").json()["entries"] == list(session.control_log)
        assert api.post("/api/session/seek", json={"row": 3}).status_code == 200
        assert api.post("/api/session/seek", json={"row": 8, "rev": old}).status_code == 409
        assert list(original) == expected
        assert session.keep_since(old) == 0
        assert api.post("/api/session/comm-loss", json={"active": True}).status_code == 200
        assert api.post("/api/session/seek", json={"row": 8}).status_code == 200
        assert api.post("/api/session/comm-loss", json={"active": False}).status_code == 200
        checkpoint = api.post("/api/checkpoints").json()["checkpoint_id"]
        assert runner.readers == 0
    with client() as api:
        assert api.post(f"/api/checkpoints/{checkpoint}/restore").status_code == 200
        assert api.get("/api/session").json()["session"]["durable_head"] == 8
        assert api.get("/api/session/records?start=4&end=6").json()["records"][0]["kind"] == "lost"


def test_pinned_pages_and_event_position(tmp_path):
    h = initial(tmp_path)
    gen = h.parts[-1]
    first = h.records.snapshot()
    add(h)
    assert [entry["seq"] for entry in first] == [0]
    assert h.page(gen, 0, 1)["next"] == 1
    assert h.page(gen, 0, 2, 1)["next"] == 1
    assert list(h.events(gen, "decision", 0, 1)) == []
    assert list(h.events(gen, "decision", 0, 2)) == [(1, 0, {"type": "decision"})]
    with pytest.raises(RevisionStateError):
        h.page("stale", 0, 2)
    with pytest.raises(ValueError):
        h.page(gen, 0, 3)
    assert reopen(h).page(gen, 0, 2) == h.page(gen, 0, 2)


def test_clock_and_memory_limits(tmp_path):
    h = initial(tmp_path)
    for i in range(1, 1101):
        entry = {"row": i, "seq": i, "kind": "frame", "frame_id": i + 777, "timestamp": i * 10.0, "events": []}
        for engine in history.ENGINES:
            clock = h.index.clocks[engine]
            valid = clock.append(i + 777, i * 10.0, i)
            assert clock.locate(valid)["row"] == i
            entry[engine] = {"valid_index": valid}
        h.records.append(entry)
        if i % 32 == 0:
            h.commit(META)
    h.commit(META)
    assert h.index.clocks["phase2"].locate(0)["frame_id"] == 778
    assert h.bytes_cached <= 16 << 20 and len(h.cache) <= 32
    assert h.index.reference() == reopen(h).index.reference()


def test_plan_matches_p2_digest():
    import hashlib
    import json

    intervals = [[30, 70, "operator"], [2, 18, "scenario"], [25, None, "operator"]]
    plan = history.Plan(intervals, 2)
    for i in range(80):
        clipped = sorted([a, min(b or i, i)] for a, b, _ in intervals if a < i)
        assert plan.prefix(i) == hashlib.sha256(json.dumps(clipped).encode()).hexdigest()
        assert plan.lost(i) == any(a <= i and (b is None or i < b) for a, b, _ in intervals)
    plan.rewind(5, 20)
    plan.rewind(10, 15)
    assert plan.keep(2, 22) == 15
    assert 5 in plan and 3 not in plan


def test_initial_marker_and_digest_damage_stop(tmp_path):
    from nsad_control.runner import Runner

    h = initial(tmp_path)
    head = tmp_path.joinpath(*h.parts, "HEAD")
    head.write_bytes(b"not a commit")
    before = head.stat()
    runner = Runner(tmp_path)
    try:
        assert runner.status()["revision_state"]["status"] == "STORAGE_IO_ERROR"
        with pytest.raises(RevisionStateError):
            runner.require_writable()
        assert before.st_mtime_ns == head.stat().st_mtime_ns
    finally:
        runner.close()


def test_alias_recovery_and_retarget(tmp_path):
    root = tmp_path / "real"
    root.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    h = initial(alias)
    assert reopen(h).frontier == h.frontier
    other = tmp_path / "other"
    other.mkdir()
    alias.unlink()
    alias.symlink_to(other)
    with pytest.raises(RevisionStateError):
        add(h)
    assert not list(other.iterdir())
    assert History.recover(root, "test", h.parts[-1]).frontier == h.frontier


def test_slow_reader_limit_and_cancellation(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException

    from nsad_control.app import create_app

    h = initial(tmp_path)
    app = create_app(tmp_path)
    runner = app.state.runner
    runner.session = SimpleNamespace(
        session_id="test", rev=0, next_row=1, history=h, history_failed=False,
        records=h.records, control_log=h.control,
    )
    endpoints = {route.path: route.endpoint for route in app.routes if hasattr(route, "endpoint")}

    async def exercise():
        blocked = asyncio.Event()
        scope = {"type": "http", "asgi": {"spec_version": "2.4"}}

        arrivals = asyncio.Queue()

        async def send(message):
            if message["type"] == "http.response.body":
                arrivals.put_nowait(True)
                await blocked.wait()

        for _ in range(25):
            responses = [
                await endpoints["/api/session/records"](0, None),
                await endpoints["/api/session/control-log"](),
                await endpoints["/api/export/records.jsonl"](),
                await endpoints["/api/export/events.jsonl"](),
            ]
            tasks = [asyncio.create_task(response(scope, None, send)) for response in responses]
            for _ in responses:
                await asyncio.wait_for(arrivals.get(), 10)
            assert runner.readers == 4
            fifth = await endpoints["/api/session/records"](0, None)
            with pytest.raises(HTTPException) as refused:
                await fifth(scope, None, send)
            assert refused.value.status_code == 429
            for task in tasks:
                task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            assert all(isinstance(r, asyncio.CancelledError) for r in results)
            assert runner.readers == 0

    try:
        asyncio.run(exercise())
    finally:
        runner.close()


@pytest.mark.parametrize("point", ["install", "indexed", "before_publish", "published"])
def test_runner_never_exposes_failed_candidate(tmp_path, monkeypatch, point):
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    from .test_replay import csv_spec

    spec, csv_path, _ = csv_spec(tmp_path)
    replay.prepare(spec, csv_path, tmp_path)
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    root = tmp_path / "store"

    def cut(at=None):
        if point == "install":
            raise sqlite3.OperationalError("full")
        if point == at:
            raise OSError(errno.ENOSPC, "full")

    with TestClient(create_app(root), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
        if point == "install":
            monkeypatch.setattr(history, "scratch", cut)
            assert api.post("/api/session/start", json={"scenario": "replay-test"}).status_code == 409
            assert api.get("/api/session").json()["session"] is None
        else:
            assert api.post("/api/session/start", json={"scenario": "replay-test"}).status_code == 200
            previous = api.get("/api/session").json()["session"]
            monkeypatch.setattr(history, "boundary", cut)
            assert api.post("/api/session/seek", json={"row": 9}).status_code == 409
            assert api.get("/api/session").json()["session"] == previous
            assert api.get("/api/session/records").status_code == 409
        assert api.get("/api/session").json()["revision_state"]["status"] == "STORAGE_IO_ERROR"
        assert api.post("/api/session/seek", json={"row": 1}).status_code == 409


def test_missing_derived_event_is_not_an_empty_result(tmp_path):
    h = initial(tmp_path)
    add(h)
    h.index.db.execute("DELETE FROM events")
    with pytest.raises(RevisionStateError):
        list(h.events(h.parts[-1], "decision", 0, 2))
    assert h.failed
    assert len(list(reopen(h).events(h.parts[-1], "decision", 0, 2))) == 1


@pytest.mark.parametrize("syscall", ["write", "fsync", "replace"])
@pytest.mark.parametrize("after", [False, True])
def test_kill_before_after_each_syscall(tmp_path, syscall, after):
    repetitions = {"write": 2, "fsync": 4, "replace": 1}
    for target in range(1, repetitions[syscall] + 1):
        h = initial(tmp_path / str(target))
        pid = os.fork()
        if not pid:
            real = getattr(os, syscall)
            calls = 0

            def cut(*args, target=target, real=real, **kwargs):
                nonlocal calls
                calls += 1
                if target == calls and not after:
                    os.kill(os.getpid(), signal.SIGKILL)
                result = real(*args, **kwargs)
                if target == calls and after:
                    os.kill(os.getpid(), signal.SIGKILL)
                return result

            try:
                setattr(os, syscall, cut)
                add(h)
            finally:
                os._exit(9)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -signal.SIGKILL
        renamed = syscall == "replace" and after or syscall == "fsync" and target == 4
        assert reopen(h).frontier["head"] == (2 if renamed else 1)
