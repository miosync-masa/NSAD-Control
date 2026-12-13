"""P2 profiling client. Use a new storage directory per process."""

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from nsad_control.session import Session


def memory():
    return {
        line.split(":")[0]: int(line.split()[1])
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith(("VmRSS:", "VmHWM:"))
    }


def run(storage):
    start = time.perf_counter()
    initial = memory()
    session = Session.start("replay-m_384-longest", storage)
    route = {k: v["execution_path"] for k, v in session.host.integrity().items()}
    if set(route.values()) != {os.environ["NSAD_GATE1_PATH"]}:
        raise RuntimeError(route)
    data = {
        "paths": route,
        "before_start": initial,
        "start_seconds": time.perf_counter() - start,
        "input_arrays_bytes": sum(
            x.nbytes
            for x in (
                session.trace.values,
                session.trace.timestamps,
                session.trace.frame_ids,
            )
        ),
        "samples": [],
    }
    for target in (0, 1000, 5000, 10000, 17166, 25000, 34333, 34334):
        first = session.next_row
        tick = time.perf_counter()
        while session.next_row < target:
            session.advance(min(32, target - session.next_row))
        elapsed = time.perf_counter() - tick
        if len(session.records) != target:
            raise ValueError("unexpected head")
        point = dict(
            head=target,
            advance_seconds=elapsed,
            advanced=target - first,
            **memory(),
            auto_count=len(session.auto_checkpoints),
            control_entries=len(session.control_log),
            clock_lengths={k: len(c.rows) for k, c in session.host.clocks.items()},
            engine_bytes={
                k: v["state_memory_bytes"] for k, v in session.host.integrity().items()
            },
            disk_bytes=sum(f.stat().st_size for f in storage.rglob("*") if f.is_file()),
        )
        if target == 17166:
            tick = time.perf_counter()
            saved = session.save_checkpoint()
            point.update(
                save_seconds=time.perf_counter() - tick,
                after_save=memory(),
                member_bytes={k: v["bytes"] for k, v in saved["files"].items()},
            )
        data["samples"].append(point)
    data["p99_ms"] = {
        e: float(
            np.percentile(
                [r["latency_ms"][e] for r in session.records if r["kind"] == "frame"],
                99,
            )
        )
        for e in route
    }
    data["advance_rows_per_second"] = session.rows / sum(
        p["advance_seconds"] for p in data["samples"]
    )
    return data


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1])), allow_nan=False))
