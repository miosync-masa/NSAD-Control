"""Compare exported replay JSONL to the pinned wheel directly, independently of Control.

Requires the hash-pinned field projections of audit PR #2. It parses the package
CSV itself and never imports a Control source, transformer, engine host or session.
"""

import argparse
import csv
import hashlib
import importlib.util
import json
import math
from pathlib import Path

from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from lambda3_detector.model_builder import load_reference
from lambda3_detector.preprocessing import CausalRateTransformer

AUDIT_SHA256 = "90605e85846cd55b500d9ff792651fdb57c8b52cf40e7a07e86bf71ae6c5fead"


def load_projections(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != AUDIT_SHA256:
        raise ValueError("expected the unchanged PR #2 oracle")
    spec = importlib.util.spec_from_file_location("control_audit_mvp", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compare(directory, records, route, qa, measurement):
    bundle = json.loads((directory / "manifest.json").read_bytes())
    spec = bundle["spec"]
    names = [feat["name"] for feat in spec["features"]]
    settings = {
        "expected_sampling_interval": spec["sampling_interval"],
        "comm_loss_gap_multiplier": 3.5,
    }
    rates = CausalRateTransformer(
        feature_kinds={f["name"]: f["kind"] for f in spec["features"]},
        rate_time_unit=spec["rate_time_unit"],
        **settings,
    )
    if (
        hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest()
        != measurement["reference_digest"]
    ):
        raise ValueError("oracle package differs from the HTTP session deployment")
    expected_files = {"samples.csv": spec["csv_sha256"], **bundle["models"]}
    for filename, expected in expected_files.items():
        if filename not in ("core.ref", "phase2.ref", "samples.csv"):
            raise ValueError("unexpected package member")
        with (directory / filename).open("rb") as member:
            if hashlib.file_digest(member, "sha256").hexdigest() != expected:
                raise ValueError(f"package member differs: {filename}")
    models = [
        load_reference(directory / filename, expected_feature_names=names)
        for filename in ("core.ref", "phase2.ref")
    ]
    engines = {
        "core": models[0].create_engine(**settings),
        "phase2": ContextConditionedNSADEngine(models[1], **settings),
    }
    check = qa.Comparison()
    clocks = {name: [] for name in engines}
    work = {
        name: [engine.cusum.get_state()[k] for k in qa.WORK]
        for name, engine in engines.items()
    }
    actual_paths = {
        name: engine.execution_info["path"] for name, engine in engines.items()
    }
    check.check("control_execution_routes", measurement["routes"], actual_paths)
    for path in actual_paths.values():
        check.check("execution_route", path, route)
    count = 0
    with (directory / "samples.csv").open(newline="") as stream:
        for line in csv.DictReader(stream):
            stamp = float(line["timestamp"])
            if not spec["evaluation"][0] <= stamp < spec["evaluation"][1]:
                continue
            record = qa.strict_json(next(records))
            row = count
            tag = line["tag"]
            window = spec.get("r3_window")
            if window and stamp >= window["start"] and window["replacement"]:
                tag = window["replacement"]
            raw = [float(line[k]) if line[k] else math.nan for k in names]
            coords = {"timestamps": [stamp], "frame_ids": [row]}
            rate = rates.process_chunk([raw], feature_names=names, **coords)
            check.check(
                "source",
                [
                    record[k]
                    for k in ("row", "frame_id", "source_id", "timestamp", "tag", "raw")
                ],
                [row, row, line["source_id"], stamp, tag, raw],
                row,
            )
            check.check(
                "rates",
                [record["engine_input"], record["preprocessor"]],
                [
                    rate.values[0],
                    {
                        "observable": rate.observable_mask[0],
                        "counter_reset": rate.counter_reset_mask[0],
                    },
                ],
                row,
            )
            events = [
                qa.outage("preprocessor", "recovery_row", e)
                for e in rate.comm_loss_events
            ]
            for name, engine in engines.items():
                out = engine.process_chunk(
                    rate.values, *([[tag]] if name == "phase2" else []), **coords
                )
                index = None
                if out.observable_mask[0]:
                    index = len(clocks[name])
                    clocks[name].append((row, stamp, row))
                view = record[name]
                check.check(
                    name + "_status",
                    [
                        view[k]
                        for k in (
                            "status",
                            "observable",
                            "hold",
                            "normal_confirmed",
                            "valid_index",
                            "ledger",
                            "in_candidate_episode",
                            "in_notification_hold",
                        )
                    ],
                    [
                        out.operational_status[0],
                        out.observable_mask[0],
                        out.hold_mask[0],
                        out.normal_confirmed_mask[0],
                        index,
                        out.frozen_cumulative_ledger[0],
                        out.in_candidate_episode_mask[0],
                        out.in_notification_hold_mask[0],
                    ],
                    row,
                )
                check.check(
                    name + "_gate1",
                    view["gate1"],
                    qa.gate(out, qa.GATE1, scorers=True),
                    row,
                )
                current = [engine.cusum.get_state()[k] for k in qa.WORK]
                g2 = qa.gate(out, qa.GATE2)
                g2.update(
                    stage2_evaluations=current[0] - work[name][0],
                    audit_evaluations=current[1] - work[name][1],
                )
                check.check(name + "_gate2", view["gate2"], g2, row)
                work[name] = current
                events.extend(qa.engine_events(name, clocks[name], out, final=False))
            qa.compare_event_batch(check, record["events"], events, row)
            count += 1
    terminal = qa.strict_json(next(records))
    check.check("end", [terminal["kind"], terminal["row"]], ["end", count])
    final_events = []
    for name, engine in engines.items():
        final_events.extend(
            qa.engine_events(name, clocks[name], engine.flush(), final=True)
        )
    qa.compare_event_batch(check, terminal["events"], final_events, count)
    check.check("no_trailing_records", next(records, None), None)
    return {
        "rows": count,
        "routes": actual_paths,
        "checks": check.checked,
        "mismatches": check.mismatches,
        "first_mismatch": check.examples,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("records", type=Path)
    parser.add_argument("oracle", type=Path)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    args = parser.parse_args()
    with args.records.open() as stream:
        result = compare(
            args.package,
            stream,
            args.route,
            load_projections(args.oracle),
            json.loads((args.records.parent / "measurement.json").read_bytes()),
        )
    print(json.dumps(result, allow_nan=False))
    raise SystemExit(bool(result["mismatches"]))
