"""Run the unchanged PR #2 oracle against both revisions in one numerical environment."""

import argparse
import collections
import copy
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx

AUDIT_ORACLE_SHA256 = "90605e85846cd55b500d9ff792651fdb57c8b52cf40e7a07e86bf71ae6c5fead"
EXPECTED_GATE2 = {
    ("checkpoint_restart", "core", 640),
    ("checkpoint_restart", "phase2", 640),
    ("full_tour", "core", 672),
    ("full_tour", "core", 1561),
    ("full_tour", "phase2", 432),
    ("full_tour", "phase2", 1571),
}


def capture(oracle, url, scenario):
    with httpx.Client(base_url=url, trust_env=False, timeout=120) as client:
        oracle_start = client.post("/api/session/start", json={"scenario": scenario})
        oracle_start.raise_for_status()
        meta = client.get("/api/session/meta").raise_for_status().json()
        client.post("/api/session/play", json={"speed": 0}).raise_for_status()
        deadline = time.monotonic() + 120
        while (
            not client.get("/api/session")
            .raise_for_status()
            .json()["session"]["finished"]
        ):
            if time.monotonic() > deadline:
                raise TimeoutError(scenario)
            time.sleep(0.08)
        response = client.get("/api/export/records.jsonl").raise_for_status()
        return meta, [oracle.strict_json(line) for line in response.text.splitlines()]


def compare_revisions(oracle, before, after):
    assert len(before) == len(after)
    differences = collections.Counter()
    for a, modified in zip(before, after, strict=True):
        b = copy.deepcopy(modified)
        # Only the two wall measurements already excluded in PR #2.
        for r in (a, b):
            r.pop("latency_ms", None)
            r.pop("returned_wall_utc", None)
        for old, new in zip(a["events"], b["events"], strict=True):
            if new["type"] != "incident":
                continue
            old_info = old["incident"]
            info = new["incident"]
            basis = info.pop("dropped_frames_basis")
            differences["basis_added"] += 1
            if info["confirmed_resumed"]:
                assert basis == (
                    "frame_id_gap"
                    if info["origin"] == "preprocessor"
                    else "engine_estimate"
                )
            else:
                assert basis == "elapsed_time_estimate"
            assert info["dropped_frames_is_estimate"] is (basis != "frame_id_gap")
            if (
                info["dropped_frames_is_estimate"]
                != old_info["dropped_frames_is_estimate"]
            ):
                assert (
                    basis == "engine_estimate"
                    and old_info["dropped_frames_is_estimate"] is False
                )
                differences["estimate_flag_corrected"] += 1
                info["dropped_frames_is_estimate"] = False
        assert oracle.canonical(a) == oracle.canonical(b), (a["row"], a, b)
    return dict(differences)


def stage2(records, scenario):
    actual = []
    for row in records:
        if row["kind"] != "frame":
            continue
        for engine in ("core", "phase2"):
            view = row[engine]
            payload = view["gate2"]
            ratio = payload["stage2_ratio"]
            if view["observable"] and payload["stage2_evaluations"] == 0 and ratio > 0:
                spans = [
                    event
                    for event in row["events"]
                    if event["type"] == "retrospective_span"
                    and event["engine"] == engine
                ]
                assert spans
                actual.append(
                    {
                        "scenario": scenario,
                        "engine": engine,
                        "row": row["row"],
                        "valid_index": view["valid_index"],
                        "ratio_hex": ratio.hex(),
                        "retrospective_spans": len(spans),
                        **payload,
                    }
                )
    return actual


def exercise(oracle, baseline, candidate, route):
    models = oracle.reference_models()
    result = {"route": route, "scenarios": {}, "stage2": []}
    for name, scenario in oracle.SCENARIOS.items():
        a_meta, before = capture(oracle, baseline, name)
        b_meta, after = capture(oracle, candidate, name)
        baseline_check = oracle.verify(scenario, before, a_meta, models, route)
        candidate_check = oracle.verify(scenario, after, b_meta, models, route)
        # The old oracle is the source of acceptance, including actual execution path.
        assert not baseline_check["mismatches"], baseline_check["first_mismatch"]
        assert not candidate_check["mismatches"], candidate_check["first_mismatch"]
        assert baseline_check["checks"] == candidate_check["checks"]
        assert stage2(before, name) == stage2(after, name)
        result["stage2"].extend(stage2(after, name))
        result["scenarios"][name] = {
            "baseline": baseline_check,
            "candidate": candidate_check,
            "m02_only_differences": compare_revisions(oracle, before, after),
        }
        print(
            name,
            len(after),
            result["scenarios"][name]["m02_only_differences"],
            flush=True,
        )
    assert {
        (r["scenario"], r["engine"], r["row"]) for r in result["stage2"]
    } == EXPECTED_GATE2
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("oracle", type=Path, help="PR #2 audit/mvp/oracle.py")
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    assert (
        hashlib.sha256(options.oracle.read_bytes()).hexdigest() == AUDIT_ORACLE_SHA256
    )
    sys.path.insert(0, str(options.oracle.resolve().parent))
    import oracle

    output = exercise(oracle, options.baseline, options.candidate, options.route)
    options.output.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
