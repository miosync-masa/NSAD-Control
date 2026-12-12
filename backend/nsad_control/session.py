"""One monitored stream: ordered input, engine state, timeline and checkpoints.

The backend is the single owner of input order and engine state.  The timeline
is indexed by source row (``seq == row``); every source row yields exactly one
record, either an observed ``frame`` or a ``lost`` row of a communication
outage.  All processing here is synchronous and deterministic: for a given
scenario and list of outage intervals the records do not depend on playback
speed, on how many clients are connected, or on how often a client reconnects.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import pickle
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from . import synthetic as syn
from .checkpoints import (
    CHECKPOINT_FORMAT,
    HOST_FILES,
    MANIFEST,
    SESSION_FILES,
    CheckpointRejected,
    ensure_seal_key,
    has_checkpoint_publication_history,
    is_published_checkpoint,
    is_staging_name,
    read_manifest,
    read_published_checkpoint_ids,
    require_runtime_identity,
    seal_key,
    seal_manifest,
    state_fingerprint,
    state_positions,
    transaction,
    validate_manifest,
    verify_engine_payloads,
    verify_identity,
    verify_members,
    verify_seal,
    verify_state,
)
from .history import Admission, DiskMap, History, Index, Plan, RowWindow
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
from .persistence import (
    PersistenceAbortedError,
    PersistenceIndeterminateError,
    RevisionStateError,
    StorageLease,
    create_temp_file_durable,
    ensure_durable_dir,
    fsync_dir_strict,
    latch_indeterminate_for_storage,
    pinned_staging_directory,
    verify_write_lease,
    write_bytes_exact,
    write_scope,
)
from .provenance import nsad_provenance
from .replay import ReplayScenario, digest, encoded, load_replay
from .scenarios import SCENARIOS, Scenario

AUTO_CHECKPOINT_ROWS = 200
#: The receiver notifies once the silence exceeds the outage threshold, then
#: repeats the heartbeat notification at this period (rows).
HEARTBEAT_PERIOD_ROWS = 15
#: Rows after a supported command switch that are tallied as a transition window.
TRANSITION_WINDOW_ROWS = 60
_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_BOOTSTRAP_PENDING = b"initializing-control-p1.1\n"
_BOOTSTRAP_COMPLETE = b"initialized\n"
_BOOTSTRAP_TEMP = ".bootstrap-revision-"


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
    for column, dtype in ((trace.values, np.float64), (trace.frame_ids, np.int64), (trace.timestamps, np.float64)):
        for offset in range(0, len(column), 256):
            digest.update(np.ascontiguousarray(column[offset:offset + 256], dtype=dtype).tobytes())
    for i, tag in enumerate(trace.tags):
        if i:
            digest.update(b"\n")
        digest.update(tag.encode("utf-8"))
    return digest.hexdigest()


def safe_id(value: str) -> str:
    if not _ID_PATTERN.match(value):
        raise ValueError("identifiers may contain only letters, digits, '.', '_' and '-'")
    return value


def _fsync_state_dir(path: Path) -> None:
    fsync_dir_strict(path)


def _recorded_max_rev(storage: Path) -> int:
    """Highest revision recorded in any checkpoint manifest, checkpoint control log, or auto-checkpoint."""
    highest = -1
    checkpoints_root = storage / "checkpoints"
    if checkpoints_root.is_dir():
        for directory in checkpoints_root.iterdir():
            if not directory.is_dir() or is_staging_name(directory.name):
                continue
            manifest_path = directory / MANIFEST
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                data = None
            if isinstance(data, dict) and type(data.get("rev")) is int and data["rev"] >= 0:
                highest = max(highest, data["rev"])
            control_path = directory / "control.jsonl"
            if control_path.is_file():
                try:
                    with control_path.open(encoding="utf-8") as entries:
                        for line in entries:
                            if not line.strip():
                                continue
                            entry = json.loads(line)
                            if isinstance(entry, dict) and type(entry.get("rev")) is int and entry["rev"] >= 0:
                                highest = max(highest, entry["rev"])
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    pass
    sessions_root = storage / "sessions"
    if sessions_root.is_dir():
        for mark in sessions_root.glob("*/history-*/HEAD"):
            try:
                rev = json.loads(mark.read_bytes())["rev"]
                if type(rev) is int:
                    highest = max(highest, rev)
            except (OSError, KeyError, ValueError, TypeError):
                continue
        for auto_manifest in sessions_root.glob("*/auto/*/manifest.json"):
            if is_staging_name(auto_manifest.parent.name):
                continue
            try:
                data = json.loads(auto_manifest.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(data, dict) and type(data.get("rev")) is int and data["rev"] >= 0:
                highest = max(highest, data["rev"])
    return highest


def _storage_has_saved_history(storage: Path) -> bool:
    """Recognize evidence of past session state independently of the revision files."""
    if has_checkpoint_publication_history(storage):
        return True
    checkpoints_root = storage / "checkpoints"
    if checkpoints_root.is_dir() and any(
        not is_staging_name(entry.name) for entry in checkpoints_root.iterdir()
    ):
        return True
    sessions_root = storage / "sessions"
    if sessions_root.is_dir():
        if any(sessions_root.glob("*/history-*")) or any(sessions_root.glob("*/.initial-history-*")):
            return True
        for auto_root in sessions_root.glob("*/auto"):
            if auto_root.is_dir() and any(
                not is_staging_name(entry.name) or ".prev-" in entry.name for entry in auto_root.iterdir()
            ):
                return True
    return False


def _bootstrap_is_pending(marker: Path) -> bool:
    try:
        return not marker.is_symlink() and marker.is_file() and marker.read_bytes() == _BOOTSTRAP_PENDING
    except OSError:
        return False


def _storage_has_prior_activity(marker: Path, *, pending: bool, saved_history: bool) -> bool:
    # The old revision temporary names carried no information about whether a
    # number had ever been issued. Only the new durable intent resolves that.
    return saved_history or (not pending and (
        marker.exists() or marker.is_symlink() or any(marker.parent.glob(".revision-*.tmp"))
    ))


class RevisionCounter:
    """Timeline revisions that never repeat within one storage root (Invariant I-3).

    Every new session object (start or restore) and every rewind takes the next
    value, persisted with ``fsync`` + atomic rename so that a revision is never
    reissued after a restart.

    Fail-closed recovery policy:
    * A genuinely fresh storage root issues ``0`` first.
    * An already-used storage root is recovered **only** when ``state/revision.json``
      is present, well-formed (``{"last_rev": int >= 0}``), and not rolled back below
      any revision recorded on disk or already issued by this process.
    * If ``state/revision.json`` in a used storage root is missing, unreadable,
      malformed, or detectably rolled back, no revision number is ever synthesized
      from wall clock or ``mtime``: existing saved files are left untouched and all
      mutating operations are refused with :class:`RevisionStateError`.
    """

    def __init__(self, storage: Path, *, lease: StorageLease | None = None) -> None:
        self.storage = storage
        self.path = storage / "state" / "revision.json"
        self.marker_path = storage / "state" / ".revision-initialized"
        self._boot_had_prior_activity = _storage_has_prior_activity(
            self.marker_path, pending=_bootstrap_is_pending(self.marker_path),
            saved_history=_storage_has_saved_history(storage),
        )
        self.value = -1
        self._provisional = -1
        self._floor_issued = -1
        self._recorded_max: int | None = None
        self._status = "FRESH"
        self.admission = Admission(self._verify_reader, lease)
        self._refresh_from_disk()

    @property
    def _error(self):
        return self.admission.error

    @_error.setter
    def _error(self, exc):
        if exc is not None:
            self.admission.stop(exc)

    def _verify_reader(self) -> None:
        # The sole issuer already checked historical manifests at startup and issuance.
        # Recheck the live file against that floor without a per-read history scan.
        self._refresh_from_disk(live_read=True)

    def _refresh_from_disk(self, *, live_read: bool = False) -> None:
        if self._error is not None:
            return
        if live_read:
            recorded = self._recorded_max if self._recorded_max is not None else -1
        else:
            recorded = _recorded_max_rev(self.storage)
            self._recorded_max = recorded if recorded >= 0 else None
        required_floor = max(recorded, self._floor_issued)
        pending = _bootstrap_is_pending(self.marker_path)
        if pending and (
            required_floor >= 0 or self._boot_had_prior_activity or _storage_has_saved_history(self.storage)
        ):
            self.latch_error(RevisionStateError(
                "CORRUPTED", "初期化中の標識が既存の発番・保存履歴と矛盾するため、安全停止しました。",
                recorded_max_rev=self._recorded_max,
            ))
            return

        if self.path.exists() or self.path.is_symlink():
            if not self.path.is_file():
                self._error = RevisionStateError(
                    "CORRUPTED",
                    "発番記録 state/revision.json が通常ファイルではないため復旧できません。"
                    "既存の保存物は保護され、操作は受け付けません。",
                    recorded_max_rev=self._recorded_max,
                )
                self._status = self._error.status
                return
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                self._error = RevisionStateError(
                    "CORRUPTED",
                    "発番記録 state/revision.json が破損しており読み取れないため復旧できません。"
                    "既存の保存物は保護され、操作は受け付けません。",
                    recorded_max_rev=self._recorded_max,
                )
                self._status = self._error.status
                return
            if (
                not isinstance(payload, dict)
                or set(payload) != {"last_rev"}
                or type(payload.get("last_rev")) is not int
                or payload["last_rev"] < 0
            ):
                self._error = RevisionStateError(
                    "CORRUPTED",
                    "発番記録 state/revision.json の形式が不正なため復旧できません。"
                    "既存の保存物は保護され、操作は受け付けません。",
                    recorded_max_rev=self._recorded_max,
                )
                self._status = self._error.status
                return
            last_rev = payload["last_rev"]
            if pending:
                self._provisional = last_rev
                self._status = "INITIALIZING"
                return
            if last_rev < required_floor:
                self._error = RevisionStateError(
                    "ROLLED_BACK",
                    f"発番記録 state/revision.json の巻き戻りを検出したため復旧できません"
                    f"（記録値 last_rev={last_rev} < 既知の到達リビジョン {required_floor}）。"
                    "既存の保存物は保護され、操作は受け付けません。",
                    found_last_rev=last_rev,
                    recorded_max_rev=required_floor,
                )
                self._status = self._error.status
                return
            if live_read:
                return  # never publish a concurrently staged issuance from a reader
            self.value = last_rev
            self._floor_issued = max(self._floor_issued, last_rev)
            self._provisional = -1
            self._status = "HEALTHY"
            return

        used = (
            self._boot_had_prior_activity
            or self._floor_issued >= 0
            or recorded >= 0
            or _storage_has_prior_activity(
                self.marker_path, pending=pending, saved_history=_storage_has_saved_history(self.storage),
            )
        )
        if used:
            self._error = RevisionStateError(
                "MISSING",
                "使用済みの保存領域で発番記録 state/revision.json が欠損しているため復旧できません"
                "（未保存リビジョンとの衝突を防ぐため時刻からの発番は行いません）。"
                "既存の保存物は保護され、操作は受け付けません。",
                recorded_max_rev=self._recorded_max,
            )
            self._status = self._error.status
            return

        self.value = -1
        self._provisional = -1
        self._status = "INITIALIZING" if pending else "FRESH"

    def latch_error(self, error: RevisionStateError) -> None:
        """Permanently latch a fail-closed ownership or indeterminate-persistence error."""
        self.admission.stop(error, replace=True)
        self._status = error.status

    def cleanup_temporaries(self) -> bool:
        """Recheck storage health under write ownership and clean stale revision temporaries."""
        if not self.healthy:
            return False
        with write_scope(self.storage):
            if not self.healthy:
                return False
            if self.path.parent.is_dir() and not self.path.parent.is_symlink():
                removed = 0
                for stale_tmp in (list(self.path.parent.glob(".revision-*.tmp"))
                                  + list(self.path.parent.glob(f"{_BOOTSTRAP_TEMP}*.tmp"))):
                    verify_write_lease()
                    stale_tmp.unlink(missing_ok=True)
                    removed += 1
                if removed > 0:
                    _fsync_state_dir(self.path.parent)
            return True

    @property
    def healthy(self) -> bool:
        self._refresh_from_disk()
        return self._error is None

    @property
    def error(self) -> RevisionStateError | None:
        self._refresh_from_disk()
        return self._error

    def require_healthy(self) -> None:
        self._refresh_from_disk()
        self.admission.require_open()

    def describe(self) -> dict[str, Any]:
        self._refresh_from_disk()
        if self._error is not None:
            return {
                "healthy": False,
                "status": self._error.status,
                "last_rev": self._error.found_last_rev,
                "recorded_max_rev": self._error.recorded_max_rev,
                "reason": self._error.reason,
            }
        return {
            "healthy": True,
            "status": self._status,
            "last_rev": self.value if self.value >= 0 else None,
            "recorded_max_rev": self._recorded_max,
            "reason": None,
        }

    def _write_bootstrap_marker(self, marker: Path, payload: bytes) -> None:
        temporary = create_temp_file_durable(marker.parent, _BOOTSTRAP_TEMP, payload, mode=0o600)
        try:
            verify_write_lease()
            os.replace(temporary, marker)
            _fsync_state_dir(marker.parent)
        except OSError as exc:
            verify_write_lease()
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise PersistenceAbortedError(
                f"failed to persist revision initialization marker ({type(exc).__name__}: {exc})",
                err_no=exc.errno, filename=str(marker),
            ) from exc

    def _persist(self, candidate: int, storage: Path) -> None:
        state_dir = storage / self.path.parent.name
        path = state_dir / self.path.name
        marker = state_dir / self.marker_path.name
        ensure_durable_dir(state_dir, boundary=storage, mode=0o700)
        created_intent = self._status == "FRESH"
        must_complete = created_intent or self._status == "INITIALIZING" or not marker.exists()
        if created_intent:
            self._write_bootstrap_marker(marker, _BOOTSTRAP_PENDING)

        published = False
        temporary: Path | None = None
        try:
            temporary = create_temp_file_durable(
                state_dir,
                f".revision-{os.getpid()}-",
                json.dumps({"last_rev": candidate}).encode("utf-8"),
                mode=0o600,
                suffix=".tmp",
            )
            try:
                verify_write_lease()
                os.replace(temporary, path)
            except OSError as exc:
                raise PersistenceAbortedError(
                    f"failed to publish revision record rev={candidate} ({type(exc).__name__}: {exc})",
                    err_no=exc.errno,
                    filename=str(path),
                ) from exc
            published = True
        except BaseException:
            if not published:
                verify_write_lease()
                if temporary is not None:
                    with contextlib.suppress(OSError):
                        temporary.unlink(missing_ok=True)
                if created_intent and not path.exists():
                    with contextlib.suppress(OSError):
                        marker.unlink(missing_ok=True)
            raise

        try:
            _fsync_state_dir(state_dir)
            if must_complete:
                # The same name atomically stops being proof of an unused root.
                # Neither this number nor the session may escape before that barrier.
                self._write_bootstrap_marker(marker, _BOOTSTRAP_COMPLETE)
        except OSError as exc:
            reason = (
                f"発番記録 state/revision.json（last_rev={candidate}）の置換後に永続化処理が"
                f"失敗したため結果が不確定となりました（{type(exc).__name__}: {exc}）。操作を受け付けません。"
            )
            err = PersistenceIndeterminateError(reason, path=path, cause=exc)
            err.found_last_rev = candidate
            err.recorded_max_rev = self._recorded_max
            self.latch_error(err)
            latch_indeterminate_for_storage(storage, reason)
            raise err from exc

    def next(self, min_rev: int = 0) -> int:
        with write_scope(self.storage) as lease:
            self.require_healthy()
            candidate = max(self.value + 1, self._provisional, int(min_rev))
            self._persist(candidate, Path(lease.canonical_path))
            self.value = candidate
            self._provisional = -1
            self._floor_issued = max(self._floor_issued, candidate)
            self._status = "HEALTHY"
            return self.value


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
        self.reference_digest = (digest(encoded(scenario.bundle)) if isinstance(scenario, ReplayScenario)
                                 else trace_digest(syn.reference_trace()))
        self.rows = len(self.trace)
        self.threshold_rows = self._timeout_rows()

        self.rev = 0
        #: Revisions this session object issued; any other revision is foreign.
        self.known_revs: set[int] = {0}
        #: ``(rev, first_row_that_changed)`` for every timeline rewind.
        self.rewinds: list[tuple[int, int]] = []
        self._rev_source: Callable[[int], int] | None = None
        self.next_row = 0
        self.finished = False
        self.records: list[dict] = []
        self.control_log: list[dict] = []
        #: Outage intervals ``[first_lost_row, first_delivered_row | None, source]``.
        self.outages: list[list[Any]] = [[a, b, "scenario"] for a, b in scenario.outages]
        self.auto_checkpoints: dict[int, dict] = {}
        #: Bit-exact state fingerprints of the auto checkpoints this process saved, held only in
        #: memory: a seek base must decode to exactly the state that was saved (re-check C01).
        self._auto_fingerprints: dict[int, dict[str, str]] = {}
        self.pending_continuity: dict[str, float] = {}
        self.restored_from: dict | None = None
        self.history = None
        self._admission = Admission()
        if isinstance(scenario, ReplayScenario):
            self.auto_checkpoints = DiskMap()
            self._auto_fingerprints = DiskMap()
        self.created_utc = utc_now()
        self._reset_derived()

    # ------------------------------------------------------------ construction
    @classmethod
    def start(cls, scenario_id: str, storage: Path) -> Session:
        scenario = SCENARIOS.get(scenario_id) or load_replay(scenario_id)
        deployment, references = _source_setup(scenario)
        host = ObservationHost.start(deployment, references)
        stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
        with write_scope(storage) as lease:
            storage = Path(lease.canonical_path)
            session = cls(scenario, storage, session_id=f"{scenario.id}-{stamp}",
                          deployment=deployment, references=references, host=host)
            ensure_durable_dir(session.session_dir, boundary=storage)
        session.log_control("session_started", scenario=scenario.id)
        return session

    @property
    def history_failed(self):
        return self.history is not None and self.history.failed

    def bind_revisions(self, counter: RevisionCounter) -> None:
        """Take a fresh, never-reissued revision from the runner's counter."""
        initial_rev = self.rev
        self._admission = counter.admission
        self._rev_source = counter.next
        self.rev = counter.next(min_rev=initial_rev)
        if (self.control_log and self.control_log[-1]["rev"] == initial_rev
                and self.control_log[-1]["type"] in ("session_started", "restored")):
            self.control_log[-1]["rev"] = self.rev
        self.known_revs = {self.rev}
        self.rewinds = [(self.rev, 0)]

    def begin_history(self, end=None):
        """Install a new immutable generation only after acceptance and revision allocation."""
        if not isinstance(self.scenario, ReplayScenario):
            return
        self._admission.require_open()
        if self.history is not None:
            if self.history_failed:
                raise RevisionStateError("STORAGE_IO_ERROR", "history halted")
            self.history.check()
            if end is None:
                return
        end = self.next_row if end is None else end
        with write_scope(self.storage):
            ensure_durable_dir(self.session_dir, boundary=self.storage)
            candidate = History.create(self.storage, self.session_id, self._save_key(), self._admission)
            meta = self.history_meta()
            for i in range(0, len(self.control_log), 32):
                candidate.control.pending.extend(self.control_log[i:i+32])
                candidate.commit(meta)
            for i in range(0, end, 32):
                candidate.records.pending.extend(self.records[i:min(end, i+32)])
                candidate.commit(meta)
            candidate.commit(meta)
            candidate.check()
            if not isinstance(self.outages, Plan):
                self.outages = Plan(self.outages, self.rev)
                self.known_revs = self.outages
            self.history = candidate
            self.records, self.control_log = candidate.records, candidate.control
            self.host.clocks = candidate.index.clocks

    def history_meta(self):
        return {"rev": self.rev, "session": self.session_id, "epoch": self.epoch_id,
                "stream": self.stream_digest, "reference": self.reference_digest}

    def commit_history(self):
        if self.history:
            self.history.commit(self.history_meta())

    def saved_controls(self):
        if self.history:
            return self.history.saved_controls
        return sum(e["type"] == "checkpoint_saved" for e in self.control_log)

    def _advance_rev(self) -> int:
        self.rev = self._rev_source(self.rev + 1) if self._rev_source is not None else self.rev + 1
        if not isinstance(self.known_revs, Plan):
            self.known_revs.add(self.rev)
        return self.rev

    @property
    def session_dir(self) -> Path:
        return child_dir(self.storage / "sessions", self.session_id)

    @property
    def stream_id(self) -> str:
        if isinstance(self.scenario, ReplayScenario):
            return self.scenario.bundle["spec"]["stream_id"]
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
        if isinstance(self.scenario, ReplayScenario):
            for ledger in self.incidents.values():
                ledger.incidents = DiskMap()
        self.tallies = {
            "rows_delivered": 0, "rows_lost": 0,
            CORE: {"status": {}, "normal_confirmed": 0, "notifications": 0, "episodes": 0},
            PHASE2: {"status": {}, "normal_confirmed": 0, "notifications": 0, "episodes": 0,
                     "transition_window_alarm_rows": 0, "steady_alarm_rows": 0,
                     "transition_window_rows": 0, "steady_rows": 0},
        }
        self._ledgers = dict.fromkeys(ENGINES)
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
                if view["ledger"] is not None:
                    self._ledgers[name] = view["ledger"]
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
        if isinstance(self.outages, Plan):
            return self.outages.lost(row)
        return any(a <= row and (b is None or row < b) for a, b, _ in self.outages)

    @property
    def comm_loss_simulated(self) -> bool:
        """True while an operator-started outage is open at the head."""
        if isinstance(self.outages, Plan):
            return self.outages.active()
        return any(b is None and source == "operator" for _, b, source in self.outages)

    def set_comm_loss(self, active: bool) -> None:
        if active and not self.comm_loss_simulated:
            if self.finished:
                raise ValueError("the stream has been finalised; no further frames can be lost")
            self.outages.append([self.next_row, None, "operator"])
            self.log_control("comm_loss_simulation", active=True)
        elif not active and self.comm_loss_simulated:
            if isinstance(self.outages, Plan):
                self.outages.resume(self.next_row)
            else:
                for interval in self.outages:
                    if interval[1] is None and interval[2] == "operator":
                        interval[1] = self.next_row
                self.outages = [i for i in self.outages if i[1] is None or i[1] > i[0]]
            self.log_control("comm_loss_simulation", active=False)

    def _outage_prefix(self, row: int) -> str:
        """Digest of the outage plan restricted to ``[0, row)``."""
        if isinstance(self.outages, Plan):
            return self.outages.prefix(row)
        clipped = sorted([a, row if (b is None or b > row) else b] for a, b, _ in self.outages if a < row)
        return hashlib.sha256(json.dumps(clipped).encode()).hexdigest()

    # ------------------------------------------------------------------ advance
    def advance(self, count: int) -> Sequence[dict]:
        """Process up to ``count`` further source rows, in order."""
        if isinstance(self.scenario, ReplayScenario):
            self.scenario.require_available()
        self.begin_history()
        start = self.next_row
        paged = self.history is not None and count > 32
        produced: list[dict] = []
        while count > 0 and not self.finished:
            row = self._advance_one()
            if not paged:
                produced.append(row)
            count -= 1
            if self.history and len(self.records.pending) >= 32:
                self.commit_history()
        self.commit_history()
        return RowWindow(self.records, start, self.next_row) if paged else produced

    def _source_record(self, host: ObservationHost, row: int) -> dict:
        """Feed source row ``row`` (a frame or a silent row) to ``host``; the engines' record."""
        if self.is_lost(row):
            events: list[dict] = []
            silent = row - (self._last_delivered_row if self._last_delivered_row is not None else -1)
            first = silent == self.threshold_rows
            repeat = silent > self.threshold_rows and (silent - self.threshold_rows) % HEARTBEAT_PERIOD_ROWS == 0
            if self._last_delivered_row is not None and (first or repeat):
                events = host.notify_comm_loss(float(self.trace.timestamps[row]), reason="receiver_timeout")
            return {"seq": row, "row": row, "kind": "lost", "origin": self.scenario.origin,
                    **({"outage_source": "simulated"} if isinstance(self.scenario, ReplayScenario) else {}),
                    # The receiver's own clock: when the frame was due, not a measurement.
                    "expected_timestamp": float(self.trace.timestamps[row]),
                    "rows_silent": silent, "events": events}
        record = host.step(row, self.trace.values[row], self.trace.tags[row],
                           int(self.trace.frame_ids[row]), float(self.trace.timestamps[row]))
        record.update(seq=row, kind="frame", origin=self.scenario.origin)
        if isinstance(self.scenario, ReplayScenario):
            record.update(source_id=self.scenario.evaluation.identifiers[row],
                          source_quality=self.scenario.evaluation.quality[row],
                          tag_source=self.scenario.bundle["spec"]["tag_source"],
                          tag_available_at=self.scenario.evaluation.available_at[row],
                          recorded_tag=self.scenario.evaluation.trace.tags[row],
                          counterfactual_tag=self.trace.tags[row] != self.scenario.evaluation.trace.tags[row])
        return record

    def replay(self, upto: int) -> tuple[ObservationHost, list[dict]]:
        """Recompute rows ``[0, upto)`` of this stream and outage plan from the epoch start.

        Nothing of this session changes: the replay runs on a fresh host and the
        integrator-side accounting is reset before and after.  NSAD is
        deterministic for a given input order (chunk size 1), so a genuine
        checkpoint at ``upto`` carries exactly this host state and these records.
        """
        host = ObservationHost.start(self.deployment, self.references())
        records: list[dict] = []
        self._reset_derived()
        try:
            for row in range(upto):
                record = self._source_record(host, row)
                record["epoch_id"] = self.epoch_id
                self._absorb(record, annotate=True)
                records.append(record)
        finally:
            self._rebuild_derived()
        return host, records

    def _advance_one(self) -> dict:
        row = self.next_row
        if row >= self.rows:
            record = {"seq": row, "row": row, "kind": "end", "origin": self.scenario.origin,
                      "events": self.host.flush()}
            self.finished = True
        else:
            record = self._source_record(self.host, row)
        record["returned_wall_utc"] = utc_now()
        record["epoch_id"] = self.epoch_id
        self._absorb(record, annotate=True)
        self.records.append(record)
        self.next_row = row + 1
        if record["kind"] == "frame" and self.pending_continuity:
            self._check_continuity(record)
        if record["kind"] != "end":
            # Saves made while advancing are a side duty of the row: a pre-rename aborted save is
            # recorded and the row stays processed, whereas a post-rename indeterminate commit or
            # lost ownership propagates immediately to latch fail-closed stop mode.
            if self.next_row in self.scenario.checkpoint_rows and not self._has_scripted(self.next_row):
                try:
                    self.save_checkpoint(kind="scripted")
                except PersistenceIndeterminateError as exc:
                    self.log_control("checkpoint_commit_indeterminate", kind="scripted", reason=str(exc))
                    raise
                except (OSError, ValueError) as exc:  # CheckpointRejected is a ValueError
                    self.log_control("checkpoint_save_failed", kind="scripted", reason=str(exc))
            if self.next_row % AUTO_CHECKPOINT_ROWS == 0:
                self.commit_history()
                prior_auto = self.auto_checkpoints.get(self.next_row)
                keep_prior_on_abort = (
                    isinstance(prior_auto, dict)
                    and prior_auto.get("outage_prefix") == self._outage_prefix(self.next_row)
                    and (self.session_dir / "auto" / f"{self.next_row:08d}").is_dir()
                )
                try:
                    self._save_auto()
                except PersistenceIndeterminateError as exc:
                    self.auto_checkpoints.pop(self.next_row, None)
                    self._auto_fingerprints.pop(self.next_row, None)
                    self.log_control(
                        "checkpoint_commit_indeterminate", kind="auto", base_row=self.next_row, reason=str(exc)
                    )
                    raise
                except (OSError, ValueError) as exc:
                    if not keep_prior_on_abort:
                        self.auto_checkpoints.pop(self.next_row, None)
                        self._auto_fingerprints.pop(self.next_row, None)
                    self.log_control("auto_checkpoint_failed", base_row=self.next_row, reason=str(exc))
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
        if self.history and len(self.control_log.pending) >= 32:
            self.commit_history()
        return entry

    def last_ledger(self, name: str) -> float | None:
        return self._ledgers[name]

    # -------------------------------------------------------------- checkpoints
    def _manifest(self, kind: str, checkpoint_id: str, files: dict) -> dict:
        integrity = self.host.integrity()
        provenance = nsad_provenance()
        last = self._last_delivered_row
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
                "last_delivered_row": last,
                "last_frame_id": None if last is None else int(self.trace.frame_ids[last]),
                "last_timestamp": None if last is None else float(self.trace.timestamps[last]),
            },
            "outages": [] if kind == "auto" and self.history else [list(i) for i in self.outages],
            **({"auto_history": {"format": "clock-prefix-v1", "generation": self.history.parts[-1],
                                 "head_hash": self.history.frontier["hash"]}}
               if kind == "auto" and self.history else {}),
            "outage_prefix": self._outage_prefix(self.next_row),
            "deployment": self.deployment.describe(),
            "files": files,
            # Where each member stands, as it reports itself (checked again on restore).
            "state": state_positions(self.host),
            "identity": {name: integrity[name]["fingerprint"] for name in ENGINES},
            "execution": {name: {"path": integrity[name]["execution_path"],
                                 "reason": integrity[name]["execution_reason"]} for name in ENGINES},
            "ledger": {CORE: self.last_ledger(CORE), PHASE2: self.last_ledger(PHASE2),
                       "phase2_engine_hex": float(
                           self.host.engines[PHASE2].operational_summary()["frozen_cumulative_ledger"]).hex()},
            "nsad": {"source_commit": provenance.get("source_commit"),
                     "wheel_sha256": provenance.get("installed_wheel_sha256")},
        }

    def _save_key(self) -> bytes:
        key, replaced = ensure_seal_key(self.storage)
        if replaced is not None:
            self.log_control("seal_key_replaced", damaged_key_moved_to=replaced,
                             note="checkpoints sealed with the damaged key stay refused")
        return key

    @staticmethod
    def _write_file_exact(path: Path, payload: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0)
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        verify_write_lease()
        fd = os.open(path, flags, 0o600)
        try:
            write_bytes_exact(fd, payload, target=path)
            os.fsync(fd)
        finally:
            os.close(fd)

    def _save_auto(self) -> None:
        if isinstance(self.scenario, ReplayScenario):
            self.scenario.require_available()
        with write_scope(self.storage) as lease:
            storage = Path(lease.canonical_path)
            key = self._save_key()
            root = storage / self.session_dir.relative_to(self.storage) / "auto"
            final = root / f"{self.next_row:08d}"
            with transaction(final, boundary=storage, allow_replace=True) as staging:
                with pinned_staging_directory(staging) as destination:
                    ref = self.history.index.reference() if self.history else None
                    files = self.host.save(destination, clock_ref=ref) if ref else self.host.save(destination)
                manifest = self._manifest("auto", final.name, files)
                manifest["seal"] = seal_manifest(manifest, key)
                validate_manifest(manifest, required_files=HOST_FILES, name=final.name)
                self._write_file_exact(staging / MANIFEST, json.dumps(manifest, indent=1).encode("utf-8"))
            self.auto_checkpoints[self.next_row] = manifest
            self._auto_fingerprints[self.next_row] = state_fingerprint(self.host, clock_ref=ref)

    def save_checkpoint(self, kind: str = "manual") -> dict:
        """Save the whole stream state at this input position as one durable transaction."""
        if isinstance(self.scenario, ReplayScenario):
            self.scenario.require_available()
        self.commit_history()
        if kind not in ("manual", "scripted"):
            raise ValueError(f"unsupported session checkpoint kind {kind!r}")
        if self.finished:
            raise ValueError("the stream has been finalised; no further state to save")
        with write_scope(self.storage) as lease:
            storage = Path(lease.canonical_path)
            key = self._save_key()
            stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")
            base_id = f"{self.scenario.id}-r{self.next_row:06d}-{stamp}"
            root = storage / "checkpoints"
            ensure_durable_dir(root, boundary=storage)
            checkpoint_id = base_id
            suffix = 2
            while child_dir(root, checkpoint_id).exists():
                checkpoint_id = f"{base_id}-{suffix}"
                suffix += 1
            final = child_dir(root, checkpoint_id)
            with transaction(final, boundary=storage, publish=True) as staging:
                with pinned_staging_directory(staging) as destination:
                    files = self.host.save(destination)
                for name, rows in (("timeline.jsonl", self.records), ("control.jsonl", self.control_log)):
                    path = staging / name
                    encoded = "".join(dumps(row) + "\n" for row in rows).encode("utf-8")
                    self._write_file_exact(path, encoded)
                    files[name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
                manifest = self._manifest(kind, checkpoint_id, files)
                manifest["seal"] = seal_manifest(manifest, key)
                validate_manifest(manifest, required_files=SESSION_FILES, name=checkpoint_id)
                self._write_file_exact(staging / MANIFEST, json.dumps(manifest, indent=1).encode("utf-8"))
            self.log_control("checkpoint_saved", checkpoint_id=checkpoint_id, kind=kind,
                             composite={n: manifest["identity"][n]["composite_sha256"] for n in ENGINES})
            self.commit_history()
            return manifest

    @classmethod
    def restore(cls, checkpoint_id: str, storage: Path) -> Session:
        """Accept a trusted local checkpoint only if all its members agree.

        Nothing outside the returned object is modified, so a refused restore
        leaves the running session and disk tree untouched.  Any malformed
        content is a refusal (4xx), never an internal error.
        """
        try:
            return cls._accept(checkpoint_id, storage)
        except CheckpointRejected:
            raise
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError, EOFError,
                OSError, pickle.UnpicklingError) as exc:
            raise CheckpointRejected(f"malformed checkpoint content ({type(exc).__name__}: {exc})") from exc

    @classmethod
    def _accept(cls, checkpoint_id: str, storage: Path) -> Session:
        if is_staging_name(checkpoint_id):
            raise CheckpointRejected("an unfinished save cannot be restored")
        directory = child_dir(storage / "checkpoints", checkpoint_id)
        if not is_published_checkpoint(storage, checkpoint_id):
            raise CheckpointRejected("checkpoint persistence outcome is indeterminate and cannot be restored")
        if not directory.is_dir():
            raise CheckpointRejected(f"no checkpoint {checkpoint_id!r} in trusted storage")
        manifest = read_manifest(directory)
        validate_manifest(manifest, required_files=SESSION_FILES, name=checkpoint_id)
        verify_members(directory, manifest["files"], SESSION_FILES)
        verify_seal(manifest, seal_key(storage))  # before anything is unpickled
        require_runtime_identity(manifest)
        identifier = manifest["stream"]["scenario"]
        scenario = SCENARIOS.get(identifier) or load_replay(identifier)
        deployment = scenario.deployment if isinstance(scenario, ReplayScenario) else synthetic_deployment()
        if (isinstance(scenario, ReplayScenario)
                and digest(encoded(scenario.bundle)) != manifest["stream"]["reference_digest"]):
            raise CheckpointRejected("the replay deployment has changed")
        if deployment.describe() != manifest["deployment"]:
            raise CheckpointRejected("the checkpoint was saved under a different deployment manifest")
        verify_engine_payloads(directory, manifest["files"])
        records = _read_jsonl(directory / "timeline.jsonl")
        control = _read_jsonl(directory / "control.jsonl")
        host = ObservationHost.load(deployment, directory, manifest["files"])
        verify_identity(host, manifest, _source_identity(scenario, deployment))
        session = cls(scenario, storage, session_id=safe_id(manifest["session_id"]), deployment=deployment,
                      references=scenario.references if isinstance(scenario, ReplayScenario) else None,
                      host=host, epoch_id=int(manifest["epoch_id"]))
        if session.stream_digest != manifest["stream"]["stream_digest"]:
            raise CheckpointRejected("the input stream no longer matches the checkpointed stream")
        if session.reference_digest != manifest["stream"]["reference_digest"]:
            raise CheckpointRejected("the normal reference no longer matches the checkpointed reference")
        next_row = int(manifest["position"]["next_row"])
        if next_row > session.rows:
            raise CheckpointRejected("the checkpointed position lies beyond the stream")
        session.outages = _valid_outages(manifest["outages"], session.rows, scenario)
        if manifest["outage_prefix"] != session._outage_prefix(next_row):
            raise CheckpointRejected("the outage plan does not match its recorded digest")
        verify_state(host, records, next_row=next_row, trace=session.trace, is_lost=session.is_lost,
                     epoch_id=session.epoch_id)
        if state_positions(host) != manifest["state"]:
            raise CheckpointRejected("restored member positions differ from those recorded at save time")
        _verify_control_log(control, next_row=next_row, rev=int(manifest["rev"]), rows=session.rows,
                            scenario_id=scenario.id)
        session._verify_against_replay(host, records, next_row)
        session.records = records
        session.control_log = control
        session.next_row = next_row
        session.rev = int(manifest["rev"]) + 1
        session.known_revs = {session.rev}
        session.rewinds = [(session.rev, 0)]
        session._rebuild_derived()
        session._report_restore(manifest)
        return session

    def _verify_against_replay(self, host: ObservationHost, records: list[dict], next_row: int) -> None:
        """The decoded state and the timeline must be exactly this stream's at ``next_row``.

        Summary counters can coincide between streams (e.g. two streams at row 3
        with equal history totals), so the full state is compared bit for bit with
        a deterministic replay of the pinned input stream and outage plan.  This
        does not depend on the seal key: a re-sealed state of another stream is
        refused here (independent re-check, C01).
        """
        replay_host, replay_records = self.replay(next_row)
        expected, found = state_fingerprint(replay_host), state_fingerprint(host)
        differing = [name for name in expected if expected[name] != found[name]]
        if differing:
            raise CheckpointRejected(
                f"checkpoint state is not this stream's state at row {next_row}: "
                f"{', '.join(differing)} differ from a replay of the stream to that row")
        if len(records) != len(replay_records):
            raise CheckpointRejected("the timeline length differs from a replay of the stream")
        for saved, replayed in zip(records, replay_records, strict=True):
            if _comparable(saved) != _comparable(replayed):
                raise CheckpointRejected(f"timeline row {saved.get('row')} differs from a replay of the stream")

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
            "accepted_after": ["manifest_schema", "member_hashes", "seal", "nsad_identity", "nsad_payload",
                               "model_identity", "member_positions", "state_history", "stream_replay",
                               "timeline_continuity"],
        }
        self.log_control("restored", **self.restored_from)

    # --------------------------------------------------------------------- seek
    def _auto_base(self, target: int) -> tuple[int, ObservationHost | None]:
        """The newest auto checkpoint at or before ``target`` that passes acceptance."""
        candidates = (self.auto_checkpoints.descending(target) if self.history else
                      sorted((row for row, manifest in self.auto_checkpoints.items()
                             if row <= target and manifest["outage_prefix"] == self._outage_prefix(row)),
                            reverse=True))
        for base in candidates:
            manifest = self.auto_checkpoints[base]
            if manifest["outage_prefix"] != self._outage_prefix(base) or base > len(self.records):
                continue
            directory = self.session_dir / "auto" / f"{base:08d}"
            try:
                validate_manifest(manifest, required_files=HOST_FILES, name=directory.name)
                verify_members(directory, manifest["files"], HOST_FILES)
                verify_seal(manifest, seal_key(self.storage))
                require_runtime_identity(manifest)
                if manifest["stream"]["stream_digest"] != self.stream_digest or int(manifest["epoch_id"]) \
                        != self.epoch_id or manifest["deployment"] != self.deployment.describe():
                    raise CheckpointRejected("auto checkpoint belongs to another stream or deployment")
                verify_engine_payloads(directory, manifest["files"])
                index = None
                if self.history:
                    index = Index()
                    for i in range(0, base, 32):
                        index.add(i, "", self.records[i:min(base, i+32)], [])
                host = ObservationHost.load(self.deployment, directory, manifest["files"], index=index)
                verify_identity(host, manifest, _source_identity(self.scenario, self.deployment))
                prefix = RowWindow(self.records, 0, base) if self.history else self.records[:base]
                verify_state(host, prefix, next_row=base, trace=self.trace,
                             is_lost=self.is_lost, epoch_id=self.epoch_id)
                if state_positions(host) != manifest["state"]:
                    raise CheckpointRejected("auto checkpoint member positions differ from its manifest")
                saved = self._auto_fingerprints.get(base)
                if saved is None:
                    raise CheckpointRejected("auto checkpoint was not saved by this process")
                if state_fingerprint(host, clock_ref=index.reference() if index else None) != saved:
                    raise CheckpointRejected("auto checkpoint state differs from the state this process saved")
            except (CheckpointRejected, OSError, ValueError, KeyError, TypeError, AttributeError,
                    EOFError, pickle.UnpicklingError) as exc:
                del self.auto_checkpoints[base]
                self.log_control("auto_checkpoint_rejected", base_row=base, reason=str(exc))
                continue
            return base, host
        return 0, None

    def advance_to(self, target):
        while self.next_row < target:
            self.advance(min(32, target - self.next_row))

    def seek(self, target: int) -> dict:
        """Move the head to ``target`` by state restoration and recomputation."""
        if isinstance(self.scenario, ReplayScenario):
            self.scenario.require_available()
        self._admission.require_open()
        target = max(0, min(int(target), self.rows))
        origin = self.next_row
        if target == origin and not self.finished:
            return {"method": "none", "from": origin, "to": target, "recomputed_rows": 0}
        if target > origin and not self.finished:
            self.advance_to(target)
            result = {"method": "forward_recompute", "from": origin, "to": self.next_row,
                      "recomputed_rows": self.next_row - origin, "restored_row": None}
            self.log_control("seek", **result)
            self.commit_history()
            return result
        base, host = self._auto_base(target)
        if host is not None:
            method = "checkpoint_restore_and_recompute"
        else:
            host = ObservationHost.start(self.deployment, self.references())
            method = "epoch_start_full_replay"
        new_rev = self._advance_rev()
        self.host = host
        if self.history:
            self.begin_history(base)
        else:
            del self.records[base:]
        self.next_row = base
        self.finished = False
        if isinstance(self.known_revs, Plan):
            self.known_revs.rewind(new_rev, base)
        else:
            self.rewinds.append((new_rev, base))
        self.pending_continuity = {}
        self._rebuild_derived()
        self.advance_to(target)
        result = {"method": method, "from": origin, "to": self.next_row,
                  "recomputed_rows": self.next_row - base, "restored_row": base}
        self.log_control("seek", **result)
        self.commit_history()
        return result

    def keep_since(self, client_rev: int) -> int:
        """Rows a client that last saw ``client_rev`` may keep; later rows must be refetched.

        A revision this session object never issued (another session, an earlier
        restore of the same checkpoint, a previous process) keeps nothing.
        """
        if client_rev not in self.known_revs:
            return 0
        if isinstance(self.known_revs, Plan):
            return self.known_revs.keep(client_rev, self.next_row)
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
            "auto_checkpoint_rows": self.auto_checkpoints.tail(256) if self.history else sorted(self.auto_checkpoints),
            **({"auto_checkpoint_count": len(self.auto_checkpoints),
                "auto_checkpoint_rows_truncated": len(self.auto_checkpoints) > 256} if self.history else {}),
            **({"history_generation": self.history.parts[-1], "durable_head": self.history.frontier["head"]}
               if self.history else {}),
            "tallies": self.tallies,
            "incidents": {name: ledger.summary() for name, ledger in self.incidents.items()},
        }

    def meta(self) -> dict:
        return {
            "session_id": self.session_id,
            "stream_id": self.stream_id,
            "scenario": self.scenario.describe(),
            "memory_conditions": self.scenario.evaluation.envelope
            if isinstance(self.scenario, ReplayScenario) else None,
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


def _source_setup(scenario):
    if isinstance(scenario, ReplayScenario):
        if scenario.references.phase2 is None:
            raise ValueError("this source has no command stream; use the Core replay CLI")
        return scenario.deployment, scenario.references
    deployment = synthetic_deployment()
    return deployment, _fit_synthetic_references(deployment)


def _source_identity(scenario, deployment):
    if isinstance(scenario, ReplayScenario):
        host = ObservationHost.start(deployment, scenario.references)
        return {name: entry["fingerprint"]["composite_sha256"] for name, entry in host.integrity().items()}
    return expected_identity(deployment)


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


_IDENTITY_CACHE: dict[str, dict[str, str]] = {}


def expected_identity(deployment: Deployment) -> dict[str, str]:
    """Composite identity of the engines this deployment builds from its fitted references."""
    key = json.dumps(deployment.describe(), sort_keys=True)
    if key not in _IDENTITY_CACHE:
        host = ObservationHost.start(deployment, _fit_synthetic_references(deployment))
        integrity = host.integrity()
        _IDENTITY_CACHE[key] = {name: integrity[name]["fingerprint"]["composite_sha256"] for name in ENGINES}
    return _IDENTITY_CACHE[key]


#: Record fields that legitimately differ between two computations of the same row.
VOLATILE_RECORD_FIELDS = ("returned_wall_utc", "latency_ms")


def _verify_control_log(
    control: list[dict], *, next_row: int, rev: int, rows: int, scenario_id: str | None = None
) -> None:
    """The control log must satisfy the session's sparse operation-history invariants.

    Invariants:
    * Entries are non-empty, start with ``session_started`` at row 0 (for this
      scenario when given), and are numbered ``0..len(control)-1`` without gaps.
    * Revisions are non-negative integers, monotonically non-decreasing across
      entries, and never exceed the checkpoint's ``rev``.
    * Within any single revision, row positions are monotonically non-decreasing.
    * Past-revision entries (``entry["rev"] < rev``) remain in place as history
      and are bounded only by ``0 <= row <= rows + 1`` (``rows + 1`` is reached
      when an earlier revision ran to ``finished`` before rewinding).
    * Current-revision entries (``entry["rev"] == rev``) need not exist yet
      (e.g. a scripted checkpoint saved during backward-seek recomputation
      before the new revision logs its first control entry); every entry with
      ``entry["rev"] == rev`` must satisfy ``0 <= row <= next_row``.
    """
    if rev < 0 or not 0 <= next_row <= rows:
        raise CheckpointRejected("checkpoint revision or position is out of range")
    if not control:
        raise CheckpointRejected("the control log is empty")
    if [entry.get("index") for entry in control] != list(range(len(control))):
        raise CheckpointRejected("the control log is not numbered consecutively")
    first = control[0]
    if (first.get("type") != "session_started" or first.get("row") != 0
            or (scenario_id is not None and first.get("scenario") != scenario_id)):
        raise CheckpointRejected("the control log does not begin with this stream's session_started entry")
    for entry in control:
        if not (isinstance(entry.get("type"), str) and entry["type"] and entry.get("origin") == "control"
                and isinstance(entry.get("wall_utc"), str) and entry["wall_utc"]):
            raise CheckpointRejected("a control log entry is missing required control metadata")
        if not all(isinstance(entry.get(key), int) and not isinstance(entry.get(key), bool)
                   for key in ("row", "rev")):
            raise CheckpointRejected("a control log entry has no valid row or revision")
        if entry["rev"] < 0:
            raise CheckpointRejected("a control log entry has no valid row or revision")
        if entry["rev"] > rev:
            raise CheckpointRejected("the control log holds a revision later than the checkpoint's")
        max_row = next_row if entry["rev"] == rev else rows + 1
        if not 0 <= entry["row"] <= max_row:
            if entry["rev"] == rev and 0 <= entry["row"] <= rows + 1:
                raise CheckpointRejected("the control log does not end at the checkpointed position")
            raise CheckpointRejected("a control log entry has no valid row or revision")
    for earlier, later in zip(control, control[1:], strict=False):
        if later["rev"] < earlier["rev"] or (later["rev"] == earlier["rev"] and later["row"] < earlier["row"]):
            raise CheckpointRejected("the control log goes back in revision or, within a revision, in row")


def _comparable(record: dict) -> str:
    return dumps({key: value for key, value in record.items() if key not in VOLATILE_RECORD_FIELDS})


def _read_jsonl(path: Path) -> list[dict]:
    rows = []
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise CheckpointRejected(f"{path.name} holds a non-object line")
                    rows.append(row)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CheckpointRejected(f"{path.name} is not valid JSON lines: {exc}") from exc
    return rows


def _valid_outages(raw: list, rows: int, scenario: Scenario) -> list[list[Any]]:
    """The saved outage plan: well formed, within the stream, containing the scenario's own."""
    outages: list[list[Any]] = []
    for item in raw:
        if (not isinstance(item, list) or len(item) != 3 or type(item[0]) is not int
                or not (item[1] is None or type(item[1]) is int) or item[2] not in ("scenario", "operator")
                or not 0 <= item[0] <= rows or (item[1] is not None and not item[0] < item[1] <= rows + 1)):
            raise CheckpointRejected(f"malformed outage interval {item!r}")
        outages.append(list(item))
    scripted = sorted([a, b] for a, b, source in outages if source == "scenario")
    if scripted != sorted([a, b] for a, b in scenario.outages):
        raise CheckpointRejected("the outage plan does not contain exactly the scenario's outages")
    return outages


def list_checkpoints(storage: Path) -> list[dict]:
    """Checkpoints in trusted local storage whose publication durability was confirmed, newest first.

    Listing checks the post-commit snapshot (``state/checkpoint-list.json``)
    and manifest validity; the full acceptance runs on restore.
    """
    published_ids = read_published_checkpoint_ids(storage)
    if not published_ids:
        return []
    root = storage / "checkpoints"
    found = []
    if root.is_dir() and not root.is_symlink():
        for directory in root.iterdir():
            if (
                not directory.is_dir()
                or directory.is_symlink()
                or is_staging_name(directory.name)
                or directory.name not in published_ids
            ):
                continue
            try:
                manifest = read_manifest(directory)
                validate_manifest(manifest, required_files=SESSION_FILES, name=directory.name)
            except CheckpointRejected:
                continue
            found.append({key: manifest[key] for key in (
                "checkpoint_id", "kind", "created_utc", "session_id", "stream", "epoch_id",
                "rev", "position", "ledger", "nsad", "execution")}
                | {"composite": {n: manifest["identity"][n]["composite_sha256"] for n in ENGINES}})
    return sorted(found, key=lambda m: m["created_utc"], reverse=True)
