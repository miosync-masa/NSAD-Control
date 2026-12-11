"""Describe the m_384 reference using only the preregistered reference period."""

import argparse
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import context_conditioned_nsad
import numpy as np
from context_conditioned_nsad.causal_schema import sanitize_v2018_telemetry_row
from lambda3_detector.gate2.spatial_moment import _synthesize_regime_ring_snapshots
from lambda3_detector.model_builder import fit_frozen_reference
from verify_alibaba_core import FEATURES, rates, raw_samples


def compare_research(raw_path, research_root, timestamps, product):
    # Research experiments are intentionally outside the installed product wheel.
    context_conditioned_nsad.__path__.append(
        str(research_root / "context_conditioned_nsad")
    )
    from context_conditioned_nsad.experiments.run_rate_space_diagnostic import (
        to_causal_network_rate_stream,
    )

    with raw_path.open() as src:
        pairs = sorted(
            (int(row[2]), sanitize_v2018_telemetry_row(tuple(row[3:])))
            for row in csv.reader(src)
            if 0 <= int(row[2]) < 259200
        )
    ts = np.array([t for t, _ in pairs])
    np.testing.assert_array_equal(ts, timestamps)
    raw = np.stack([v for _, v in pairs])
    historical = to_causal_network_rate_stream(SimpleNamespace(X=raw, timestamps=ts)).X
    finite = np.isfinite(historical).all(axis=1)
    return {
        "raw5d_finite": int(np.isfinite(raw).all(axis=1).sum()),
        "rate5d_finite": int(finite.sum()),
        "finite_row_mask_disagreements": int(
            np.sum(finite != np.isfinite(product).all(axis=1))
        ),
        "finite_row_max_abs_difference": float(
            np.max(np.abs(historical[finite] - product[finite]))
        ),
    }


def analyze(raw_path, research_root):
    rows = [r for r in raw_samples(raw_path) if 0 <= r[0] < 259200]
    ts = np.array([r[0] for r in rows])
    result = rates().process_chunk(
        np.array([r[2] for r in rows]),
        feature_names=FEATURES,
        timestamps=ts,
        frame_ids=np.arange(len(rows)),
    )
    valid = result.observable_mask & np.isfinite(result.values).all(axis=1)
    edges = np.flatnonzero(np.diff(np.r_[False, valid, False]))
    assert edges.size % 2 == 0
    runs = []
    for i, (start, stop) in enumerate(edges.reshape(-1, 2), 1):
        matrix = result.values[start:stop]
        # K=1 implies every assigned regime is zero. The frozen sampler reads
        # only the moment dimensions when a regime sequence is supplied.
        candidates = _synthesize_regime_ring_snapshots(
            [matrix],
            [np.zeros(len(matrix), dtype=int)],
            SimpleNamespace(n_regimes=1, n_features=len(FEATURES)),
            w_short=32,
            w_long=64,
            saddle_frames=2,
        )
        rec = {
            "run": i,
            "start_s": int(ts[start]),
            "end_s": int(ts[stop - 1]),
            "rows": len(matrix),
            "short_candidates": len(candidates[0]),
            "long_candidates": len(candidates[3]),
            "fitted_windows": None,
            "reference_sufficient": None,
        }
        if len(matrix) >= 120:
            model = fit_frozen_reference(matrix, feature_names=FEATURES)
            rec["fitted_windows"] = int(model.spatial_diag._n_ref)
            rec["reference_sufficient"] = bool(
                model.create_engine().operational_summary()["reference_sufficient"]
            )
        runs.append(rec)
    return {
        "machine": "m_384",
        "period": [0, 259200],
        "reference_rows": len(rows),
        "valid_rows": int(valid.sum()),
        "invalid_rows": int((~valid).sum()),
        "gaps_over_35s": int(np.sum(np.diff(ts) > 35)),
        "first_invalid_after_selected_run": {
            "timestamp": int(ts[edges[1]]),
            "prev_timestamp": int(ts[edges[1] - 1]),
            "next_valid_timestamp": int(ts[edges[2]]),
        },
        "research_preprocessing": compare_research(
            raw_path, research_root, ts, result.values
        ),
        "runs": runs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("numbered_machine_cut", type=Path)
    parser.add_argument("nsad_research_checkout", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            analyze(args.numbered_machine_cut, args.nsad_research_checkout),
            indent=2,
            allow_nan=False,
        )
    )
