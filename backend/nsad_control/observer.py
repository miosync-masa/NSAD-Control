"""The NSAD adapter: the only module that calls the NSAD engine.

Access discipline (see ``docs/nsad_field_mapping.md``):

* **Tier A** - documented public API: ``fit_*_reference``, ``process_chunk``,
  ``notify_comm_loss``, ``flush``, ``operational_summary``,
  ``state_memory_bytes``, ``execution_info``, ``get_identity_fingerprint``,
  ``save_checkpoint`` / ``load_checkpoint`` and ``CausalRateTransformer``.
* **Tier B** - public (non-underscore) attributes of the fitted objects, read
  only: fitted decision boundaries and the cumulative work counters of the
  Stage 2 allocator.
* Private (underscore) attributes are never read, and nothing is ever written
  into an engine.  No observation mathematics is reimplemented here.
"""
from __future__ import annotations

import hashlib
import json
import pickle
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from lambda3_detector.gate2 import NSADStreamingEngine
from lambda3_detector.model_builder import (
    ReferenceFitConfig,
    fit_context_reference,
    fit_frozen_reference,
)
from lambda3_detector.preprocessing import CausalRateTransformer

from .jsonsafe import clean, integer, number

CORE = "core"
PHASE2 = "phase2"
ENGINES = (CORE, PHASE2)

#: Engine scorer class names and the six observer keys used by the interface.
SCORER_KEYS = {
    "StreamingJumpScorer": "jump",
    "StreamingGradualScorer": "gradual",
    "StreamingStructuralDriftScorer": "drift",
    "StreamingReconstructionScorer": "reconstruction",
    "StreamingKernelScorer": "kernel",
    "StreamingStructuralScorer": "structural",
}
#: The Gate 1 decision rule is ``binary = combined_score >= 1.0`` (NSAD, Gate 1).
GATE1_DECISION_BOUNDARY = 1.0
#: Stage ratios are normalised by their thresholds, so the boundary is 1.0.
GATE2_DECISION_BOUNDARY = 1.0
#: Integer work counts are recovered from fractions; refuse beyond this size.
_COUNTER_EXACT_LIMIT = 2_000_000


def scorer_key(name: str) -> str:
    return SCORER_KEYS.get(name, name)


@dataclass(frozen=True)
class Deployment:
    """The deployment manifest: everything a restore must agree with."""

    feature_names: tuple[str, ...]
    feature_kinds: dict[str, str]
    feature_units: dict[str, str]
    engine_feature_units: dict[str, str]
    sampling_interval: float
    rate_time_unit: float
    supported_tags: tuple[str, ...]
    comm_loss_gap_multiplier: float = 3.5
    #: Reference-fit settings.  Only ``K`` of the core differs from the defaults.
    core_fit: dict[str, Any] = field(default_factory=lambda: {"K": 3})
    phase2_fit: dict[str, Any] = field(default_factory=dict)

    def engine_config(self) -> dict[str, Any]:
        return {"expected_sampling_interval": float(self.sampling_interval),
                "comm_loss_gap_multiplier": float(self.comm_loss_gap_multiplier)}

    def new_rates(self) -> CausalRateTransformer:
        return CausalRateTransformer(
            feature_kinds=dict(self.feature_kinds),
            expected_sampling_interval=self.sampling_interval,
            comm_loss_gap_multiplier=self.comm_loss_gap_multiplier,
            rate_time_unit=self.rate_time_unit,
        )

    def describe(self) -> dict:
        return {
            "feature_names": list(self.feature_names),
            "feature_kinds": dict(self.feature_kinds),
            "feature_units": dict(self.feature_units),
            "engine_feature_units": dict(self.engine_feature_units),
            "sampling_interval": self.sampling_interval,
            "rate_time_unit": self.rate_time_unit,
            "supported_tags": list(self.supported_tags),
            "comm_loss_gap_multiplier": self.comm_loss_gap_multiplier,
            "core_fit": dict(self.core_fit),
            "phase2_fit": dict(self.phase2_fit),
            "engine_config": self.engine_config(),
        }


@dataclass
class References:
    core: Any
    phase2: Any
    info: dict


def fit_references(deployment: Deployment, values: np.ndarray, tags: list[str],
                   frame_ids: np.ndarray, timestamps: np.ndarray) -> References:
    """Fit both normal references from one contiguous healthy run."""
    started = time.perf_counter()
    rows = deployment.new_rates().process_chunk(
        values, feature_names=deployment.feature_names, timestamps=timestamps, frame_ids=frame_ids
    )
    # The first rate of a counter has no predecessor and is unobservable.
    reference = rows.values[1:]
    reference_tags = list(tags[1:])
    if not np.isfinite(reference).all():
        raise ValueError("the normal reference must be a finite contiguous run")
    core = fit_frozen_reference(reference, feature_names=deployment.feature_names,
                                config=ReferenceFitConfig(**deployment.core_fit))
    phase2 = fit_context_reference(reference, reference_tags, feature_names=deployment.feature_names,
                                   config=ReferenceFitConfig(**deployment.phase2_fit))
    counts: dict[str, int] = {}
    for tag in reference_tags:
        counts[tag] = counts.get(tag, 0) + 1
    info = {
        "reference_rows": int(len(reference)),
        "reference_tag_rows": counts,
        "reference_first_timestamp": float(timestamps[1]),
        "reference_last_timestamp": float(timestamps[-1]),
        "fit_seconds": round(time.perf_counter() - started, 3),
    }
    return References(core=core, phase2=phase2, info=info)


class ValidClock:
    """Maps an engine's valid-observation index back to the frame that carried it.

    The engine reports episodes on its internal valid-observation clock.  The
    adapter records which input frame advanced that clock so that the sampling
    time, the valid index and the return time can be shown as three clocks.
    """

    def __init__(self) -> None:
        self.frame_ids: list[int] = []
        self.timestamps: list[float | None] = []
        self.rows: list[int] = []

    def __len__(self) -> int:
        return len(self.frame_ids)

    def append(self, frame_id: int, timestamp: float | None, row: int) -> int:
        self.frame_ids.append(int(frame_id))
        self.timestamps.append(timestamp)
        self.rows.append(int(row))
        return len(self.frame_ids) - 1

    def locate(self, valid_index: Any) -> dict:
        """The frame for a valid index, or an explicit "not mappable" record."""
        if valid_index is None:
            return {"valid_index": None, "frame_id": None, "timestamp": None, "row": None}
        index = int(valid_index)
        if 0 <= index < len(self.frame_ids):
            return {"valid_index": index, "frame_id": self.frame_ids[index],
                    "timestamp": self.timestamps[index], "row": self.rows[index]}
        return {"valid_index": index, "frame_id": None, "timestamp": None, "row": None}

    def state(self) -> dict:
        return {"frame_ids": self.frame_ids, "timestamps": self.timestamps, "rows": self.rows}

    @classmethod
    def from_state(cls, state: dict) -> ValidClock:
        clock = cls()
        clock.frame_ids = [int(v) for v in state["frame_ids"]]
        clock.timestamps = list(state["timestamps"])
        clock.rows = [int(v) for v in state["rows"]]
        return clock


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class ObservationHost:
    """Owns the rate preprocessor and both engines for one equipment stream."""

    def __init__(self, deployment: Deployment, rates: CausalRateTransformer,
                 core: NSADStreamingEngine, phase2: ContextConditionedNSADEngine) -> None:
        self.deployment = deployment
        self.rates = rates
        self.engines: dict[str, Any] = {CORE: core, PHASE2: phase2}
        self.clocks: dict[str, ValidClock] = {CORE: ValidClock(), PHASE2: ValidClock()}
        self.clock_consistent: dict[str, bool] = {CORE: True, PHASE2: True}
        self._work: dict[str, dict[str, int]] = {name: self._work_counts(name) for name in ENGINES}

    # ------------------------------------------------------------------ build
    @classmethod
    def start(cls, deployment: Deployment, references: References) -> ObservationHost:
        config = deployment.engine_config()
        core = references.core.create_engine(**config)
        phase2 = ContextConditionedNSADEngine(references.phase2, **config)
        for name, engine in ((CORE, core), (PHASE2, phase2)):
            summary = engine.operational_summary()
            if not summary["reference_sufficient"]:
                raise ValueError(f"{name} reference is insufficient: {summary['reference_hold_reason']}")
        return cls(deployment, deployment.new_rates(), core, phase2)

    # --------------------------------------------------------------- counters
    def _work_counts(self, name: str) -> dict[str, int]:
        """Cumulative allocator work, from the public counters of ``engine.cusum``."""
        cusum = self.engines[name].cusum
        valid = int(cusum.cumulative_valid_frames)
        exact = valid < _COUNTER_EXACT_LIMIT
        return {
            "valid": valid,
            "stage2": round(cusum.cumulative_stage2_active_fraction * valid) if exact else -1,
            "audit": round(cusum.cumulative_extra_audit_fraction * valid) if exact else -1,
        }

    # ------------------------------------------------------------------- step
    def step(self, row: int, values: np.ndarray, tag: str, frame_id: int,
             timestamp: float) -> dict:
        """Feed one acquired frame to the preprocessor and both engines."""
        deployment = self.deployment
        raw = np.asarray(values, dtype=np.float64).reshape(1, -1)
        rate = self.rates.process_chunk(raw, feature_names=deployment.feature_names,
                                        timestamps=[timestamp], frame_ids=[frame_id])
        if tuple(rate.feature_names) != tuple(deployment.feature_names):
            raise RuntimeError("preprocessor changed the feature order")
        coordinates = {"frame_ids": rate.frame_ids, "timestamps": rate.timestamps}
        t0 = time.perf_counter()
        core_out = self.engines[CORE].process_chunk(rate.values, **coordinates)
        t1 = time.perf_counter()
        phase2_out = self.engines[PHASE2].process_chunk(rate.values, [tag], **coordinates)
        t2 = time.perf_counter()

        events: list[dict] = []
        for event in rate.comm_loss_events:
            events.append({"type": "comm_loss", "origin": "preprocessor", "form": "recovery_row",
                           "raw": clean(event)})
        views = {}
        for name, out in ((CORE, core_out), (PHASE2, phase2_out)):
            views[name] = self._view(name, out, row, frame_id, number(timestamp))
            events.extend(self._events(name, out))
        return {
            "row": int(row),
            "frame_id": int(frame_id),
            "timestamp": number(timestamp),
            "tag": str(tag),
            "raw": clean(raw[0]),
            "engine_input": clean(rate.values[0]),
            "preprocessor": {
                "observable": bool(rate.observable_mask[0]),
                "counter_reset": clean(rate.counter_reset_mask[0]),
            },
            CORE: views[CORE],
            PHASE2: views[PHASE2],
            "latency_ms": {CORE: round((t1 - t0) * 1e3, 4), PHASE2: round((t2 - t1) * 1e3, 4)},
            "events": events,
        }

    def _view(self, name: str, out: Any, row: int, frame_id: int, timestamp: float | None) -> dict:
        """One engine's observation of one frame, exactly as the engine returned it."""
        before = self._work[name]
        after = self._work_counts(name)
        self._work[name] = after
        observable = bool(out.observable_mask[0])
        advanced = after["valid"] - before["valid"]
        valid_index = None
        if advanced == 1:
            valid_index = self.clocks[name].append(frame_id, timestamp, row)
            if valid_index != after["valid"] - 1:
                self.clock_consistent[name] = False
        elif advanced != 0:
            self.clock_consistent[name] = False
        if advanced != int(observable):
            self.clock_consistent[name] = False
        counted = before["stage2"] >= 0 and after["stage2"] >= 0
        regime = integer(out.gate1_regimes[0])
        return {
            "status": str(out.operational_status[0]),
            "observable": observable,
            "hold": bool(out.hold_mask[0]),
            "normal_confirmed": bool(out.normal_confirmed_mask[0]),
            "valid_index": valid_index,
            "gate1": {
                "score": number(out.gate1_score[0]),
                "binary": bool(out.gate1_binary[0]) if observable else None,
                "unknown": bool(out.gate1_unknown_mask[0]) if observable else None,
                "regime": regime,
                "severity_margin": number(out.gate1_severity_margin[0]),
                "state": integer(out.gate1_state[0]),
                "scorers": {scorer_key(key): number(series[0])
                            for key, series in out.gate1_per_scorer.items()},
            },
            "gate2": {
                "stage1_ratio": number(out.stage1_ratio[0]),
                "stage2_ratio": number(out.realtime_stage2_ratio[0]),
                "realtime_ratio": number(out.realtime_ratio[0]),
                "flagged": bool(out.realtime_flagged[0]) if observable else None,
                "stage2_flagged": bool(out.realtime_stage2_flagged[0]) if observable else None,
                "audit_flagged": bool(out.realtime_audit_flagged[0]) if observable else None,
                "stabilized_regime": integer(out.stabilized_regimes[0]),
                "dominant_sensor": integer(out.dominant_sensor[0]),
                "dominant_sign": int(out.dominant_sign[0]) if observable else None,
                # Work done by the Stage 2 allocator while this frame was processed,
                # including causal look-back; ``None`` when it cannot be derived.
                "stage2_evaluations": (after["stage2"] - before["stage2"]) if counted else None,
                "audit_evaluations": (after["audit"] - before["audit"]) if counted else None,
            },
            "ledger": number(out.frozen_cumulative_ledger[0]),
            "in_candidate_episode": bool(out.in_candidate_episode_mask[0]),
            "in_notification_hold": bool(out.in_notification_hold_mask[0]),
        }

    # ----------------------------------------------------------------- events
    def _episode(self, name: str, record: Any, channel: str) -> dict:
        clock = self.clocks[name]
        body = clean(record)
        body["active_gate1_scorers"] = [scorer_key(k) for k in record.active_gate1_scorers]
        return {
            "type": "episode", "engine": name, "channel": channel,
            "key": f"{name}:{channel}:{int(record.episode_id)}",
            "start": clock.locate(record.start_frame),
            "end": clock.locate(record.end_frame),
            "diagnosis_available": record.spatial_verdict is not None,
            "record": body,
        }

    def _decision(self, name: str, decision: Any, channel: str) -> dict:
        clock = self.clocks[name]
        return {
            "type": "decision", "engine": name, "channel": channel,
            "key": f"{name}:{channel}:{int(decision.episode_id)}",
            "start": clock.locate(decision.start_frame),
            "end": clock.locate(decision.end_frame),
            "notification": clock.locate(decision.notification_frame),
            "emits_notification": bool(decision.emits_notification),
            "record": clean(decision),
        }

    def _events(self, name: str, out: Any) -> list[dict]:
        events: list[dict] = []
        for event in out.comm_loss_events:
            events.append({"type": "comm_loss", "origin": name, "form": "recovery_row",
                           "raw": clean(event)})
        for update in out.retrospective_updates:
            clock = self.clocks[name]
            events.append({
                "type": "retrospective_span", "engine": name,
                "start": clock.locate(update.start_valid_index),
                "end": clock.locate(update.end_valid_index),
                "decision": clock.locate(update.decision_valid_index),
                "is_extra_audit": bool(update.is_extra_audit),
                "stage2_ratio": clean(update.stage2_ratio_slice),
                "subslack_flagged": clean(update.subslack_flagged_slice),
            })
        events.extend(self._episode(name, r, "realtime") for r in out.diagnosed_episodes)
        events.extend(self._decision(name, d, "realtime") for d in out.lifecycle_decisions)
        events.extend(self._episode(name, r, "retrospective") for r in out.retrospective_v51_episodes)
        events.extend(self._decision(name, d, "retrospective") for d in out.retrospective_v51_decisions)
        return events

    def notify_comm_loss(self, timestamp: float, reason: str = "receiver_timeout") -> list[dict]:
        """Tell every layer that the receiver timed out; keep each returned record."""
        events = [{"type": "comm_loss", "origin": "preprocessor", "form": "explicit_notification",
                   "raw": clean(self.rates.notify_comm_loss(timestamp, reason=reason))}]
        for name in ENGINES:
            returned = self.engines[name].notify_comm_loss(timestamp, reason=reason)
            events.append({"type": "comm_loss", "origin": name, "form": "explicit_notification",
                           "raw": clean(returned)})
        return events

    def flush(self) -> list[dict]:
        """Finalise open episodes.  Called only at the end of a finite stream."""
        events: list[dict] = []
        for name in ENGINES:
            result = self.engines[name].flush()
            clock = self.clocks[name]
            for update in result.get("partial_block_retrospective_updates", []):
                events.append({
                    "type": "retrospective_span", "engine": name, "at_flush": True,
                    "start": clock.locate(update.start_valid_index),
                    "end": clock.locate(update.end_valid_index),
                    "decision": clock.locate(update.decision_valid_index),
                    "is_extra_audit": bool(update.is_extra_audit),
                    "stage2_ratio": clean(update.stage2_ratio_slice),
                    "subslack_flagged": clean(update.subslack_flagged_slice),
                })
            for record in result["realtime_episodes"]:
                events.append(dict(self._episode(name, record, "realtime"), at_flush=True))
            for decision in result["realtime_decisions"]:
                events.append(dict(self._decision(name, decision, "realtime"), at_flush=True))
            for record in result["retrospective_v51_episodes"]:
                events.append(dict(self._episode(name, record, "retrospective"), at_flush=True))
            for decision in result["retrospective_v51_decisions"]:
                events.append(dict(self._decision(name, decision, "retrospective"), at_flush=True))
        return events

    # --------------------------------------------------------------- snapshot
    def boundaries(self) -> dict:
        """Fitted decision boundaries, read from public fitted attributes (Tier B)."""
        core_det = self.engines[CORE].gate1.det
        bundle = self.engines[PHASE2].bundle
        names = [scorer_key(n) for n in self.engines[PHASE2].scorer_names]
        phase2_thresholds = {}
        for regime in range(int(bundle.total_composite_regimes)):
            phase2_thresholds[str(regime)] = {
                key: (number(bundle.thr_matrix[regime, j]) if bool(bundle.thr_valid[regime, j]) else None)
                for j, key in enumerate(names)
            }
        return {
            "gate1_decision_boundary": GATE1_DECISION_BOUNDARY,
            "gate2_decision_boundary": GATE2_DECISION_BOUNDARY,
            CORE: {
                "regimes": int(core_det.K_eff),
                "scorer_thresholds": {
                    str(regime): {scorer_key(k): number(v) for k, v in table.items()}
                    for regime, table in core_det.thresholds_per_regime.items()
                },
                "combined_tau": {str(k): number(v) for k, v in core_det.combined_tau.items()},
                "likelihood_floor": number(core_det.ll_floor),
            },
            PHASE2: {
                "regimes": int(bundle.total_composite_regimes),
                "scorer_thresholds": phase2_thresholds,
                "combined_tau": {str(i): number(v) for i, v in enumerate(bundle.combined_tau)},
                "regime_to_tag": {str(k): str(v) for k, v in bundle.composite_regime_to_tag.items()},
                "likelihood_floor": {tag: number(model.ll_floor)
                                     for tag, model in bundle.supported_contexts.items()},
                "arm": str(bundle.arm_name),
            },
        }

    def integrity(self) -> dict:
        """Identity fingerprints, execution route and dynamic state size."""
        result = {}
        for name in ENGINES:
            engine = self.engines[name]
            info = engine.execution_info
            result[name] = {
                "fingerprint": clean(engine.get_identity_fingerprint()),
                "execution_path": str(info["path"]),
                "execution_reason": str(info["reason"]),
                "environment": clean(info["environment"]),
                "state_memory_bytes": int(engine.state_memory_bytes()),
                "valid_clock_consistent": self.clock_consistent[name],
            }
        return result

    def summaries(self) -> dict:
        return {name: clean(self.engines[name].operational_summary()) for name in ENGINES}

    # ------------------------------------------------------------ persistence
    def save(self, directory: Path, *, clock_ref=None) -> dict:
        """Save the preprocessor and both engines against the same input position."""
        directory.mkdir(parents=True, exist_ok=True)
        digests = {
            "core.ckpt": self.engines[CORE].save_checkpoint(directory / "core.ckpt"),
            "phase2.ckpt": self.engines[PHASE2].save_checkpoint(directory / "phase2.ckpt"),
        }
        (directory / "rates.pkl").write_bytes(pickle.dumps(self.rates.get_state()))
        state = {
            **({"clock_ref": clock_ref} if clock_ref is not None else
               {"clocks": {name: self.clocks[name].state() for name in ENGINES}}),
            "clock_consistent": dict(self.clock_consistent),
        }
        (directory / "adapter.json").write_text(json.dumps(state), encoding="utf-8")
        files = {}
        for name in ("core.ckpt", "phase2.ckpt", "rates.pkl", "adapter.json"):
            path = directory / name
            files[name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
            if name in digests:
                files[name]["nsad_payload_sha256"] = digests[name]
        return files

    @classmethod
    def load(cls, deployment: Deployment, directory: Path, files: dict, *, index=None) -> ObservationHost:
        """Restore from a trusted local directory after checking every file hash."""
        for name, expected in files.items():
            path = directory / name
            if not path.is_file() or sha256_file(path) != expected["sha256"]:
                raise ValueError(f"checkpoint file {name} is missing or does not match its manifest")
        config = deployment.engine_config()
        core = NSADStreamingEngine.load_checkpoint(
            directory / "core.ckpt",
            expected_feature_names=deployment.feature_names,
            expected_config=config,
        )
        phase2 = ContextConditionedNSADEngine.load_checkpoint(
            directory / "phase2.ckpt",
            expected_feature_names=deployment.feature_names,
            expected_supported_contexts=deployment.supported_tags,
            expected_config=config,
        )
        rates = deployment.new_rates()
        rates.set_state(pickle.loads((directory / "rates.pkl").read_bytes()))
        host = cls(deployment, rates, core, phase2)
        state = json.loads((directory / "adapter.json").read_text(encoding="utf-8"))
        if index is None:
            host.clocks = {name: ValidClock.from_state(state["clocks"][name]) for name in ENGINES}
        else:
            if state.get("clock_ref") != index.reference():
                raise ValueError("auto clock prefix mismatch")
            host.clocks = index.clocks
        host.clock_consistent = {name: bool(state["clock_consistent"][name]) for name in ENGINES}
        for name in ENGINES:
            if len(host.clocks[name]) != host._work[name]["valid"]:
                host.clock_consistent[name] = False
        return host
