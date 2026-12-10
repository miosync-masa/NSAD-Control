"""Checkpoint save, backend process kill, new process, restore - against real processes."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

from .conftest import canonical


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(base: str, path: str, body: dict | None = None, method: str | None = None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def _launch(storage, port):
    env = dict(os.environ, NSAD_CONTROL_STORAGE=str(storage), NSAD_CONTROL_PORT=str(port))
    process = subprocess.Popen([sys.executable, "-m", "nsad_control"], env=env)
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            return process, base, _call(base, "/api/health")
        except OSError:
            time.sleep(0.1)
    process.kill()
    pytest.fail("backend did not start")


def _run_to_end(base):
    _call(base, "/api/session/play", {"speed": 0})
    for _ in range(600):
        status = _call(base, "/api/session")
        if status["session"]["finished"]:
            return _call(base, "/api/session/records")["records"]
        time.sleep(0.1)
    pytest.fail("stream did not finish")


def test_restore_after_killed_backend_matches_uninterrupted_run(storage):
    port = _free_port()
    first, base, health_a = _launch(storage, port)
    try:
        _call(base, "/api/session/start", {"scenario": "checkpoint_restart"})
        uninterrupted = _run_to_end(base)
        checkpoints = _call(base, "/api/checkpoints")["checkpoints"]
    finally:
        first.send_signal(signal.SIGKILL)
        first.wait()
    scripted = next(c for c in checkpoints if c["kind"] == "scripted")
    second, base, health_b = _launch(storage, port)
    try:
        assert health_b["boot_id"] != health_a["boot_id"]
        assert _call(base, "/api/session")["session"] is None  # nothing survives in memory
        restored = _call(base, f"/api/checkpoints/{scripted['checkpoint_id']}/restore", {})
        report = restored["session"]["restored_from"]
        assert report["identity_match"] == {"core": True, "phase2": True}
        assert report["phase2_ledger_bit_identical"] and report["wheel_sha256_match"]
        start = report["next_row"]
        resumed = _run_to_end(base)
    finally:
        second.terminate()
        second.wait()
    assert [canonical(r) for r in resumed] == [canonical(r) for r in uninterrupted]
    assert start == scripted["position"]["next_row"]
