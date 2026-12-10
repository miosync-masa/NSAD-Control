"""Checkpoint transactions: durable all-or-nothing saves and strict acceptance.

A checkpoint is one transaction over the whole observation state of a stream:
the rate preprocessor, both engines, the adapter's valid-observation clocks,
the input position, the timeline and the outage plan.  Two rules follow.

* **Save** writes every member into a hidden staging directory, makes it
  durable and only then renames it into place.  A save that is interrupted
  leaves no directory under a checkpoint name, so it can never be restored.
* **Acceptance** never trusts a shared identifier or a manifest hash alone.
  Each member is decoded and its own position is compared with the timeline
  and with the input stream before the running session is replaced.  A
  checkpoint whose members come from different positions is refused, even when
  every file hash matches its manifest.

Acceptance runs in layers, each sufficient on its own for the mixes it covers
(independent QA #2 re-audit, C01 / M02):

1. **Structure** of the manifest, with a 4xx refusal for any malformed field.
2. **Members**: exactly the required files, each with its recorded size and
   SHA-256.
3. **Seal**: an HMAC-SHA256, under a key kept in the storage root, over the
   whole manifest (stream digest, position, every member digest).  A member
   and its manifest entry copied from another checkpoint, or any edited
   manifest field, breaks the seal.  It is checked before any member is
   unpickled.
4. **NSAD payload**: the digest NSAD wrote inside each engine file is
   recomputed and must equal the manifest's declaration.
5. **State content**: what every decoded member reports about its own history
   must equal the timeline it is restored with: positions and clocks, and for
   each engine the CUSUM cumulative ledger, the per-status operation counts,
   the cumulative Stage 2 / audit work and the episode and notification totals
   of both lifecycle channels.  Two streams at the same row differ here even
   when their counters coincide.

6. **Same-stream replay** (run by ``Session``): the pinned input stream and
   outage plan are recomputed from the epoch start to the saved row; the
   decoded state must equal that replay bit for bit (``state_fingerprint``)
   and the timeline must equal the replayed rows.  Summary counters can
   coincide between streams; a replay cannot, and it needs no key, so a
   re-sealed state of another stream is refused here (independent re-check).

The seal key is published only once complete (``ensure_seal_key``) and is
never created on the restore path.

Positions come from the public ``operational_summary()`` of each engine and
``get_state()`` of the preprocessor; the history totals come from the engine's
public ``get_state_dict()`` for the pinned state formats only
(``docs/nsad_field_mapping.md``).
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import pickle
import shutil
import uuid
from collections import Counter, deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

from .observer import ENGINES, PHASE2, ObservationHost, sha256_file
from .provenance import runtime_provenance

CHECKPOINT_FORMAT = "nsad_control_checkpoint_v3"
#: Members written by :meth:`ObservationHost.save`.
HOST_FILES = ("core.ckpt", "phase2.ckpt", "rates.pkl", "adapter.json")
#: A restorable checkpoint also carries the integrator's timeline and control log.
SESSION_FILES = (*HOST_FILES, "timeline.jsonl", "control.jsonl")
MANIFEST = "manifest.json"
_ENGINE_FILES = {"core.ckpt", "phase2.ckpt"}
#: Storage-local key of the checkpoint seal (created on first use, owner-only).
SEAL_KEY_PATH = Path("state") / "checkpoint-seal.key"
SEAL_ALGORITHM = "hmac-sha256"
#: Engine state formats whose history totals acceptance knows how to read.
STATE_FORMATS = {"core": "nsad_stateful_streaming_v3", "phase2": "nsad_phase2_context_streaming_v2"}


class CheckpointRejected(ValueError):
    """A checkpoint failed acceptance; the running session was not touched."""

    def __init__(self, reason: str, failures: list[str] | None = None) -> None:
        self.failures = failures or [reason]
        super().__init__(reason if not failures else f"{reason}: " + "; ".join(failures[:6]))


# ------------------------------------------------------------------ durability
def _fsync_file(path: Path) -> None:
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):  # not every filesystem allows a directory fsync
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def is_staging_name(name: str) -> bool:
    return name.startswith(".")


@contextlib.contextmanager
def transaction(final: Path) -> Iterator[Path]:
    """Yield a staging directory that becomes ``final`` only if the block completes.

    The staging name starts with ``.``, which no checkpoint identifier may, so an
    interrupted save is never listed or restorable.  On any error the staging
    directory is removed and ``final`` is left as it was.
    """
    if final.exists():
        raise FileExistsError(f"{final.name} already exists")
    staging = final.parent / f".{final.name}.staging-{uuid.uuid4().hex[:12]}"
    final.parent.mkdir(parents=True, exist_ok=True)
    staging.mkdir()
    try:
        yield staging
        for path in staging.iterdir():
            _fsync_file(path)
        _fsync_dir(staging)
        staging.rename(final)
        _fsync_dir(final.parent)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def remove_stale_staging(root: Path) -> int:
    """Remove staging directories left by an interrupted save (never valid)."""
    removed = 0
    if root.is_dir():
        for path in root.iterdir():
            if path.is_dir() and is_staging_name(path.name) and ".staging-" in path.name:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
    return removed


# ------------------------------------------------------------------- manifest
def _require(condition: bool, failures: list[str], message: str) -> None:
    if not condition:
        failures.append(message)


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def validate_manifest(manifest: Any, *, required_files: tuple[str, ...], name: str | None) -> None:
    """Structure, required members and verification metadata of a manifest."""
    failures: list[str] = []
    if not isinstance(manifest, dict):
        raise CheckpointRejected("manifest is not a JSON object")
    if manifest.get("format") != CHECKPOINT_FORMAT:
        raise CheckpointRejected(f"unsupported checkpoint format {manifest.get('format')!r}")
    for key, kind in (("checkpoint_id", str), ("kind", str), ("created_utc", str), ("session_id", str),
                      ("stream", dict), ("epoch_id", int), ("rev", int), ("position", dict),
                      ("outages", list), ("outage_prefix", str), ("deployment", dict), ("files", dict),
                      ("identity", dict), ("execution", dict), ("ledger", dict), ("nsad", dict),
                      ("state", dict), ("seal", dict)):
        _require(isinstance(manifest.get(key), kind) and (kind is not int or _is_int(manifest.get(key))),
                 failures, f"manifest field {key!r} is missing or not a {kind.__name__}")
    if failures:
        raise CheckpointRejected("incomplete manifest", failures)
    _require(manifest["epoch_id"] >= 0, failures, "epoch_id must be non-negative")
    _require(manifest["rev"] >= 0, failures, "rev must be non-negative")
    allowed_kinds = ("manual", "scripted") if set(required_files) == set(SESSION_FILES) else ("auto",)
    _require(manifest["kind"] in allowed_kinds, failures,
             f"checkpoint kind {manifest['kind']!r} is not valid for this checkpoint set")
    if name is not None:
        _require(manifest["checkpoint_id"] == name, failures, "checkpoint_id does not name its directory")
    files = manifest["files"]
    _require(set(files) == set(required_files), failures,
             f"file list {sorted(files)} differs from the required set {sorted(required_files)}")
    for member in required_files:
        entry = files.get(member)
        if member not in files:
            continue  # reported by the set comparison above
        if not isinstance(entry, dict):
            failures.append(f"{member}: verification entry is not an object")
            continue
        _require(_is_hex64(entry.get("sha256")), failures, f"{member}: sha256 missing or malformed")
        _require(_is_int(entry.get("bytes")) and entry["bytes"] >= 0, failures, f"{member}: byte size missing")
        if member in _ENGINE_FILES:
            _require(_is_hex64(entry.get("nsad_payload_sha256")), failures,
                     f"{member}: NSAD payload digest missing")
        extra = set(entry) - {"sha256", "bytes", "nsad_payload_sha256"}
        _require(not extra, failures, f"{member}: unexpected verification fields {sorted(extra)}")
    position = manifest["position"]
    _require(_is_int(position.get("next_row")) and position["next_row"] >= 0, failures, "position.next_row")
    stream = manifest["stream"]
    for key in ("stream_id", "scenario", "stream_digest", "reference_digest"):
        _require(isinstance(stream.get(key), str), failures, f"stream.{key} missing")
    _require(isinstance(manifest["outage_prefix"], str), failures, "outage_prefix")
    for name_ in ENGINES:
        _require(isinstance(manifest["identity"].get(name_), dict)
                 and _is_hex64(manifest["identity"][name_].get("composite_sha256")), failures,
                 f"identity.{name_}.composite_sha256 missing")
    nsad = manifest["nsad"]
    _require(_is_hex64(nsad.get("wheel_sha256")), failures, "nsad.wheel_sha256 missing")
    _require(isinstance(nsad.get("source_commit"), str) and len(nsad["source_commit"]) == 40, failures,
             "nsad.source_commit missing")
    if failures:
        raise CheckpointRejected("incomplete manifest", failures)


def verify_members(directory: Path, files: dict, required_files: tuple[str, ...]) -> None:
    """Exactly the required members, each with its recorded size and SHA-256."""
    failures: list[str] = []
    present = {p.name for p in directory.iterdir()}
    expected = set(required_files) | {MANIFEST}
    _require(present == expected, failures,
             f"directory holds {sorted(present)}, expected exactly {sorted(expected)}")
    for member in required_files:
        path = directory / member
        if not path.is_file():
            failures.append(f"{member} is missing")
            continue
        if path.stat().st_size != files[member]["bytes"]:
            failures.append(f"checkpoint file {member} does not match its manifest (size)")
        elif sha256_file(path) != files[member]["sha256"]:
            failures.append(f"checkpoint file {member} does not match its manifest")
    if failures:
        raise CheckpointRejected("checkpoint files rejected", failures)


# ---------------------------------------------------------------------- seal
def _key_temporaries(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f".{path.name}.*.tmp")) if path.parent.is_dir() else []


def seal_key(storage: Path) -> bytes:
    """Read the storage root's seal key.  Never creates or replaces it.

    A missing or damaged key means checkpoints of this storage cannot be
    verified: acceptance refuses them (a lost key is never silently replaced
    by a new one on the restore path).
    """
    path = storage / SEAL_KEY_PATH
    try:
        key = path.read_bytes()
    except FileNotFoundError:
        raise CheckpointRejected("this storage has no seal key; its checkpoints cannot be verified") from None
    if len(key) != 32:
        raise CheckpointRejected("the storage seal key is damaged; checkpoints cannot be verified")
    return key


def ensure_seal_key(storage: Path) -> tuple[bytes, str | None]:
    """The seal key for saving: created on first use, published only once complete.

    The 32 random bytes are written and fsynced under a temporary name and then
    hard-linked to the final name, which fails if it already exists; so the final
    name never shows a partial key, even if the process is killed while creating
    it (independent re-check, added Major).  Unfinished temporaries are removed.
    A key that is present but damaged (e.g. the zero-length key an interrupted
    first save of an earlier version left behind) is moved aside under a
    ``.damaged-*`` name and replaced; checkpoints sealed with the old key stay
    refused.  Returns the key and, if one was moved aside, its new name.
    """
    path = storage / SEAL_KEY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    for temporary in _key_temporaries(path):
        temporary.unlink(missing_ok=True)
    replaced = None
    try:
        return seal_key(storage), None
    except CheckpointRejected:
        if path.exists():
            replaced = f"{path.name}.damaged-{uuid.uuid4().hex[:12]}"
            os.replace(path, path.with_name(replaced))
            _fsync_dir(path.parent)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(os.urandom(32))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)  # atomic, and never replaces a key another writer published
        except FileExistsError:
            pass
        _fsync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)
    return seal_key(storage), replaced


def _sealed_body(manifest: dict) -> bytes:
    body = {key: value for key, value in manifest.items() if key != "seal"}
    # Normalise through JSON so that the in-memory manifest and the file agree.
    return json.dumps(json.loads(json.dumps(body)), sort_keys=True, separators=(",", ":")).encode("utf-8")


def seal_manifest(manifest: dict, key: bytes) -> dict:
    """Bind every member, the stream and the position into one keyed digest."""
    return {
        "algorithm": SEAL_ALGORITHM,
        "key_id": hashlib.sha256(key).hexdigest()[:16],
        "mac": hmac.new(key, _sealed_body(manifest), hashlib.sha256).hexdigest(),
    }


def verify_seal(manifest: dict, key: bytes) -> None:
    """Refuse a manifest whose members or metadata were combined or edited after the save."""
    seal = manifest["seal"]
    failures: list[str] = []
    _require(set(seal) == {"algorithm", "key_id", "mac"} and seal.get("algorithm") == SEAL_ALGORITHM
             and isinstance(seal.get("key_id"), str) and _is_hex64(seal.get("mac")), failures,
             "seal is malformed")
    if failures:
        raise CheckpointRejected("checkpoint seal rejected", failures)
    if seal["key_id"] != hashlib.sha256(key).hexdigest()[:16]:
        raise CheckpointRejected("checkpoint seal rejected",
                                 ["the checkpoint was sealed under another storage's key"])
    if not hmac.compare_digest(seal["mac"], seal_manifest(manifest, key)["mac"]):
        raise CheckpointRejected("checkpoint seal rejected", [
            "the manifest or a member entry was combined from another save or edited after the save"])


def verify_engine_payloads(directory: Path, files: dict) -> None:
    """The NSAD payload digest declared in the manifest must be the one inside each engine file.

    Run only after the seal has been verified: the envelope is unpickled here.
    """
    failures: list[str] = []
    for member in sorted(_ENGINE_FILES):
        try:
            envelope = pickle.loads((directory / member).read_bytes())
        except Exception as exc:  # noqa: BLE001 - any decoding failure refuses the checkpoint
            failures.append(f"{member}: NSAD envelope is unreadable ({type(exc).__name__})")
            continue
        payload = envelope.get("payload_bytes") if isinstance(envelope, dict) else None
        if not isinstance(payload, bytes):
            failures.append(f"{member}: NSAD envelope carries no payload")
            continue
        actual = hashlib.sha256(payload).hexdigest()
        _require(actual == envelope.get("sha256"), failures,
                 f"{member}: NSAD payload differs from the digest inside its envelope")
        _require(actual == files[member]["nsad_payload_sha256"], failures,
                 f"{member}: NSAD payload differs from the digest declared in the manifest")
    if failures:
        raise CheckpointRejected("NSAD payload rejected", failures)


def _canonical(value: Any) -> Any:
    """A JSON-encodable, bit-exact image of a state value (floats as hex, arrays by bytes)."""
    if isinstance(value, dict):
        items = [[_canonical(k), _canonical(v)] for k, v in value.items()]
        return ["dict", sorted(items, key=lambda item: json.dumps(item[0], separators=(",", ":")))]
    if isinstance(value, (list, tuple, deque)):
        return [type(value).__name__, [_canonical(v) for v in value]]
    if isinstance(value, (set, frozenset)):
        items = [_canonical(v) for v in value]
        return [type(value).__name__, sorted(items, key=lambda item: json.dumps(item, separators=(",", ":")))]
    if isinstance(value, np.ndarray):
        if value.dtype == object:
            return ["object_array", list(value.shape), [_canonical(v) for v in value.ravel()]]
        data = np.ascontiguousarray(value).tobytes()
        return ["array", value.dtype.str, list(value.shape), hashlib.sha256(data).hexdigest()]
    if isinstance(value, np.generic):
        return ["scalar", value.dtype.str, value.tobytes().hex()]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return ["int", str(value)]
    if isinstance(value, float):
        return ["float", value.hex()]
    if isinstance(value, (bytes, bytearray)):
        data = bytes(value)
        # NSAD nests some sub-states (e.g. the lifecycle ring buffers) as pickles; pickle bytes
        # are not canonical (memo order), so compare what they decode to.
        if len(data) > 2 and data[0] == 0x80 and 2 <= data[1] <= 5:
            try:
                decoded = pickle.loads(data)
            except Exception:  # noqa: BLE001 - not a pickle after all: compare the bytes
                return ["bytes", data.hex()]
            return ["pickled", _canonical(decoded)]
        return ["bytes", data.hex()]
    if hasattr(value, "__dict__") and not callable(value):
        cls = type(value)
        return ["object", f"{cls.__module__}.{cls.__qualname__}", _canonical(vars(value))]
    raise CheckpointRejected(f"state holds a value of type {type(value).__name__} that cannot be compared")


def _digest(value: Any) -> str:
    encoded = json.dumps(_canonical(value), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def state_fingerprint(host: ObservationHost) -> dict[str, str]:
    """Bit-exact digests of everything a host carries forward: both engines' full state
    (``get_state_dict()``), the preprocessor state and the adapter's valid-observation clocks.

    Two hosts with equal fingerprints continue identically from here on, whatever
    their summary counters say (independent re-check, C01).
    """
    fingerprint = {name: _digest(host.engines[name].get_state_dict()) for name in ENGINES}
    fingerprint["rates"] = _digest(host.rates.get_state())
    fingerprint["adapter"] = _digest({"clocks": {name: host.clocks[name].state() for name in ENGINES},
                                      "clock_consistent": dict(host.clock_consistent)})
    return fingerprint


def require_runtime_identity(manifest: dict) -> dict:
    """The checkpoint must have been written by, and be restored into, the pinned NSAD."""
    provenance = runtime_provenance()
    failures: list[str] = []
    _require(provenance["status"] == "VERIFIED", failures,
             f"installed NSAD is not verified ({provenance['status']})")
    pin = provenance.get("pin") or {}
    _require(manifest["nsad"]["wheel_sha256"] == pin.get("wheel_sha256"), failures,
             "checkpoint wheel SHA-256 differs from the pinned wheel")
    _require(manifest["nsad"]["wheel_sha256"] == provenance.get("installed_wheel_sha256"), failures,
             "checkpoint wheel SHA-256 differs from the installed wheel")
    _require(manifest["nsad"]["source_commit"] == pin.get("source_commit"), failures,
             "checkpoint NSAD source commit differs from the pin")
    if failures:
        raise CheckpointRejected("NSAD identity rejected", failures)
    return provenance


# --------------------------------------------------------- state consistency
def _same_float(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return float(a) == float(b) or (np.isnan(float(a)) and np.isnan(float(b)))


def state_positions(host: ObservationHost) -> dict:
    """The input position each restored member reports about itself."""
    rates = host.rates.get_state()
    engines = {}
    for name in ENGINES:
        summary = host.engines[name].operational_summary()
        engines[name] = {
            "cumulative_valid_frames": int(summary["cumulative_valid_frames"]),
            "last_frame_id": None if summary["last_frame_id"] is None else int(summary["last_frame_id"]),
            "last_timestamp": None if summary["last_timestamp"] is None else float(summary["last_timestamp"]),
            "n_comm_loss_events": int(summary["n_comm_loss_events"]),
            "clock_entries": len(host.clocks[name]),
        }
        if name == PHASE2:
            engines[name]["last_context_tag"] = summary["last_context_tag"]
            engines[name]["frozen_cumulative_ledger_hex"] = float(summary["frozen_cumulative_ledger"]).hex()
    return {
        "rates": {"last_id": rates["last_id"], "previous_time": rates["previous_time"],
                  "last_finite_time": rates["last_finite_time"], "pending_loss": rates["pending_loss"]},
        "engines": engines,
    }


def _history_failures(host: ObservationHost, records: list[dict], name: str, losses: int,
                      failures: list[str]) -> None:
    """What an engine's state says about its own history must equal the timeline.

    These totals are fed by every frame the engine processed, so a state taken
    from another stream (or another position) at the same row disagrees even
    when frame counters and clocks coincide.
    """
    state = host.engines[name].get_state_dict()
    if state.get("format_version") != STATE_FORMATS[name]:
        failures.append(f"{name} state format {state.get('format_version')!r} is not the pinned one")
        return
    frames = [record for record in records if record["kind"] == "frame"]
    operations = Counter(record[name]["status"] for record in frames)
    if losses:
        operations["COMM_LOSS_GAP"] += losses
    reported = {status: int(count) for status, count in sorted(state["op_counts"].items()) if count}
    expected = dict(sorted(operations.items()))
    _require(reported == expected, failures,
             f"{name} engine's per-status counts {reported} differ from the timeline {expected}")

    cusum = state["cusum_state"]
    ledgers = [record[name]["ledger"] for record in frames if record[name]["ledger"] is not None]
    expected_ledger = float(ledgers[-1]) if ledgers else 0.0
    _require(float(cusum["frozen_cum_ledger"]).hex() == expected_ledger.hex(), failures,
             f"{name} engine's cumulative ledger {float(cusum['frozen_cum_ledger'])!r} differs from the "
             f"timeline {expected_ledger!r}")

    gate2 = [record[name]["gate2"] or {} for record in frames]
    if all(item.get("stage2_evaluations") is not None and item.get("audit_evaluations") is not None
           for item in gate2):
        stage2 = sum(item["stage2_evaluations"] for item in gate2)
        audit = sum(item["audit_evaluations"] for item in gate2)
        _require(int(cusum["cumulative_stage2_eval_frames"]) == stage2, failures,
                 f"{name} engine's cumulative Stage 2 work differs from the timeline")
        _require(int(cusum["cumulative_extra_audit_frames"]) == audit, failures,
                 f"{name} engine's cumulative audit work differs from the timeline")

    events = [event for record in records for event in record["events"] if event.get("engine") == name]
    for channel, key in (("realtime", "lifecycle_realtime_state"), ("retrospective", "lifecycle_retro_v51_state")):
        lifecycle = state[key]
        episodes = sum(1 for event in events if event["type"] == "episode" and event.get("channel") == channel)
        notices = sum(1 for event in events if event["type"] == "decision" and event.get("channel") == channel
                      and event.get("emits_notification"))
        _require(int(lifecycle["total_diagnosed_episodes"]) == episodes, failures,
                 f"{name} engine's {channel} episode total differs from the timeline")
        _require(int(lifecycle["total_emitted_notifications"]) == notices, failures,
                 f"{name} engine's {channel} notification total differs from the timeline")


def verify_state(host: ObservationHost, records: list[dict], *, next_row: int, trace: Any,
                 is_lost: Any, epoch_id: int) -> None:
    """Every member must stand at ``next_row`` of the same timeline.

    The comparison uses the timeline that will be served after acceptance and
    the deterministic input stream.  Any member from another position (or
    another stream) is refused.
    """
    failures: list[str] = []
    _require(len(records) == next_row, failures,
             f"timeline holds {len(records)} rows, position is {next_row}")
    last = None  # last delivered row
    last_observable = None  # last delivered row the preprocessor could observe
    for index, record in enumerate(records):
        if record.get("row") != index or record.get("seq") != index:
            failures.append(f"timeline row {index} is out of order")
            break
        lost = is_lost(index)
        if record.get("kind") != ("lost" if lost else "frame"):
            failures.append(f"timeline row {index} kind {record.get('kind')!r} disagrees with the outage plan")
            break
        if record.get("epoch_id") != epoch_id:
            failures.append(f"timeline row {index} belongs to epoch {record.get('epoch_id')}")
            break
        if not lost:
            if (record.get("frame_id") != int(trace.frame_ids[index])
                    or not _same_float(record.get("timestamp"), trace.timestamps[index])
                    or record.get("tag") != trace.tags[index]):
                failures.append(f"timeline row {index} does not carry input frame {index}")
                break
            last = index
            if record["preprocessor"]["observable"]:
                last_observable = index
    if failures:
        raise CheckpointRejected("timeline rejected", failures)

    positions = state_positions(host)
    rates = positions["rates"]
    if last is None:
        _require(rates["last_id"] is None and rates["previous_time"] is None
                 and host.rates.get_state()["previous"] is None, failures,
                 "preprocessor has input although the timeline has none")
    else:
        frame_id = int(trace.frame_ids[last])
        timestamp = float(trace.timestamps[last])
        _require(rates["last_id"] == frame_id, failures,
                 f"preprocessor stands at frame {rates['last_id']}, timeline at frame {frame_id}")
        _require(_same_float(rates["previous_time"], timestamp), failures,
                 "preprocessor timestamp differs from the timeline")
        previous = host.rates.get_state()["previous"]
        _require(previous is not None and np.array_equal(np.asarray(previous, dtype=np.float64),
                                                          trace.values[last], equal_nan=True),
                 failures, "preprocessor holds a different previous frame")
    notified = any(event["type"] == "comm_loss" and event["origin"] == "preprocessor"
                   and event["form"] == "explicit_notification"
                   for record in records[(last + 1 if last is not None else 0):] for event in record["events"])
    _require(rates["pending_loss"] == notified, failures, "preprocessor outage state differs from the timeline")

    for name in ENGINES:
        engine = positions["engines"][name]
        valid = [record for record in records if record["kind"] == "frame"
                 and record[name]["valid_index"] is not None]
        losses = sum(1 for record in records for event in record["events"]
                     if event["type"] == "comm_loss" and event["origin"] == name)
        if last is None:
            _require(engine["last_frame_id"] is None and engine["last_timestamp"] is None, failures,
                     f"{name} engine has input although the timeline has none")
        else:
            _require(engine["last_frame_id"] == int(trace.frame_ids[last]), failures,
                     f"{name} engine stands at frame {engine['last_frame_id']}, timeline at "
                     f"{int(trace.frame_ids[last])}")
            _require(_same_float(engine["last_timestamp"], trace.timestamps[last]), failures,
                     f"{name} engine timestamp differs from the timeline")
        _require(engine["cumulative_valid_frames"] == len(valid), failures,
                 f"{name} engine counted {engine['cumulative_valid_frames']} valid frames, timeline {len(valid)}")
        _require(engine["n_comm_loss_events"] == losses, failures,
                 f"{name} engine recorded {engine['n_comm_loss_events']} outage events, timeline {losses}")
        clock = host.clocks[name]
        _require(len(clock) == len(valid), failures,
                 f"{name} valid clock has {len(clock)} entries, timeline {len(valid)}")
        if len(clock) == len(valid):
            for k, record in enumerate(valid):
                if (record[name]["valid_index"] != k or clock.rows[k] != record["row"]
                        or clock.frame_ids[k] != record["frame_id"]
                        or not _same_float(clock.timestamps[k], record["timestamp"])):
                    failures.append(f"{name} valid clock entry {k} does not map to its timeline frame")
                    break
        _history_failures(host, records, name, losses, failures)
        if name == PHASE2:
            expected_tag = None if last_observable is None else trace.tags[last_observable]
            _require(engine["last_context_tag"] == expected_tag, failures,
                     "phase2 context tag differs from the timeline")
            ledgers = [record[name]["ledger"] for record in records
                       if record["kind"] == "frame" and record[name]["ledger"] is not None]
            if ledgers:
                _require(float(ledgers[-1]).hex() == engine["frozen_cumulative_ledger_hex"], failures,
                         "phase2 ledger differs from the timeline")
    if failures:
        raise CheckpointRejected("checkpoint members disagree on their position or history", failures)


def verify_identity(host: ObservationHost, manifest: dict, expected: dict[str, str]) -> None:
    """Fitted models must be the ones this deployment builds and the manifest declares."""
    failures: list[str] = []
    integrity = host.integrity()
    for name in ENGINES:
        loaded = integrity[name]["fingerprint"]["composite_sha256"]
        _require(loaded == manifest["identity"][name]["composite_sha256"], failures,
                 f"{name} model identity differs from the manifest")
        _require(loaded == expected[name], failures,
                 f"{name} model identity differs from this deployment's fitted reference")
    if failures:
        raise CheckpointRejected("model identity rejected", failures)


def read_manifest(directory: Path) -> Any:
    path = directory / MANIFEST
    if not path.is_file():
        raise CheckpointRejected("checkpoint has no manifest")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CheckpointRejected(f"manifest is unreadable: {exc}") from exc
