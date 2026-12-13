"""Profile the Stage 2 service layer with the Stage 1 sampling positions."""

import json
import os
import sys
import time
from pathlib import Path

import numpy as np
from nsad_control.history import History
from nsad_control.session import Session
from profile_session import memory, run


def cold(root):
    (saved,) = (root / "checkpoints").iterdir()
    tick = time.perf_counter()
    session = Session.restore(saved.name, root)
    seconds = time.perf_counter() - tick
    restored = memory()
    session.begin_history()
    installed = memory()
    session.advance(32)
    paths = {k: v["execution_path"] for k, v in session.host.integrity().items()}
    assert set(paths.values()) == {os.environ["NSAD_GATE1_PATH"]}
    return {
        "after_restore": restored,
        "after_install": installed,
        "after_32": memory(),
        "seconds": seconds,
        "head": session.next_row,
        "paths": paths,
    }


def quantiles(values):
    return dict(
        zip(
            ("p50", "p95", "p99"),
            np.percentile(values, [50, 95, 99]).tolist(),
            strict=True,
        )
    )


def profile(root):
    commits = []
    original = History.commit

    def timed(self, meta):
        before = self.frontier
        tick = time.perf_counter()
        original(self, meta)
        if self.frontier is not before:
            commits.append(1000 * (time.perf_counter() - tick))

    History.commit = timed
    data = run(root)
    data["history_commit_ms"] = quantiles(commits)
    data["history_commits"] = len(commits)
    data["history_commit_seconds"] = sum(commits) / 1000
    return data


def read(root):
    (generation,) = (root / "sessions").glob("*/history-*")
    h = History.recover(root, generation.parent.name, generation.name)
    measurements = {}
    for limit in [1, 256]:
        samples = []
        for start in np.random.default_rng(19).integers(0, 34334 - limit, 100):
            tick = time.perf_counter()
            result = h.page(generation.name, int(start), 34334, limit)
            samples.append(1000 * (time.perf_counter() - tick))
            assert result["rows"][0]["row"] == start
        measurements[str(limit)] = quantiles(samples)
    # External oracle reads these two files. Never include the underlying records in git.
    meta = {
        "reference_digest": h.frontier["reference"],
        "routes": dict.fromkeys(["core", "phase2"], os.environ["NSAD_GATE1_PATH"]),
    }
    (root / "measurement.json").write_text(json.dumps(meta))
    with (root / "records.jsonl").open("w") as f:
        for row in h.records.snapshot():
            print(json.dumps(row, allow_nan=False), file=f)
    return {
        "range_ms": measurements,
        "head": h.frontier["head"],
        "history_bytes": sum(p.stat().st_size for p in generation.iterdir()),
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {"profile": profile, "read": read, "cold": cold}[sys.argv[1]](
                Path(sys.argv[2])
            ),
            allow_nan=False,
        )
    )
