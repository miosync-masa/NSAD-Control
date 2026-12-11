"""Reconstruct m_384 C5 from the numbered source extracts using the research adapter.

Only batch commands enter the C5 schema. Container state and ex-post utilization
are unnecessary. The task archive and cut identity are checked by the converter.
"""

import argparse
import csv
import gzip
import json
import tarfile
from collections import Counter
from pathlib import Path

import context_conditioned_nsad
from context_conditioned_nsad.alibaba_adapter import (
    CausalBatchInterval,
    build_causal_machine_stream,
    classify_dag_stage,
)


def compare(
    task_archive, instance_cut, usage_cut, tagged_csv, research_checkout, selection
):
    keys = set()
    intervals = []
    with gzip.open(instance_cut, "rt") as f:
        for row in csv.reader(f):
            if len(row) != 15 or row[8] != "m_384":
                raise ValueError("expected numbered instance rows from m_384")
            key = row[3], row[2]
            keys.add(key)
            start, end = int(row[6] or -1), int(row[7] or -1)
            if start > 0 and not 0 < end < start:
                intervals.append((key, start, end))
    plans = {}
    with tarfile.open(task_archive, "r|gz") as tar:
        for member in tar:
            if member.isfile() and Path(member.name).name == "batch_task.csv":
                for row in csv.reader(
                    line.decode("ascii") for line in tar.extractfile(member)
                ):
                    key = row[2], row[0]
                    if key in keys:
                        plans[key] = float(row[7] or 0)
    commands = [
        CausalBatchInterval(
            start,
            end if end > 0 else None,
            "unk",
            classify_dag_stage(key[1]),
            plans.get(key, 0),
            0,
            1,
            1,
            key in plans,
        )
        for key, start, end in intervals
    ]
    with usage_cut.open() as f:
        usage = [(int(r[2]), r[3:]) for r in csv.reader(f)]
    machine = build_causal_machine_stream("m_384", usage, [], commands)
    historical = machine.tags_by_schema["C5_phase_x_batch_tier"]
    ref, evaluation = Counter(), Counter()
    with tagged_csv.open() as f:
        for row, stamp, tag in zip(
            csv.DictReader(f), machine.timestamps, historical, strict=True
        ):
            if int(row["timestamp"]) != stamp or row["tag"] != tag:
                raise ValueError(f"research tag mismatch at {stamp}")
            if 160600 <= stamp <= 217010:
                ref[tag] += 1
            if 345600 <= stamp < 691200:
                evaluation[tag] += 1
    context_conditioned_nsad.__path__.append(
        str(research_checkout / "context_conditioned_nsad")
    )
    from context_conditioned_nsad.experiments.run_rate_space_diagnostic import (
        to_causal_network_rate_stream,
    )
    from context_conditioned_nsad.experiments.run_stage2_p1b_tag_swap import (
        select_preregistered_eval_windows,
    )

    ev_ts = machine.timestamps[machine.timestamps >= 345600]
    indices = select_preregistered_eval_windows(
        machine, to_causal_network_rate_stream(machine), distinct_plan_tier=True
    )
    windows = [
        {"first_timestamp": int(ev_ts[i]), "side": side}
        for side in ("high", "low")
        for i in indices[side]
    ]
    if windows != json.loads(selection.read_bytes()):
        raise ValueError("evaluation window selection differs from research")
    return {
        "research_distinct_windows": windows,
        "total_compared": len(historical),
        "tag_mismatches": 0,
        "reference": ref,
        "evaluation": evaluation,
        "usable_instance_rows": len(intervals),
        "unique_instance_task_keys": len(keys),
        "matched_task_keys": len(plans),
        "p50": machine.quantiles.ref_active_pcpu_p50,
        "p85": machine.quantiles.ref_active_pcpu_p85,
        "lease_seconds": machine.quantiles.ref_active_lease_sec,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in (
        "tasks",
        "instances",
        "usage",
        "tagged",
        "research_checkout",
        "selection",
    ):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    print(
        json.dumps(
            compare(
                args.tasks,
                args.instances,
                args.usage,
                args.tagged,
                args.research_checkout,
                args.selection,
            ),
            allow_nan=False,
        )
    )
