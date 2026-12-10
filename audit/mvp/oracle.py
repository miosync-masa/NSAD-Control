"""Compare a real Control HTTP server against NSAD called directly.

Reuse only the deterministic input fixtures. Fit and call NSAD without Control's
observation, session, clock, serialization or incident code.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import hashlib
import json
import math
import time
from pathlib import Path

import httpx
import numpy as np
from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from lambda3_detector.model_builder import (
    ReferenceFitConfig,
    fit_context_reference,
    fit_frozen_reference,
)
from lambda3_detector.preprocessing import CausalRateTransformer
from nsad_control import synthetic
from nsad_control.scenarios import SCENARIOS

ENGINE_SETTINGS = {"expected_sampling_interval": 1.0, "comm_loss_gap_multiplier": 3.5}
SCORERS = dict(
    zip(
        (
            "StreamingJumpScorer",
            "StreamingGradualScorer",
            "StreamingStructuralDriftScorer",
            "StreamingReconstructionScorer",
            "StreamingKernelScorer",
            "StreamingStructuralScorer",
        ),
        ("jump", "gradual", "drift", "reconstruction", "kernel", "structural"),
        strict=True,
    )
)
GATE1 = {
    "score": "gate1_score",
    "binary": "gate1_binary",
    "unknown": "gate1_unknown_mask",
    "regime": "gate1_regimes",
    "severity_margin": "gate1_severity_margin",
    "state": "gate1_state",
}
GATE2 = {
    "stage1_ratio": "stage1_ratio",
    "stage2_ratio": "realtime_stage2_ratio",
    "realtime_ratio": "realtime_ratio",
    "flagged": "realtime_flagged",
    "stage2_flagged": "realtime_stage2_flagged",
    "audit_flagged": "realtime_audit_flagged",
    "stabilized_regime": "stabilized_regimes",
    "dominant_sensor": "dominant_sensor",
    "dominant_sign": "dominant_sign",
}
WORK = ("cumulative_stage2_eval_frames", "cumulative_extra_audit_frames")
AXES = ("location", "variance", "coupling", "temporal")


def plain(value):
    if isinstance(value, np.ndarray):
        return plain(value.tolist())
    if isinstance(value, np.generic):
        return plain(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if dataclasses.is_dataclass(value):
        return plain(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def canonical(value):
    # Decimal JSON round-trips every finite float and distinguishes signed zero.
    return json.dumps(
        plain(value), sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def strict_json(text):
    def invalid(value):
        raise ValueError(f"Non-JSON numeric constant: {value}")

    return json.loads(text, parse_constant=invalid)


def transformer():
    return CausalRateTransformer(
        feature_kinds=synthetic.FEATURE_KINDS,
        rate_time_unit=3600.0,
        **ENGINE_SETTINGS,
    )


def reference_models():
    reference = synthetic.reference_trace()
    rates = transformer().process_chunk(
        reference.values,
        feature_names=synthetic.FEATURE_NAMES,
        frame_ids=reference.frame_ids,
        timestamps=reference.timestamps,
    )
    assert np.isfinite(rates.values[1:]).all()
    return (
        fit_frozen_reference(
            rates.values[1:],
            feature_names=synthetic.FEATURE_NAMES,
            config=ReferenceFitConfig(K=3),
        ),
        fit_context_reference(
            rates.values[1:], reference.tags[1:], feature_names=synthetic.FEATURE_NAMES
        ),
    )


def boundaries(engines):
    core = engines["core"].gate1.det
    phase = engines["phase2"]
    model = phase.bundle
    return {
        "gate1_decision_boundary": 1.0,
        "gate2_decision_boundary": 1.0,
        "core": {
            "regimes": core.K_eff,
            "scorer_thresholds": {
                r: {SCORERS[k]: v for k, v in thresholds.items()}
                for r, thresholds in core.thresholds_per_regime.items()
            },
            "combined_tau": core.combined_tau,
            "likelihood_floor": core.ll_floor,
        },
        "phase2": {
            "regimes": model.total_composite_regimes,
            "scorer_thresholds": {
                r: {
                    SCORERS[k]: th if valid else None
                    for k, th, valid in zip(
                        phase.scorer_names, ths, valids, strict=True
                    )
                }
                for r, (ths, valids) in enumerate(
                    zip(model.thr_matrix, model.thr_valid, strict=True)
                )
            },
            "combined_tau": dict(enumerate(model.combined_tau)),
            "regime_to_tag": model.composite_regime_to_tag,
            "likelihood_floor": {
                tag: t.ll_floor for tag, t in model.supported_contexts.items()
            },
            "arm": model.arm_name,
        },
    }


class Comparison:
    def __init__(self):
        self.checked = collections.Counter()
        self.mismatches = collections.Counter()
        self.examples = {}

    def check(self, kind, actual, expected, row=None):
        self.checked[kind] += 1
        if canonical(actual) != canonical(expected):
            self.mismatches[kind] += 1
            self.examples.setdefault(
                kind, {"row": row, "expected": plain(expected), "actual": plain(actual)}
            )


def gate(out, mapping, *, scorers=False):
    observed = bool(out.observable_mask[0])
    projected = {}
    for label, attribute in mapping.items():
        value = getattr(out, attribute)[0]
        if (
            label in ("regime", "state", "stabilized_regime", "dominant_sensor")
            and value == -1
        ):
            value = None
        if label in ("binary", "unknown", "flagged", "stage2_flagged", "audit_flagged"):
            value = bool(value) if observed else None
        if not observed and label == "dominant_sign":
            value = None
        projected[label] = value
    if scorers:
        projected["scorers"] = {
            SCORERS[key]: series[0] for key, series in out.gate1_per_scorer.items()
        }
    return projected


def compare_event_batch(check, actual, expected, row):
    # Compare each event fully, preserving its order. UI-only records are checked separately.
    relevant = [
        event for event in actual if event["type"] not in ("tag_switch", "incident")
    ]
    check.check("raw_event_count", len(relevant), len(expected), row)
    for a, b in zip(relevant, expected):
        check.check("event_" + b["type"], a, b, row)


def engine_events(name, clock, output, *, final):
    def time_of(index):
        if index is None:
            return dict.fromkeys(("valid_index", "frame_id", "timestamp", "row"))
        index = int(index)
        location = clock[index] if 0 <= index < len(clock) else (None, None, None)
        return dict(
            zip(
                ("valid_index", "frame_id", "timestamp", "row"),
                (index, *location),
                strict=True,
            )
        )

    if final:
        batches = (
            output["realtime_episodes"],
            output["realtime_decisions"],
            output["retrospective_v51_episodes"],
            output["retrospective_v51_decisions"],
        )
        notifications = output["realtime_emitted_notifications"]
        spans = output.get("partial_block_retrospective_updates", ())
        events = []
    else:
        batches = (
            output.diagnosed_episodes,
            output.lifecycle_decisions,
            output.retrospective_v51_episodes,
            output.retrospective_v51_decisions,
        )
        notifications = output.emitted_notifications
        spans = output.retrospective_updates
        events = [
            outage(name, "recovery_row", event) for event in output.comm_loss_events
        ]

    assert canonical(notifications) == canonical(
        [item for item in batches[1] if item.emits_notification]
    )
    for span in spans:
        events.append(
            {
                "type": "retrospective_span",
                "engine": name,
                "is_extra_audit": span.is_extra_audit,
                "start": time_of(span.start_valid_index),
                "end": time_of(span.end_valid_index),
                "decision": time_of(span.decision_valid_index),
                "stage2_ratio": span.stage2_ratio_slice,
                "subslack_flagged": span.subslack_flagged_slice,
            }
        )
    for records, kind, channel in zip(
        batches,
        ("episode", "decision", "episode", "decision"),
        ("realtime", "realtime", "retrospective", "retrospective"),
        strict=True,
    ):
        for record in records:
            body = plain(record)
            event = {
                "type": kind,
                "engine": name,
                "channel": channel,
                "key": f"{name}:{channel}:{record.episode_id}",
                "record": body,
                "start": time_of(record.start_frame),
                "end": time_of(record.end_frame),
            }
            if kind == "episode":
                body["active_gate1_scorers"] = [
                    SCORERS.get(value, value) for value in body["active_gate1_scorers"]
                ]
                event["diagnosis_available"] = record.spatial_verdict is not None
            else:
                event.update(
                    emits_notification=record.emits_notification,
                    notification=time_of(record.notification_frame),
                )
            events.append(event)
    if final:
        for event in events:
            event["at_flush"] = True
    return events


def outage(layer, form, event):
    return {"type": "comm_loss", "origin": layer, "form": form, "raw": event}


def check_incidents(check, records):
    groups = collections.defaultdict(list)
    for record in records:
        for event in record["events"]:
            if event["type"] == "comm_loss":
                raw = event["raw"]
                watermark = raw.get(
                    "previous_timestamp",
                    raw.get("prev_timestamp", raw.get("last_valid_timestamp")),
                )
                groups[event["origin"], watermark].append(
                    (record["row"], event["form"])
                )
    final = {}
    for record in records:
        for event in record["events"]:
            if event["type"] == "incident":
                data = event["incident"]
                final[data["origin"], data["watermark"]] = data
    check.check("incident_groups", sorted(final), sorted(groups))
    for key, members in groups.items():
        info = final[key]
        check.check(
            "incident_events",
            [
                info["first_row"],
                info["last_row"],
                info["raw_events"],
                info["recovery_rows"],
                info["confirmed_resumed"],
            ],
            [
                members[0][0],
                members[-1][0],
                len(members),
                sum(form == "recovery_row" for _, form in members),
                members[-1][1] == "recovery_row",
            ],
        )
    return collections.Counter(origin for origin, _ in groups)


def verify(scenario, records, meta, models, required_route):
    check = Comparison()
    trace = scenario.trace()
    processor = transformer()
    engines = {
        "core": models[0].create_engine(**ENGINE_SETTINGS),
        "phase2": ContextConditionedNSADEngine(models[1], **ENGINE_SETTINGS),
    }
    clock = {name: [] for name in engines}
    work = {
        name: [engine.cusum.get_state()[key] for key in WORK]
        for name, engine in engines.items()
    }
    check.check("finite_end_length", len(records), len(trace) + 1)
    check.check("boundaries", meta["boundaries"], boundaries(engines))
    for name, engine in engines.items():
        check.check(
            "actual_route",
            meta["integrity"][name]["execution_path"],
            engine.execution_info["path"],
        )
        check.check("eligible_route", engine.execution_info["path"], required_route)
        check.check(
            "fitted_fingerprint",
            meta["integrity"][name]["fingerprint"],
            engine.get_identity_fingerprint(),
        )
    latest_tag = None
    last_switch = None
    previous_delivered = -1
    reconstructed = collections.Counter()
    data_digest = hashlib.sha256()
    counts = collections.Counter()
    for row, record in enumerate(records):
        check.check(
            "ordered_identity",
            [record["row"], record["seq"], record["epoch_id"], record["origin"]],
            [row, row, 0, "synthetic"],
            row,
        )
        assert record["returned_wall_utc"].endswith("Z")
        expected = []
        if row == len(trace):
            check.check("finite_end", record["kind"], "end", row)
            for name, engine in engines.items():
                expected.extend(
                    engine_events(name, clock[name], engine.flush(), final=True)
                )
        elif any(start <= row < end for start, end in scenario.outages):
            check.check(
                "lost_not_observed",
                [record["kind"], record.get("core"), record.get("phase2")],
                ["lost", None, None],
                row,
            )
            distance = row - previous_delivered
            if distance >= 4 and (distance - 4) % 15 == 0:
                args = (float(trace.timestamps[row]), "receiver_timeout")
                for name, source in (("preprocessor", processor), *engines.items()):
                    expected.append(
                        outage(
                            name,
                            "explicit_notification",
                            source.notify_comm_loss(args[0], reason=args[1]),
                        )
                    )
        else:
            previous_delivered = row
            coordinates = {
                "timestamps": trace.timestamps[row : row + 1],
                "frame_ids": trace.frame_ids[row : row + 1],
            }
            raw = trace.values[row : row + 1]
            tag = trace.tags[row]
            frame_id, timestamp = trace.frame_ids[row], trace.timestamps[row]
            rate = processor.process_chunk(
                raw, feature_names=synthetic.FEATURE_NAMES, **coordinates
            )
            check.check(
                "input",
                [
                    record["frame_id"],
                    record["timestamp"],
                    record["tag"],
                    record["raw"],
                    record["engine_input"],
                    record["preprocessor"],
                ],
                [
                    frame_id,
                    timestamp,
                    tag,
                    raw[0],
                    rate.values[0],
                    {
                        "observable": rate.observable_mask[0],
                        "counter_reset": rate.counter_reset_mask[0],
                    },
                ],
                row,
            )
            expected.extend(
                outage("preprocessor", "recovery_row", event)
                for event in rate.comm_loss_events
            )
            supported = tag in models[1].supported_contexts
            if supported and latest_tag not in (None, tag):
                last_switch = row
            if supported:
                latest_tag = tag
            age = None if last_switch is None else row - last_switch
            check.check(
                "tag_window",
                [
                    record["tag_supported"],
                    record["rows_since_supported_switch"],
                    record["in_transition_window"],
                ],
                [supported, age, age is not None and age < 60],
                row,
            )
            for name, engine in engines.items():
                args = () if name == "core" else ([tag],)
                out = engine.process_chunk(rate.values, *args, **coordinates)
                check.check(
                    f"{name}_returned_coordinates",
                    [out.frame_ids[0], out.timestamps[0]],
                    [frame_id, timestamp],
                    row,
                )
                view = record[name]
                observed = bool(out.observable_mask[0])
                index = len(clock[name]) if observed else None
                if observed:
                    clock[name].append((frame_id, timestamp, row))
                check.check(
                    f"{name}_status_clock_ledger",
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
                        observed,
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
                    f"{name}_gate1", view["gate1"], gate(out, GATE1, scorers=True), row
                )
                g2 = gate(out, GATE2)
                state = engine.cusum.get_state()
                new = [state[key] for key in WORK]
                increments = [a - b for a, b in zip(new, work[name], strict=True)]
                g2.update(
                    stage2_evaluations=increments[0], audit_evaluations=increments[1]
                )
                check.check(f"{name}_gate2", view["gate2"], g2, row)
                work[name] = new
                if observed:
                    slots = np.flatnonzero(state["ring_t"] == index)
                    executed = bool(state["ring_rt_hist_eval"][slots[0]])
                    if executed != (increments[0] > 0):
                        reconstructed[f"{name}: evaluations differ from row flag"] += 1
                    if increments[0] > 0 and out.realtime_stage2_ratio[0] == 0.0:
                        reconstructed[f"{name}: evaluated zero"] += 1
                    if increments[0] == 0:
                        reconstructed[f"{name}: no new whitenings"] += 1
                expected.extend(engine_events(name, clock[name], out, final=False))
                counts[f"{name}:{out.operational_status[0]}"] += 1
        compare_event_batch(check, record["events"], expected, row)
        for event in expected:
            if event["type"] == "decision" and event["emits_notification"]:
                counts[f"{event['engine']}:{event['channel']}:notify"] += 1
            if event["type"] == "episode" and event["record"]["spatial_verdict"]:
                for axis in AXES:
                    for path in ("path_a_z", "path_b_z"):
                        if any(
                            key.startswith(axis)
                            for key in (
                                event["record"]["spatial_verdict"].get(path) or {}
                            )
                        ):
                            counts[f"diagnosis:{path}:{axis}"] += 1
        stable = {
            k: v
            for k, v in record.items()
            if k not in {"returned_wall_utc", "latency_ms"}
        }
        data_digest.update(canonical(stable).encode() + b"\n")
    incidents = check_incidents(check, records)
    return {
        "rows": len(records),
        "checks": check.checked,
        "mismatches": check.mismatches,
        "first_mismatch": check.examples,
        "observations": counts,
        "incidents": incidents,
        "B_C_count_evidence": reconstructed,
        "observations_sha256": data_digest.hexdigest(),
    }


def run(client, requested):
    def request(method, path, **kwargs):
        response = client.request(method, path, **kwargs)
        response.raise_for_status()
        return strict_json(response.text)

    models = reference_models()
    results = {}
    for name, scenario in SCENARIOS.items():
        request("POST", "/api/session/start", json={"scenario": name})
        meta = request("GET", "/api/session/meta")
        request("POST", "/api/session/play", json={"speed": 0})
        for _ in range(2400):
            if request("GET", "/api/session")["session"]["finished"]:
                break
            time.sleep(0.05)
        else:
            raise TimeoutError(name)
        response = client.get("/api/export/records.jsonl")
        response.raise_for_status()
        records = [strict_json(line) for line in response.text.splitlines()]
        results[name] = verify(scenario, records, meta, models, requested)
        print(name, len(records), dict(results[name]["mismatches"]), flush=True)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("route", choices=["Standard", "Optimized"])
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    with httpx.Client(base_url=options.url, timeout=120, trust_env=False) as client:
        results = run(client, options.route)
    options.output.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
