"""Cold, read-only rebuild plus streaming JSONL pass, no observation engine."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

from nsad_control.history import History
from nsad_control.jsonsafe import dumps
from profile_session import memory


def counters():
    return {
        k: int(v)
        for k, v in (
            s.split(":") for s in Path("/proc/self/io").read_text().splitlines()
        )
    }


def measure(root):
    (generation,) = (
        p
        for p in (root / "sessions").glob("*/history-*")
        if json.loads((p / "HEAD").read_bytes())["head"] == 34334
    )
    before = memory()
    io = counters()
    start = time.perf_counter()
    h = History.recover(root, generation.parent.name, generation.name)
    elapsed = time.perf_counter() - start
    rebuilt = memory()
    diff = {k: v - io[k] for k, v in counters().items()}
    db = h.index.db
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    size = db.execute("PRAGMA page_size").fetchone()[0]
    sha = hashlib.sha256()
    total = n = 0
    peak = rebuilt["VmRSS"]
    opened = len(os.listdir("/proc/self/fd"))
    tick = time.perf_counter()
    for entry in h.records.snapshot():
        assert entry["row"] == n
        n += 1
        line = (dumps(entry) + "\n").encode()
        sha.update(line)
        total += len(line)
        if n % 256 == 0:
            peak = max(peak, memory()["VmRSS"])
    scan = time.perf_counter() - tick
    after = memory()
    assert n == h.frontier["head"] == 34334
    assert opened == len(os.listdir("/proc/self/fd"))
    return {
        "head": n,
        "before_KiB": before,
        "rebuilt_KiB": rebuilt,
        "after_KiB": after,
        "rebuild_seconds": elapsed,
        "proc_io_delta": diff,
        "logical_index_bytes": pages * size,
        "projection_counts": {
            name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("offsets", "clocks", "events")
        },
        "scan_seconds": scan,
        "scan_bytes": total,
        "sha256": sha.hexdigest(),
        "fd_before_and_after": opened,
        "sampled_extra_rss_KiB": max(peak, after["VmRSS"]) - rebuilt["VmRSS"],
    }


if __name__ == "__main__":
    print(json.dumps(measure(Path(sys.argv[1])), allow_nan=False))
