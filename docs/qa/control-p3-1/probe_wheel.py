"""Stage 2 prerequisite. Synthetic HOLD streams on a fixed, verified P2 bundle."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from nsad_control.provenance import require_verified_provenance
from nsad_control.replay import load_replay


def probe(source, route, distinct, directory):
    engine = ContextConditionedNSADEngine(
        source.references.phase2, **source.deployment.engine_config()
    )
    start = engine.operational_summary()
    if start["execution_path"] != route or not start["reference_sufficient"]:
        raise RuntimeError("ineligible execution path or reference")
    x = np.zeros((1, len(source.deployment.feature_names)))
    path = directory / "phase2.ckpt"
    measurements = []
    total = 0
    for i in range(20000):
        # Both streams switch on every row. Both use exactly nine ASCII bytes/tag.
        tag = f"u{i if distinct else i % 2:08d}"
        engine.process_chunk(x, [tag], frame_ids=[i], timestamps=[float(i * 10)])
        n = i + 1
        if n % 200:
            continue
        engine.save_checkpoint(path)
        size = path.stat().st_size
        total += size
        if n not in (200, 1000, 5000, 10000, 20000):
            continue
        summary = engine.operational_summary()
        counts = summary["unseen_tag_counts"]
        if (
            summary["n_context_hold_frames"],
            summary["n_context_switches"],
            len(counts),
        ) != (n, n - 1, n if distinct else 2):
            raise RuntimeError("unexpected HOLD stream")
        restored = ContextConditionedNSADEngine.load_checkpoint(path)
        if restored.operational_summary()["unseen_tag_counts"] != counts:
            raise RuntimeError("checkpoint did not preserve tag counts")
        measurements.append(
            {
                "rows": n,
                "keys": len(counts),
                "reported_bytes": engine.state_memory_bytes(),
                "summary_map_bytes": sys.getsizeof(counts)
                + sum(map(sys.getsizeof, counts)),
                "checkpoint_bytes": size,
                "cumulative_checkpoint_bytes": total,
            }
        )
        del summary, counts, restored
    return measurements


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("route", choices=["Standard", "Optimized"])
    requested = parser.parse_args().route
    source = load_replay("replay-m_384-longest")
    with tempfile.TemporaryDirectory() as tmp:
        result = {
            "execution_path": requested,
            "wheel_sha256": require_verified_provenance()["installed_wheel_sha256"],
            "python": sys.version.split()[0],
            "two_tags": probe(source, requested, False, Path(tmp)),
            "unique_tags": probe(source, requested, True, Path(tmp)),
        }
    print(json.dumps(result, indent=2, allow_nan=False))
