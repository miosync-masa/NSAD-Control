"""Synthetic deployment envelope axes. Run each case in a fresh Linux process."""

import csv
import hashlib
import json
import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

from nsad_control import replay, synthetic
from nsad_control.session import VOLATILE_RECORD_FIELDS, Session


def fixture(root, n, u, width):
    trace = synthetic.reference_trace()
    ref = len(trace)
    csv_path = root / "source.csv"
    labels = sorted(set(trace.tags))
    labels.extend("薄" + str(i).zfill(width - 3) for i in range(u - len(labels)))
    with csv_path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "source_id",
                "timestamp",
                *synthetic.FEATURE_NAMES,
                "tag",
                "tag_available_at",
            ]
        )
        for i in range(ref + n):
            tag = trace.tags[i] if i < ref else labels[(i - ref) % u]
            if i == 50:
                tag = labels[3]  # one reference frame, hence thin
            writer.writerow([i, i, *trace.values[i % ref], tag, i])
    spec = {
        "id": "replay-envelope",
        "schema": replay.SCHEMA,
        "equipment_id": "fixture",
        "stream_id": "fixture",
        "time_origin": "start",
        "dataset": "synthetic",
        "data_origin": "synthetic",
        "origin": "test",
        "version": "1",
        "reference": [0, ref],
        "evaluation": [ref, ref + n],
        "tag_source": "script",
        "sampling_interval": 1,
        "rate_time_unit": 3600,
        "features": [
            {
                "name": k,
                "unit": synthetic.FEATURE_UNITS[k],
                "engine_unit": synthetic.ENGINE_FEATURE_UNITS[k],
                "kind": synthetic.FEATURE_KINDS[k],
            }
            for k in synthetic.FEATURE_NAMES
        ],
        "csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
    }
    path = root / "spec.json"
    path.write_text(json.dumps(spec))
    info = replay.prepare(path, csv_path, root)
    assert (
        info["reference"]["reference_tag_rows"][labels[3]] == 1
        and labels[3] not in info["supported_tags"]
    )


def mem():
    return {
        l.split(":")[0]: int(l.split()[1])
        for l in Path("/proc/self/status").read_text().splitlines()
        if l.startswith(("VmRSS:", "VmHWM:"))
    }


def stable(entries):
    return [
        {k: v for k, v in row.items() if k not in VOLATILE_RECORD_FIELDS}
        for row in entries
    ]


def measure(root, n, u, width):
    os.environ.update(
        NSAD_CONTROL_REPLAY_CATALOG=str(root),
        NSAD_CONTROL_U_MAX="64",
        NSAD_CONTROL_L_MAX="64",
    )
    fixture(root, n, u, width)
    storage = root / "storage"
    s = Session.start("replay-envelope", storage)
    paths = {k: v["execution_path"] for k, v in s.host.integrity().items()}
    assert set(paths.values()) == {os.environ["NSAD_GATE1_PATH"]}
    envelope = s.scenario.evaluation.envelope
    assert envelope["tag_count"] == u and envelope["max_utf8_bytes"] == width
    assert envelope["tag_envelope"] == ("within" if max(u, width) <= 64 else "outside")
    start = time.perf_counter()
    s.advance_to(n)
    elapsed = time.perf_counter() - start
    h = mem()
    tracemalloc.start()
    for _ in range(50):
        summary = s.host.engines["phase2"].operational_summary()
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    counts = summary["unseen_tag_counts"]
    assert len(counts) == u - 3 and summary["n_context_hold_frames"] == sum(
        counts.values()
    )
    tick = time.perf_counter()
    saved = s.save_checkpoint()
    save_s = time.perf_counter() - tick
    saved_mem = mem()
    tick = time.perf_counter()
    restored = Session.restore(saved["checkpoint_id"], storage)
    restore_s = time.perf_counter() - tick
    restore_mem = mem()
    assert restored.host.summaries()["phase2"]["unseen_tag_counts"] == counts
    expected = stable(s.records[-50:])
    old = s.history
    seek = s.seek(n - 50)
    s.advance(50)
    assert stable(s.records[-50:]) == expected == stable(old.records[-50:])
    assert s.host.summaries()["phase2"]["unseen_tag_counts"] == counts
    return {
        "rows": n,
        "paths": paths,
        "envelope": envelope,
        "engine_reported_bytes": summary["state_memory_bytes"],
        "summary_peak_python_bytes": peak,
        "keys": len(counts),
        "map_plus_keys_bytes": sys.getsizeof(counts) + sum(map(sys.getsizeof, counts)),
        "phase2_ckpt_bytes": saved["files"]["phase2.ckpt"]["bytes"],
        "save_s": save_s,
        "restore_s": restore_s,
        "live_KiB": h,
        "saved_KiB": saved_mem,
        "restored_KiB": restore_mem,
        "rows_s": n / elapsed,
        "seek": seek,
        "restored_counts_and_rewind_match": True,
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(measure(Path(tmp), *map(int, sys.argv[1:])), allow_nan=False))
