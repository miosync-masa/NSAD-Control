"""One monitored stream: ordered input, engine state, timeline and checkpoints.

The backend is the single owner of input order and engine state.  The timeline
is indexed by source row (``seq == row``); every source row yields exactly one
record, either an observed ``frame`` or a ``lost`` row of a communication
outage.  All processing here is synchronous and deterministic: for a given
scenario and list of outage intervals the records do not depend on playback
speed, on how many clients are connected, or on how often a client reconnects.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from . import synthetic as syn
from .incidents import IncidentLedger
from .jsonsafe import dumps
from .observer import (
    CORE,
    ENGINES,
    PHASE2,
    Deployment,
    ObservationHost,
    References,
    fit_references,
    sha256_file,
)
from .provenance import nsad_provenance
from .scenarios import SCENARIOS, Scenario

CHECKPOINT_FORMAT = "nsad_control_checkpoint_v1"
AUTO_CHECKPOINT_ROWS = 200
#: The receiver notifies once the silence exceeds the outage threshold, then
#: repeats the heartbeat notification at this period (rows).
HEARTBEAT_PERIOD_ROWS = 15
#: Rows after a supported command switch that are tallied as a transition window.
TRANSITION_WINDOW_ROWS = 60
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def synthetic_deployment() -> Deployment:
    return Deployment(
        feature_names=syn.FEATURE_NAMES,
        feature_kinds=dict(syn.FEATURE_KINDS),
        feature_units=dict(syn.FEATURE_UNITS),
        engine_feature_units=dict(syn.ENGINE_FEATURE_UNITS),
        sampling_interval=syn.SAMPLING_INTERVAL,
        rate_time_unit=syn.RATE_TIME_UNIT,
        supported_tags=syn.SUPPORTED_TAGS,
    )


def trace_digest(trace: syn.PlantTrace) -> str:
    """Fingerprint of an input stream, so a restore can prove it replays the same data."""
    digest = hashlib.sha256()
    digest.update(np.ascontiguousarray(trace.values, dtype=np.float64).tobytes())
    digest.update(np.ascontiguousarray(trace.frame_ids, dtype=np.int64).tobytes())
    digest.update(np.ascontiguousarray(trace.timestamps, dtype=np.float64).tobytes())
    digest.update("\n".join(trace.tags).encode("utf-8"))
    return digest.hexdigest()


def safe_id(value: str) -> str:
    if not _ID_PATTERN.match(value):
        raise ValueError("identifiers may contain only letters, digits, '.', '_' and '-'")
    return value


def child_dir(root: Path, name: str) -> Path:
    """A directory strictly inside ``root``; rejects any path escape."""
    path = (root / safe_id(name)).resolve()
    if root.resolve() not in path.parents:
        raise ValueError("path escapes the trusted storage root")
    return path


class Session:
    """Deterministic stream state.  Not thread-safe: the runner serialises access."""

    def __init__(self, scenario: Scenario, storage: Path, *, session_id: str,
                 deployment: Deployment, references: References | None,
                 host: ObservationHost, epoch_id: int = 0) -> None:
        self.scenario = scenario
        self.storage = storage
        self.session_id = session_id
        self.deployment = deployment
        self._references = references
        self.host = host
        self.epoch_id = epoch_id
        self.trace = scenario.trace()
        self.stream_digest = trace_digest(self.trace)
        self.reference_digest = trace_digest(syn.reference_trace())
        self.rows = len(self.trace)
        self.threshold_rows = self._timeout_rows()

        self.rev = 0
        #: ``(rev, first_row_that_changed)`` for every timeline rewind.
        self.rewinds: list[tuple[int, int]] = []
        self.next_row = 0
        self.finished = False
        self.records: list[dict] = []
        self.control_log: list[dict] = []
        #: Outage intervals ``[first_lost_row, first_delivered_row | None, source]``.
        self.outages: list[list[Any]] = [[a, b, "scenario"] for a, b in scenario.outages]
        self.auto_checkpoints: dict[int, dict] = {}
        self.pending_continuity: dict[str, float] = {}
        self.restored_from: dict | None = None
        self.created_utc = utc_now()
        self._reset_derived()
        self.session_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ construction
    @classmethod
    def start(cls, scenario_id: str, storage: Path) -> Session:
        scenario = SCENARIOS[scenario_id]
        deployment = synthetic_deployment()
        references = _fit_synthetic_references(deployment)
        host = ObservationHost.start(deployment, references)
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        session = cls(scenario, storage, session_id=f"{scenario.id}-{stamp}",
                      deployment=deployment, references=references, host=host)
        session.log_control("session_started", scenario=scenario.id)
        return session

    @property
    def session_dir(self) -> Path:
        return child_dir(self.storage / "sessions", self.session_id)

    @property
    def stream_id(self) -> str:
        return f"{self.scenario.origin}:{self.scenario.id}:seed{self.scenario.seed}"

    def references(self) -> References:
        """Normal references, refitted deterministically when first needed after a restore."""
        if self._references is None:
            self._references = _fit_synthetic_references(self.deployment)
        return self._references

    def _timeout_rows(self) -> int:
        """First silent row count at which the elapsed time exceeds the outage threshold."""
        threshold = self.deployment.comm_loss_gap_multiplier * self.deployment.sampling_interval
        return int(np.floor(threshold / self.deployment.sampling_interval)) + 1

    # ----------------------------------------------------------------- derived
    def _reset_derived(self) -> None:
        self.incidents = {name: IncidentLedger(name, self.deployment.sampling_interval)
                          for name in ("preprocessor", CORE, PHASE2)}
        self.tallies = {
            "rows_delivered": 0, "rows_lost": 0,
            CORE: {"status": {}, "normal_confirmed": 0, "notifications": 0, "episodes": 0},
            PHASE2: {"status": {}, "normal_confirmed": 0, "notifications": 0, "episodes": 0,
                     "transition_window_alarm_rows": 0, "steady_alarm_rows": 0,
                     "transition_window_rows": 0, "steady_rows": 0},
        }
        self._last_tag: str | None = None
        self._last_supported_tag: str | None = None
        self._last_switch_row: int | None = None
        self._last_delivered_row: int | None = None

    def _absorb(self, record: dict, *, annotate: bool) -> None:
        """Update integrator-side accounting; with ``annotate`` add derived events."""
        derived: list[dict] = []
        row = record["row"]
        if record["kind"] == "lost":
            self.tallies["rows_lost"] += 1
        elif record["kind"] == "frame":
            self.tallies["rows_delivered"] += 1
            self._last_delivered_row = row
            tag = record["tag"]
            supported = tag in self.deployment.supported_tags
            if self._last_tag is not None and tag != self._last_tag:
                derived.append({"type": "tag_switch", "origin": "control", "from": self._last_tag,
                                "to": tag, "supported": supported,
                                "previous_supported": self._last_supported_tag})
            if supported:
                if self._last_supported_tag is not None and tag != self._last_supported_tag:
                    self._last_switch_row = row
                self._last_supported_tag = tag
            self._last_tag = tag
            since = None if self._last_switch_row is None else row - self._last_switch_row
            in_window = since is not None and since < TRANSITION_WINDOW_ROWS
            if annotate:
                record["tag_supported"] = supported
                record["rows_since_supported_switch"] = since
                record["in_transition_window"] = in_window
            for name in ENGINES:
                view = record[name]
                tally = self.tallies[name]
                tally["status"][view["status"]] = tally["status"].get(view["status"], 0) + 1
                tally["normal_confirmed"] += int(view["normal_confirmed"])
            phase2 = record[PHASE2]
            if phase2["observable"]:
                alarm = phase2["status"] == "OBSERVED_ALARM"
                side = "transition_window" if in_window else "steady"
                self.tallies[PHASE2][f"{side}_rows"] += 1
                self.tallies[PHASE2][f"{side}_alarm_rows"] += int(alarm)
        for event in record["events"]:
            if event["type"] == "comm_loss":
                incident = self.incidents[event["origin"]].absorb(event, row)
                if annotate:
                    derived.append({"type": "incident", "origin": event["origin"], "incident": incident})
            elif event["type"] == "episode" and event["channel"] == "realtime":
                self.tallies[event["engine"]]["episodes"] += 1
            elif event["type"] == "decision" and event["channel"] == "realtime" and event["emits_notification"]:
                self.tallies[event["engine"]]["notifications"] += 1
        if annotate:
            record["events"].extend(derived)

    def _rebuild_derived(self) -> None:
        self._reset_derived()
        for record in self.records:
            self._absorb(record, annotate=False)

    # ------------------------------------------------------------------ outages
    def is_lost(self, row: int) -> bool:
        return any(a <= row and (b is None or row < b) for a, b, _ in self.outages)

    @property
    def comm_loss_simulated(self) -> bool:
        """True while an operator-started outage is open at the head."""
        return any(b is None and source == "operator" for _, b, source in self.outages)

    def set_comm_loss(self, active: bool) -> None:
        if active and not self.comm_loss_simulated:
            self.outages.append([self.next_row, None, "operator"])
            self.log_control("comm_loss_simulation", active=True)
        elif not active and self.comm_loss_simulated:
            for interval in self.outages:
                if interval[1] is None and interval[2] == "operator":
                    interval[1] = self.next_row
            self.outages = [i for i in self.outages if i[1] is None or i[1] > i[0]]
            self.log_control("comm_loss_simulation", active=False)

    def _outage_prefix(self, row: int) -> str:
        """Digest of the outage plan restricted to ``[0, row)``."""
        clipped = sorted([a, row if (b is None or b > row) else b] for a, b, _ in self.outages if a < row)
        return hashlib.sha256(json.dumps(clipped).encode()).hexdigest()

    # ------------------------------------------------------------------ advance
    def advance(self, count: int) -> list[dict]:
        """Process up to ``count`` further source rows, in order."""
        produced: list[dict] = []
        while count > 0 and not self.finished:
            produced.append(self._advance_one())
            count -= 1
        return produced

    def _advance_one(self) -> dict:
        row = self.next_row
        if row >= self.rows:
            record = {"seq": row, "row": row, "kind": "end", "origin": self.scenario.origin,
                      "events": self.host.flush()}
            self.finished = True
        elif self.is_lost(row):
            events: list[dict] = []
            silent = row - (self._last_delivered_row if self._last_delivered_row is not None else -1)
            first = silent == self.threshold_rows
            repeat = silent > self.threshold_rows and (silent - self.threshold_rows) % HEARTBEAT_PERIOD_ROWS == 0
            if self._last_delivered_row is not None and (first or repeat):
                events = self.host.notify_comm_loss(float(self.trace.timestamps[row]),
                                                    reason="receiver_timeout")
            record = {"seq": row, "row": row, "kind": "lost", "origin": self.scenario.origin,
                      # The receiver's own clock: when the frame was due, not a measurement.
                      "expected_timestamp": float(self.trace.timestamps[row]),
                      "rows_silent": silent, "events": events}
        else:
            record = self.host.step(row, self.trace.values[row], self.trace.tags[row],
                                    int(self.trace.frame_ids[row]), float(self.trace.timestamps[row]))
            record.update(seq=row, kind="frame", origin=self.scenario.origin)
        record["returned_wall_utc"] = utc_now()
        record["epoch_id"] = self.epoch_id
        self._absorb(record, annotate=True)
        self.records.append(record)
        self.next_row = row + 1
        if record["kind"] == "frame" and self.pending_continuity:
            self._check_continuity(record)
        if record["kind"] != "end":
            if self.next_row in self.scenario.checkpoint_rows and not self._has_scripted(self.next_row):
                self.save_checkpoint(kind="scripted")
            if self.next_row % AUTO_CHECKPOINT_ROWS == 0:
                self._save_auto()
        return record

    def _has_scripted(self, row: int) -> bool:
        return any(e["type"] == "checkpoint_saved" and e.get("kind") == "scripted" and e["row"] == row
                   for e in self.control_log)

    def _check_continuity(self, record: dict) -> None:
        for name in list(self.pending_continuity):
            value = record[name]["ledger"]
            if value is None:
                continue
            saved = self.pending_continuity.pop(name)
            self.log_control("ledger_continuity", engine=name, saved=saved, first_after_restore=value,
                             non_decreasing=bool(value >= saved), row_checked=record["row"])

    # ------------------------------------------------------------------ control
    def log_control(self, entry_type: str, /, **fields: Any) -> dict:
        entry = {"index": len(self.control_log), "type": entry_type, "origin": "control",
                 "row": self.next_row, "rev": self.rev, "wall_utc": utc_now(), **fields}
        self.control_log.append(entry)
        return entry

    def last_ledger(self, name: str) -> float | None:
        for record in reversed(self.records):
            if record["kind"] == "frame" and record[name]["ledger"] is not None:
                return record[name]["ledger"]
        return None

    # -------------------------------------------------------------- checkpoints
    def _manifest(self, kind: str, checkpoint_id: str, files: dict) -> dict:
        integrity = self.host.integrity()
        phase2_ledger = self.host.engines[PHASE2].operational_summary()["frozen_cumulative_ledger"]
        return {
            "format": CHECKPOINT_FORMAT,
            "checkpoint_id": checkpoint_id,
            "kind": kind,
            "created_utc": utc_now(),
            "session_id": self.session_id,
            "stream": {"stream_id": self.stream_id, "scenario": self.scenario.id,
                       "origin": self.scenario.origin, "stream_digest": self.stream_digest,
                       "reference_digest": self.reference_digest},
            "epoch_id": self.epoch_id,
            "rev": self.rev,
            "position": {
                "next_row": self.next_row,
                "last_frame_id": None if self._last_delivered_row is None
                else int(self.trace.frame_ids[self._last_delivered_row]),
                "last_timestamp": None if self._last_delivered_row is None
                else float(self.trace.timestamps[self._last_delivered_row]),
            },
            "outages": [list(i) for i in self.outages],
            "outage_prefix": self._outage_prefix(self.next_row),
            "deployment": self.deployment.describe(),
            "files": files,
            "identity": {name: integrity[name]["fingerprint"] for name in ENGINES},
            "execution": {name: {"path": integrity[name]["execution_path"],
                                 "reason": integrity[name]["execution_reason"]} for name in ENGINES},
            "ledger": {CORE: self.last_ledger(CORE), PHASE2: self.last_ledger(PHASE2),
                       "phase2_engine_hex": float(phase2_ledger).hex()},
            "nsad": {"source_commit": nsad_provenance().get("source_commit"),
                     "wheel_sha256": nsad_provenance().get("installed_wheel_sha256")},
        }

    def _save_auto(self) -> None:
        directory = self.session_dir / "auto" / f"{self.next_row:08d}"
        if directory.exists():
            shutil.rmtree(directory)
        files = self.host.save(directory)
        manifest = self._manifest("auto", f"auto-{self.next_row:08d}", files)
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        self.auto_checkpoints[self.next_row] = manifest

    def save_checkpoint(self, kind: str = "manual") -> dict:
        """Save a self-contained checkpoint of this exact input position."""
        if self.finished:
            raise ValueError("the stream has been finalised; no further state to save")
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        checkpoint_id = f"{self.scenario.id}-r{self.next_row:06d}-{stamp}"
        root = self.storage / "checkpoints"
        root.mkdir(parents=True, exist_ok=True)
        final = child_dir(root, checkpoint_id)
        staging = child_dir(root, checkpoint_id + ".tmp")
        files = self.host.save(staging)
        timeline = staging / "timeline.jsonl"
        with timeline.open("w", encoding="utf-8") as stream:
            for record in self.records:
                stream.write(dumps(record) + "\n")
        control = staging / "control.jsonl"
        with control.open("w", encoding="utf-8") as stream:
            for entry in self.control_log:
                stream.write(dumps(entry) + "\n")
        for path in (timeline, control):
            files[path.name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
        manifest = self._manifest(kind, checkpoint_id, files)
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        staging.replace(final)
        self.log_control("checkpoint_saved", checkpoint_id=checkpoint_id, kind=kind,
                         composite={n: manifest["identity"][n]["composite_sha256"] for n in ENGINES})
        return manifest

    @classmethod
    def restore(cls, checkpoint_id: str, storage: Path) -> Session:
        """Rebuild a session from a trusted local checkpoint (also after a restart)."""
        directory = child_dir(storage / "checkpoints", checkpoint_id)
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format") != CHECKPOINT_FORMAT:
            raise ValueError(f"unsupported checkpoint format {manifest.get('format')!r}")
        scenario = SCENARIOS[manifest["stream"]["scenario"]]
        deployment = synthetic_deployment()
        if deployment.describe() != manifest["deployment"]:
            raise ValueError("the checkpoint was saved under a different deployment manifest")
        host = ObservationHost.load(deployment, directory, manifest["files"])
        session = cls(scenario, storage, session_id=manifest["session_id"], deployment=deployment,
                      references=None, host=host, epoch_id=int(manifest["epoch_id"]))
        if session.stream_digest != manifest["stream"]["stream_digest"]:
            raise ValueError("the input stream no longer matches the checkpointed stream")
        with (directory / "timeline.jsonl").open(encoding="utf-8") as stream:
            session.records = [json.loads(line) for line in stream if line.strip()]
        with (directory / "control.jsonl").open(encoding="utf-8") as stream:
            session.control_log = [json.loads(line) for line in stream if line.strip()]
        session.next_row = int(manifest["position"]["next_row"])
        if len(session.records) != session.next_row:
            raise ValueError("checkpoint timeline does not reach the checkpointed position")
        session.outages = [list(i) for i in manifest["outages"]]
        session.rev = int(manifest["rev"]) + 1
        session.rewinds = [(session.rev, 0)]
        session._rebuild_derived()
        session._load_auto_index()
        session._report_restore(manifest)
        return session

    def _load_auto_index(self) -> None:
        root = self.session_dir / "auto"
        if not root.is_dir():
            return
        for directory in sorted(root.iterdir()):
            manifest_path = directory / "manifest.json"
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                self.auto_checkpoints[int(manifest["position"]["next_row"])] = manifest

    def _report_restore(self, manifest: dict) -> None:
        integrity = self.host.integrity()
        identity = {name: integrity[name]["fingerprint"]["composite_sha256"]
                    == manifest["identity"][name]["composite_sha256"] for name in ENGINES}
        live_hex = float(self.host.engines[PHASE2].operational_summary()["frozen_cumulative_ledger"]).hex()
        self.pending_continuity = {name: manifest["ledger"][name] for name in ENGINES
                                   if manifest["ledger"][name] is not None}
        provenance = nsad_provenance()
        self.restored_from = {
            "checkpoint_id": manifest["checkpoint_id"],
            "kind": manifest["kind"],
            "saved_utc": manifest["created_utc"],
            "restored_utc": utc_now(),
            "next_row": manifest["position"]["next_row"],
            "identity_match": identity,
            "phase2_ledger_bit_identical": live_hex == manifest["ledger"]["phase2_engine_hex"],
            "wheel_sha256_match": provenance.get("installed_wheel_sha256") == manifest["nsad"]["wheel_sha256"],
        }
        self.log_control("restored", **self.restored_from)

    # --------------------------------------------------------------------- seek
    def seek(self, target: int) -> dict:
        """Move the head to ``target`` by state restoration and recomputation."""
        target = max(0, min(int(target), self.rows))
        origin = self.next_row
        if target == origin and not self.finished:
            return {"method": "none", "from": origin, "to": target, "recomputed_rows": 0}
        if target > origin and not self.finished:
            self.advance(target - origin)
            result = {"method": "forward_recompute", "from": origin, "to": self.next_row,
                      "recomputed_rows": self.next_row - origin, "restored_row": None}
            self.log_control("seek", **result)
            return result
        candidates = [row for row, manifest in self.auto_checkpoints.items()
                      if row <= target and manifest["outage_prefix"] == self._outage_prefix(row)]
        if candidates:
            base = max(candidates)
            manifest = self.auto_checkpoints[base]
            directory = self.session_dir / "auto" / f"{base:08d}"
            self.host = ObservationHost.load(self.deployment, directory, manifest["files"])
            method = "checkpoint_restore_and_recompute"
        else:
            base = 0
            self.host = ObservationHost.start(self.deployment, self.references())
            method = "epoch_start_full_replay"
        del self.records[base:]
        self.next_row = base
        self.finished = False
        self.rev += 1
        self.rewinds.append((self.rev, base))
        self.pending_continuity = {}
        self._rebuild_derived()
        self.advance(target - base)
        result = {"method": method, "from": origin, "to": self.next_row,
                  "recomputed_rows": self.next_row - base, "restored_row": base}
        self.log_control("seek", **result)
        return result

    def keep_since(self, client_rev: int) -> int:
        """Rows a client that last saw ``client_rev`` may keep; later rows must be refetched."""
        changed = [row for rev, row in self.rewinds if rev > client_rev]
        return min(changed) if changed else self.next_row

    # ------------------------------------------------------------------- status
    def describe(self) -> dict:
        return {
            "session_id": self.session_id,
            "stream_id": self.stream_id,
            "epoch_id": self.epoch_id,
            "rev": self.rev,
            "scenario": self.scenario.id,
            "origin": self.scenario.origin,
            "rows": self.rows,
            "head": self.next_row,
            "finished": self.finished,
            "comm_loss_simulated": self.comm_loss_simulated,
            "created_utc": self.created_utc,
            "restored_from": self.restored_from,
            "auto_checkpoint_rows": sorted(self.auto_checkpoints),
            "tallies": self.tallies,
            "incidents": {name: ledger.summary() for name, ledger in self.incidents.items()},
        }

    def meta(self) -> dict:
        return {
            "session_id": self.session_id,
            "stream_id": self.stream_id,
            "scenario": self.scenario.describe(),
            "deployment": self.deployment.describe(),
            "stream_digest": self.stream_digest,
            "reference_digest": self.reference_digest,
            "reference": None if self._references is None else self._references.info,
            "boundaries": self.host.boundaries(),
            "transition_window_rows": TRANSITION_WINDOW_ROWS,
            "auto_checkpoint_rows": AUTO_CHECKPOINT_ROWS,
            "timeout_rows": self.threshold_rows,
        }


_REFERENCE_CACHE: dict[str, References] = {}


def _fit_synthetic_references(deployment: Deployment) -> References:
    """Fit (once per process) the references of the synthetic commissioning run."""
    key = json.dumps(deployment.describe(), sort_keys=True)
    if key not in _REFERENCE_CACHE:
        reference = syn.reference_trace()
        references = fit_references(deployment, reference.values, reference.tags,
                                    reference.frame_ids, reference.timestamps)
        references.info.update(origin="synthetic", seed=syn.REFERENCE_SEED,
                               digest=trace_digest(reference))
        _REFERENCE_CACHE[key] = references
    return _REFERENCE_CACHE[key]


def list_checkpoints(storage: Path) -> list[dict]:
    """Manifests of the saved checkpoints in trusted local storage, newest first."""
    root = storage / "checkpoints"
    found = []
    if root.is_dir():
        for directory in root.iterdir():
            path = directory / "manifest.json"
            if directory.is_dir() and not directory.name.endswith(".tmp") and path.is_file():
                manifest = json.loads(path.read_text(encoding="utf-8"))
                found.append({key: manifest[key] for key in (
                    "checkpoint_id", "kind", "created_utc", "session_id", "stream", "epoch_id",
                    "rev", "position", "ledger", "nsad", "execution")}
                    | {"composite": {n: manifest["identity"][n]["composite_sha256"] for n in ENGINES}})
    return sorted(found, key=lambda m: m["created_utc"], reverse=True)
