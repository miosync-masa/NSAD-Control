"""Regression tests for the Stage 2 independent audit, CP3-S2-F01..F04."""

import errno
import os
import signal

import pytest

from nsad_control import history, replay
from nsad_control.persistence import RevisionStateError

from .test_replay import csv_spec
from .test_stage2_history import META, add, initial, reopen


def test_slot_cannot_cross_sections_even_in_a_mixed_batch(tmp_path):
    h = initial(tmp_path)
    h.control.append({"origin": "control", "row": 1, "index": 0, "type": "pause"})
    add(h)
    assert h.control[0]["row"] == 1
    h.index.db.execute("UPDATE offsets SET slot=1 WHERE kind='records' AND i=1")
    with pytest.raises(RevisionStateError):
        h.records[1]
    assert reopen(h).records[1]["kind"] == "end"


@pytest.mark.parametrize("damage", ["fid=888888", "r=0", "t=999.0", "t=x'00'", "delete"])
def test_clock_coordinates_and_save_state_require_canonical_projection(tmp_path, damage):
    h = initial(tmp_path)
    h.records.append({"row": 1, "seq": 1, "kind": "frame", "events": [], "frame_id": 99, "timestamp": 10.0,
                      "core": {"valid_index": 0}, "phase2": {"valid_index": 0}})
    h.commit(META)
    clock = h.index.clocks["phase2"]
    state = clock.state()
    assert clock.locate(0)["frame_id"] == 99
    query = "DELETE FROM clocks" if damage == "delete" else f"UPDATE clocks SET {damage}"
    h.index.db.execute(query + " WHERE engine='phase2'")
    for read in (lambda: clock.locate(0), lambda: clock.rows[0], clock.state):
        with pytest.raises(RevisionStateError):
            read()
    assert reopen(h).index.clocks["phase2"].state() == state


def test_pinned_prefix_survives_only_a_write_failure(tmp_path, monkeypatch):
    h = initial(tmp_path)
    add(h)
    pinned = h.records.snapshot()
    assert next(pinned)["row"] == 0

    def full(*args):
        raise OSError(errno.ENOSPC, "injected")

    h.records.append({"kind": "lost", "row": 2, "seq": 2, "events": []})
    monkeypatch.setattr(h, "_write", full)
    with pytest.raises(RevisionStateError):
        h.commit(META)
    assert [item["row"] for item in pinned] == [1]
    with pytest.raises(RevisionStateError):
        list(h.records.snapshot())


@pytest.mark.parametrize("failure", [errno.EIO, errno.ENOSPC])
def test_first_head_failure_does_not_hide_previous_save(tmp_path, monkeypatch, failure):
    from fastapi.testclient import TestClient

    from nsad_control.app import create_app

    spec, source, _ = csv_spec(tmp_path)
    replay.prepare(spec, source, tmp_path)
    monkeypatch.setenv("NSAD_CONTROL_REPLAY_CATALOG", str(tmp_path))
    root = tmp_path / "store"

    def client():
        return TestClient(create_app(root), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    with client() as api:
        api.post("/api/session/start", json={"scenario": "replay-test"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 10}).raise_for_status()
        saved = api.post("/api/checkpoints").json()["checkpoint_id"]
        original = history.History._write

        def fail_first(self, fd, name, data):
            if name == "0.jsonl":
                raise OSError(failure, "injected")
            return original(self, fd, name, data)

        with monkeypatch.context() as m:
            m.setattr(history.History, "_write", fail_first)
            assert api.post("/api/session/seek", json={"row": 3}).status_code == 409
        assert len(list(root.glob("sessions/*/.initial-history-*"))) == 1
    with client() as api:
        assert api.get("/api/session").json()["revision_state"]["healthy"]
        assert saved in [c["checkpoint_id"] for c in api.get("/api/checkpoints").json()["checkpoints"]]
        assert api.post(f"/api/checkpoints/{saved}/restore").status_code == 200


@pytest.mark.parametrize("point", ["segment", "rename", "committed"])
def test_first_commit_kill_only_complete_generations_are_scanned(tmp_path, point):
    h = initial(tmp_path)
    pid = os.fork()
    if not pid:
        def kill(at):
            if at == point:
                os.kill(os.getpid(), signal.SIGKILL)

        try:
            history.boundary = kill
            history.History.create(tmp_path, "test", h.key).commit(META)
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -signal.SIGKILL
    history.inspect_histories(tmp_path)
    assert len(list(tmp_path.glob("sessions/test/history-*"))) == 1 + int(point == "committed")
    assert reopen(h).frontier == h.frontier


@pytest.mark.parametrize("damage", ["slot", "gap", "hash", "omit", "extra"])
def test_each_projection_fault_is_detected_with_a_fresh_reader(tmp_path, damage):
    # A prior integrity stop must not be the reason a subsequent corruption test succeeds.
    h = initial(tmp_path)
    add(h)
    sql = {
        "slot": "UPDATE offsets SET slot=-1 WHERE i=1",
        "gap": "DELETE FROM offsets WHERE i=1",
        "hash": "UPDATE offsets SET hash='bad' WHERE i=1",
        "omit": "DELETE FROM events",
        "extra": "INSERT INTO events VALUES('decision',1,42)",
    }
    h.index.db.execute(sql[damage])
    pinned = h.records.snapshot()
    with pytest.raises(RevisionStateError):
        if damage in ("omit", "extra"):
            list(h.events(h.parts[-1], "decision", 0, 2))
        else:
            list(h.records.snapshot())
    with pytest.raises(RevisionStateError):
        next(pinned)
    assert reopen(h).records[1]["kind"] == "end"
