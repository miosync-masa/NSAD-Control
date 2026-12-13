"""Developer measurement only. Run with PYTHONPATH pointing at the revision under test."""

import hashlib
import importlib.util
import json
import os
import statistics
import sys
import time
from pathlib import Path

from nsad_control import history

PROBE = "da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43"


def sample(fn, count):
    for _ in range(10):
        fn()
    times = []
    for _ in range(count):
        start = time.perf_counter_ns()
        fn()
        times.append((time.perf_counter_ns() - start) / 1000)
    return {"n": count, "p50_us": statistics.median(times), "p99_us": sorted(times)[count * 99 // 100 - 1]}


def measure(probe_path, work):
    if hashlib.sha256(probe_path.read_bytes()).hexdigest() != PROBE:
        raise ValueError("wrong #27 probe")
    spec = importlib.util.spec_from_file_location("carbon", probe_path)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    work.mkdir()
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(probe.prepare_closure_catalog(work))
    with probe.make_client(work / "storage") as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        api.post("/api/session/seek", json={"row": 128}).raise_for_status()
        meta = api.get("/api/session/meta").raise_for_status().json()
        routes = {k: meta["integrity"][k]["execution_path"] for k in ("core", "phase2")}
        if set(routes.values()) != {os.environ["NSAD_GATE1_PATH"]}:
            raise RuntimeError(f"unexpected fallback {routes}")
        runner = api.app.state.runner
        log = runner.session.records

        def read():
            if sum(1 for _ in log.snapshot()) != 128:
                raise RuntimeError("incomplete prefix")

        return {
            "routes": routes,
            "history_sha256": hashlib.sha256(Path(history.__file__).read_bytes()).hexdigest(),
            "require_history": sample(runner.require_history, 1000),
            "cached_row": sample(lambda: log[127], 1000),
            "snapshot_128": sample(read, 100),
        }


if __name__ == "__main__":
    print(json.dumps(measure(Path(sys.argv[1]), Path(sys.argv[2])), allow_nan=False))
