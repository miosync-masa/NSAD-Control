"""Verify two preselected R3 deployments share all inputs and state before the tag fork."""

import argparse
import json
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
from nsad_control.checkpoints import state_fingerprint
from nsad_control.session import Session


def compare(observed_id, alternate_id, storage):
    a, b = (
        Session.start(identifier, storage) for identifier in (observed_id, alternate_id)
    )
    natural, swapped = (s.scenario.bundle["spec"] for s in (a, b))
    wa, wb = natural["r3_window"], swapped["r3_window"]
    if (
        wa["replacement"] is not None
        or wb["replacement"] in (None, wa["observed"])
        or wa["start"] != wb["start"]
        or wa["observed"] != wb["observed"]
        or natural["csv_sha256"] != swapped["csv_sha256"]
        or a.stream_id != b.stream_id
        or a.deployment != b.deployment
    ):
        raise ValueError("not a paired R3 deployment")
    for coord in ("values", "timestamps", "frame_ids"):
        np.testing.assert_array_equal(getattr(a.trace, coord), getattr(b.trace, coord))
    a.advance(256)
    b.advance(256)
    initial = state_fingerprint(a.host)
    if initial != state_fingerprint(b.host):
        raise ValueError("warmup states differ")
    differences = 0
    outcomes = {"observed": Counter(), "counterfactual": Counter()}
    paired_alarm = Counter()
    for left, right in zip(a.advance(61), b.advance(61), strict=True):

        def core_projection(r):
            return json.dumps(
                [
                    r.get("core"),
                    r.get("engine_input"),
                    [
                        e
                        for e in r["events"]
                        if e.get("engine") == "core" or e.get("origin") == "core"
                    ],
                ],
                sort_keys=True,
                allow_nan=False,
            )

        if core_projection(left) != core_projection(right):
            raise ValueError(f"Core differs at row {left['row']}")
        if left["kind"] == "frame":
            if not right["counterfactual_tag"] or right["recorded_tag"] != left["tag"]:
                raise ValueError("missing counterfactual provenance")
            differences += int(left["phase2"] != right["phase2"])
            for label, record in (("observed", left), ("counterfactual", right)):
                outcomes[label][record["phase2"]["status"]] += 1
            paired_alarm[(left["phase2"]["status"] + "/" + right["phase2"]["status"])] += 1
    return {
        "warmup_rows": 256,
        "before_fork_state": initial,
        "paired_observations": 60,
        "observed_tag": wa["observed"],
        "counterfactual_tag": wb["replacement"],
        "start_timestamp": wa["start"],
        "phase2_status": outcomes,
        "phase2_status_pairs": paired_alarm,
        "core_mismatches": 0,
        "phase2_differing_rows": differences,
        "paths": {
            name: entry["execution_path"] for name, entry in a.host.integrity().items()
        },
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("observed")
    cli.add_argument("alternate")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        print(
            json.dumps(
                compare(args.observed, args.alternate, Path(temp) / "storage"),
                allow_nan=False,
            )
        )
