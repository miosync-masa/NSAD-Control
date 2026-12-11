"""Check the tagless Control export against a direct, independent fit and replay.

Input is headerless machine_usage CSV prefixed with the original (one-based)
line number, selected independently from the verified archive. No Control imports.
"""

import argparse
import csv
import dataclasses
import hashlib
import json
import math
from collections import Counter
from itertools import groupby
from pathlib import Path

import numpy as np
from lambda3_detector.model_builder import (
    ReferenceFitConfig,
    fit_frozen_reference,
    load_reference,
)
from lambda3_detector.preprocessing import CausalRateTransformer

FEATURES = (
    "cpu_util_percent",
    "mem_util_percent",
    "net_in",
    "net_out",
    "disk_io_percent",
)
KINDS = {
    k: "counter" if k in ("net_in", "net_out") else "instantaneous" for k in FEATURES
}
SETTINGS = {"expected_sampling_interval": 10.0, "comm_loss_gap_multiplier": 3.5}


def plain(x):
    if isinstance(x, np.ndarray):
        return plain(x.tolist())
    if isinstance(x, np.generic):
        return plain(x.item())
    if x is None or isinstance(x, (bool, str, int)):
        return x
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if dataclasses.is_dataclass(x):
        return plain(dataclasses.asdict(x))
    if isinstance(x, dict):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [plain(v) for v in x]
    raise TypeError(f"unrecognized oracle output {type(x)}")


def canonical(x):
    return json.dumps(plain(x), sort_keys=True, allow_nan=False, separators=(",", ":"))


def rates():
    return CausalRateTransformer(feature_kinds=KINDS, rate_time_unit=10.0, **SETTINGS)


def raw_samples(path):
    samples = []
    with path.open(newline="") as stream:
        for fields in csv.reader(stream, strict=True):
            if len(fields) != 10 or fields[1] != "m_384":
                raise ValueError(
                    "expected numbered, single-equipment machine_usage rows"
                )
            values, issues = [], {}
            for k, index in zip(FEATURES, (3, 4, 7, 8, 9), strict=True):
                value = float(fields[index]) if fields[index] else math.nan
                if not 0 <= value <= 100:
                    issues[k] = (
                        "source_missing" if not fields[index] else "out_of_range"
                    )
                    value = math.nan
                values.append(value)
            samples.append((int(fields[2]), fields[0], values, issues))
    samples.sort()
    if len({r[0] for r in samples}) != len(samples):
        raise ValueError("duplicate timestamps")
    return samples


def verify(raw, package, stream, route, policy):
    samples = raw_samples(raw)
    ref = [r for r in samples if 0 <= r[0] < 259200]
    eval_rows = [r for r in samples if 345600 <= r[0] < 691200]
    result = rates().process_chunk(
        np.array([r[2] for r in ref]),
        feature_names=FEATURES,
        timestamps=[r[0] for r in ref],
        frame_ids=np.arange(len(ref)),
    )
    valid = np.isfinite(result.values).all(axis=1) & result.observable_mask
    runs = [list(rows) for ok, rows in groupby(range(len(valid)), key=valid.__getitem__) if ok]
    selected = runs[0] if policy == "FIRST_CONTIGUOUS" else max(runs, key=len)
    start, stop = selected[0], selected[-1] + 1
    direct = fit_frozen_reference(
        result.values[start:stop], feature_names=FEATURES, config=ReferenceFitConfig()
    )
    eng = direct.create_engine(**SETTINGS)
    fitted = load_reference(
        package / "core.ref", expected_feature_names=FEATURES
    ).create_engine(**SETTINGS)

    def check(name, a, b, pos=None):
        if canonical(a) != canonical(b):
            raise ValueError(f"first mismatch in {name} at evaluation row {pos}")

    check("actual route", eng.execution_info["path"], route)
    check(
        "independently fitted model",
        fitted.get_identity_fingerprint(),
        eng.get_identity_fingerprint(),
    )
    transformer = rates()
    status, quality, resets = Counter(), Counter(), Counter()
    gaps = 0
    for i, (stamp, source_id, values, issues) in enumerate(eval_rows):
        got = json.loads(next(stream))
        coords = {"timestamps": [float(stamp)], "frame_ids": [i]}
        batch = transformer.process_chunk([values], feature_names=FEATURES, **coords)
        out = eng.process_chunk(batch.values, **coords)
        expected = {
            "kind": "frame",
            "source_id": source_id,
            "raw": values,
            "source_quality": issues,
            "counter_reset": batch.counter_reset_mask[0],
            "timestamp": float(stamp),
            "frame_id": i,
            "input": batch.values[0],
            "comm_loss": batch.comm_loss_events,
            "observation": vars(out),
        }
        check("entire frame", got, expected, i)
        status[str(out.operational_status[0])] += 1
        quality.update(issues.values())
        resets.update(
            k
            for k, flag in zip(FEATURES, batch.counter_reset_mask[0], strict=True)
            if flag
        )
        gaps += len(batch.comm_loss_events)
    end = json.loads(next(stream))
    check("flush", end["records"], eng.flush())
    check("terminal", end["kind"], "end")
    check("Control route", end["execution_path"], route)
    summary = eng.operational_summary()
    check("operational summary", end["operational_summary"], summary)
    if next(stream, None) is not None:
        raise ValueError("extra rows after finite end")
    with raw.open("rb") as f:
        raw_sha = hashlib.file_digest(f, "sha256").hexdigest()
    return {
        "route": route,
        "reference_policy": policy,
        "independent_raw_cut_sha256": raw_sha,
        "total_rows": len(samples),
        "reference_input_rows": len(ref),
        "reference_fit_rows": stop - start,
        "reference_fit_time_inclusive": [ref[start][0], ref[stop - 1][0]],
        "evaluation_rows": len(eval_rows),
        "evaluation_time_inclusive": [eval_rows[0][0], eval_rows[-1][0]],
        "full_frame_mismatches": 0,
        "independent_fit_identity_match": True,
        "terminal_flush_match": True,
        "operational_summary": plain(summary),
        "status_counts": status,
        "missing_value_counts": quality,
        "counter_resets": resets,
        "gap_events": gaps,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("raw", "package", "records"):
        cli.add_argument(key, type=Path)
    cli.add_argument("route", choices=("Standard", "Optimized"))
    cli.add_argument("--policy", choices=("FIRST_CONTIGUOUS", "LONGEST_CONTIGUOUS"), default="FIRST_CONTIGUOUS")
    args = cli.parse_args()
    with args.records.open() as stream:
        print(
            json.dumps(
                verify(args.raw, args.package, stream, args.route, args.policy), allow_nan=False
            )
        )
