"""Replay history. Immutable JSONL batches, authenticated durable frontier, disposable indexes."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import threading
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path

from .blocks import scratch
from .checkpoints import seal_key, seal_manifest, verify_seal
from .jsonsafe import dumps
from .persistence import (
    PersistenceIndeterminateError,
    RevisionStateError,
    StorageOwnershipError,
    verify_write_lease,
    write_scope,
)

ENGINES = ("core", "phase2")
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC


def identity(fd):
    st = os.fstat(fd)
    return st.st_dev, st.st_ino


def read_file(fd, name):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd), "rb") as f:
        return f.read()


def boundary(point):
    """Fault injection point."""


class DiskMap(Mapping):
    def __init__(self):
        self.db = scratch()
        self.db.execute("CREATE TABLE items(k PRIMARY KEY, data TEXT)")

    def __setitem__(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO items VALUES(?,?)", (key, dumps(value)))

    def __getitem__(self, key):
        row = self.db.execute("SELECT data FROM items WHERE k=?", (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return json.loads(row[0])

    def __delitem__(self, key):
        self.db.execute("DELETE FROM items WHERE k=?", (key,))

    def pop(self, key, default=None):
        value = self.get(key, default)
        del self[key]
        return value

    def __iter__(self):
        return (row[0] for row in self.db.execute("SELECT k FROM items ORDER BY k"))

    def __len__(self):
        return self.db.execute("SELECT COUNT(*) FROM items").fetchone()[0]

    def tail(self, limit):
        rows = self.db.execute("SELECT k FROM items ORDER BY k DESC LIMIT ?", (limit,))
        return [k for (k,) in rows][::-1]

    def descending(self, target):
        return (row[0] for row in self.db.execute("SELECT k FROM items WHERE k<=? ORDER BY k DESC", (target,)))


class Admission:
    """One stop latch across revision issuance and all live generations of a runner."""

    def __init__(self, verify_revision=None, lease=None):
        self.lock = threading.RLock()
        self.error = None
        self.verify_revision = verify_revision
        self.lease = lease

    def check_owner(self):
        # Existing pins can outlive a write failure, but never a displaced root.
        with self.lock:
            if self.error and self.error.status == "OWNERSHIP_LOST":
                raise StorageOwnershipError(self.error.status, self.error.reason)
            if self.lease is not None and self.lease.persistence_healthy:
                try:
                    self.lease.verify_still_valid()
                except StorageOwnershipError as exc:
                    self.stop(exc, replace=True)
                    raise

    def require_read(self):
        """Check live evidence at each new admission, independently of status polling."""
        with self.lock:
            self.require_open()
            self.check_owner()
            if self.lease is not None and not self.lease.persistence_healthy:
                self.stop(PersistenceIndeterminateError(self.lease.reason or "persistence indeterminate"))
                self.require_open()
            if self.verify_revision is not None:
                self.verify_revision()
                # A rename during the revision read takes priority over a missing file.
                self.check_owner()
                self.require_open()

    def stop(self, exc, *, replace=False):
        with self.lock:
            if self.error is None or replace:
                # Keep only the reason. A traceback could retain an entire reader or session.
                self.error = RevisionStateError(exc.status, exc.reason, found_last_rev=exc.found_last_rev,
                                                recorded_max_rev=exc.recorded_max_rev)

    def require_open(self):
        with self.lock:
            if self.error is not None:
                raise RevisionStateError(self.error.status, self.error.reason)


class Projection:
    """A bad shared index revokes its own outstanding pins, even after write-stop."""

    def __init__(self, admission):
        self.admission = admission
        self.lock = admission.lock
        self.damage = None

    def invalidate(self, exc):
        with self.lock:
            if self.damage is None:
                self.damage = str(exc)
            self.admission.stop(exc)

    def check_pin(self):
        with self.lock:
            self.admission.check_owner()
            if self.damage is not None:
                raise RevisionStateError("STORAGE_IO_ERROR", self.damage)

    @contextmanager
    def clock_read(self, *, pinned=False):
        with self.lock:
            if pinned:
                self.check_pin()
            else:
                self.admission.require_read()
            try:
                yield
            except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
                fault = RevisionStateError("STORAGE_IO_ERROR", f"invalid clock projection: {exc}")
                self.invalidate(fault)
                raise fault from exc


class Axis(Sequence):
    def __init__(self, clock, col):
        self.clock, self.col = clock, col

    def __len__(self):
        with self.clock.projection.lock:
            return self.clock.valid[self.clock.engine]

    def __getitem__(self, i):
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError(i)
        return self.clock.coordinate(i)[self.col]


def clock_proof(key, engine, i, coords):
    # Only the original projection (or a verified rebuild) can mint this binding.
    return hmac.digest(key, dumps((engine, i, *coords)).encode(), "sha256")


class Clock:
    """Only the in-flight batch is ahead of the persisted clock projection."""

    def __init__(self, index, engine):
        self.lock = index.lock
        self.projection = index.projection
        self.valid, self.engine = index.valid, engine
        self.db, self.key = index.db, index.clock_key
        self.digest = index.clock_hash[engine]
        self.pending = []

    @property
    def frame_ids(self):
        return Axis(self, 0)

    @property
    def timestamps(self):
        return Axis(self, 1)

    @property
    def rows(self):
        return Axis(self, 2)

    def __len__(self):
        with self.lock:
            return self.valid[self.engine] + len(self.pending)

    def append(self, frame_id, timestamp, row):
        with self.lock:
            self.projection.admission.require_open()
            self.pending.append((int(frame_id), timestamp, row))
            return len(self) - 1

    def coordinate(self, i):
        with self.projection.clock_read():
            item = self.db.execute(
                "SELECT fid,t,r,proof FROM clocks WHERE engine=? AND idx=?", (self.engine, i)
            ).fetchone()
            if item is not None and isinstance(item[3], bytes):
                coords = item[:3]
                if hmac.compare_digest(item[3], clock_proof(self.key, self.engine, i, coords)):
                    return coords
            raise ValueError(f"invalid {self.engine} clock {i}")

    def locate(self, valid_index):
        i = None if valid_index is None else int(valid_index)
        fid = t = row = None
        # The uncommitted RAM tail is diagnostic only; coordinate() gates every
        # committed lookup. Do not consult a damaged projection for the RAM tail.
        with self.lock:
            if i is not None:
                base = self.valid[self.engine]
                if 0 <= i < base:
                    fid, t, row = self.coordinate(i)
                elif base <= i < len(self):
                    fid, t, row = self.pending[i - base]
        return {"valid_index": i, "frame_id": fid, "timestamp": t, "row": row}

    def state(self):
        # Freeze the append-only prefix, not the connection, for the duration of a full save.
        with self.lock:
            self.projection.admission.require_open()
            if self.pending:
                raise ValueError("clock batch not committed")
            size, expected = len(self), self.digest.digest()
            with self.projection.clock_read():
                # Two bounded index seeks also detect NULL/negative and extra tail entries.
                for order, bound in (("ASC", 0), ("DESC", size - 1)):
                    edge = self.db.execute(
                        f"SELECT idx FROM clocks WHERE engine=? ORDER BY idx {order} LIMIT 1",
                        (self.engine,),
                    ).fetchone()
                    if edge != ((bound,) if size else None):
                        raise ValueError("unexpected clock entry")
        result = {"frame_ids": [], "timestamps": [], "rows": []}
        digest = hashlib.sha256()
        for start in range(0, size, 128):
            stop = min(start + 128, size)
            with self.projection.clock_read(pinned=True):
                page = self.db.execute(
                    "SELECT idx,fid,t,r FROM clocks WHERE engine=? AND idx>=? AND idx<? ORDER BY idx LIMIT 129",
                    (self.engine, start, stop),
                ).fetchall()
                if len(page) != stop - start:
                    raise ValueError("missing clock entry")
            try:
                for n, (idx, fid, t, row) in enumerate(page, start):
                    if idx != n:
                        raise ValueError("invalid clock order")
                    digest.update(dumps((fid, t, row)).encode())
                    result["frame_ids"].append(fid)
                    result["timestamps"].append(t)
                    result["rows"].append(row)
            except (TypeError, ValueError) as exc:
                fault = RevisionStateError("STORAGE_IO_ERROR", f"invalid clock value: {exc}")
                self.projection.invalidate(fault)
                raise fault from exc
        # Finish verification even if another thread stopped writes during hashing.
        # Never hand the result to a writer after that stop.
        with self.projection.clock_read(pinned=True):
            if digest.digest() != expected:
                raise ValueError(f"invalid {self.engine} clock prefix")
            self.projection.admission.require_open()
        return result


class Index:
    def __init__(self, admission=None):
        self.projection = Projection(admission or Admission())
        self.lock = self.projection.lock
        self.db = scratch()
        self.db.executescript("""
            CREATE TABLE offsets(kind, i INTEGER, batch, slot, hash, PRIMARY KEY(kind,i));
            CREATE TABLE clocks(engine, idx INTEGER, fid, t, r, proof BLOB, PRIMARY KEY(engine,idx));
            CREATE TABLE events(type, r INTEGER, ordinal INTEGER, PRIMARY KEY(type,r,ordinal));
        """)
        self.count = {"records": 0, "control": 0}
        self.valid = dict.fromkeys(ENGINES, 0)
        self.clock_key = os.urandom(32)
        self.clock_hash = {e: hashlib.sha256() for e in ENGINES}
        self.clocks = {e: Clock(self, e) for e in ENGINES}

    def reference(self):
        with self.lock:
            self.projection.admission.require_open()
            return {e: {"count": self.valid[e], "sha256": self.clock_hash[e].hexdigest()} for e in ENGINES}

    def offset(self, kind, i):
        # HTTP/EXPORT workers share the connection. Never hold this lock across a yield.
        with self.lock:
            self.projection.check_pin()
            return self.db.execute(
                "SELECT batch,slot,hash FROM offsets WHERE kind=? AND i=?", (kind, i)
            ).fetchone()

    def add(self, batch, sha, rows, controls):
        with self.lock:
            self.projection.admission.require_open()
            self._add(batch, sha, rows, controls)

    def _add(self, batch, sha, rows, controls):
        for kind, entries in (("records", rows), ("control", controls)):
            for slot, entry in enumerate(entries):
                i = self.count[kind]
                if kind == "records":
                    if entry["row"] != i or entry["seq"] != i:
                        raise ValueError("non-contiguous history")
                    for e in ENGINES:
                        if entry["kind"] == "frame" and entry[e]["valid_index"] is not None:
                            idx = self.valid[e]
                            if entry[e]["valid_index"] != idx:
                                raise ValueError("non-contiguous valid clock")
                            coords = (entry["frame_id"], entry["timestamp"], i)
                            proof = clock_proof(self.clock_key, e, idx, coords)
                            self.db.execute("INSERT INTO clocks VALUES(?,?,?,?,?,?)", (e, idx, *coords, proof))
                            self.clock_hash[e].update(dumps(coords).encode())
                            self.valid[e] += 1
                    self.db.executemany(
                        "INSERT INTO events VALUES(?,?,?)",
                        ((event["type"], i, j) for j, event in enumerate(entry["events"])),
                    )
                elif entry["index"] != i:
                    raise ValueError("non-contiguous controls")
                self.db.execute("INSERT INTO offsets VALUES(?,?,?,?,?)", (kind, i, batch, slot, sha))
                self.count[kind] += 1
        self.db.commit()
        for c in self.clocks.values():
            c.pending.clear()


class Log(Sequence):
    def __init__(self, history, kind):
        self.history, self.kind = history, kind
        self.pending = history.pending[kind]

    def append(self, entry):
        self.history.admission.require_open()
        self.pending.append(entry)

    def __len__(self):
        return self.history.index.count[self.kind] + len(self.pending)

    def __getitem__(self, i):
        self.history.admission.require_read()
        if isinstance(i, slice):
            return [self._item(n) for n in range(*i.indices(len(self)))]
        return self._item(i)

    def _item(self, i):
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError(i)
        committed = self.history.index.count[self.kind]
        if i >= committed:
            return self.pending[i - committed]
        return next(self.history._iterate(self.kind, i, i + 1, recent=True))

    def __iter__(self):
        return iter(self.snapshot()) if not self.pending else super().__iter__()

    def snapshot(self, start=0, end=None):
        # Admission and capture of the high-water mark have one linearization point.
        with self.history.index.lock:
            self.history.admission.require_read()
            stop = self.history.frontier["head" if self.kind == "records" else "controls"]
            return self.history._iterate(self.kind, start, min(stop, end) if end is not None else stop, False)


class History:
    """One immutable generation. The runner serialises mutations under the storage lease."""

    def __init__(self, storage, session_id, generation, key, admission=None):
        self.storage = Path(storage)
        self.root = self.storage.resolve(strict=True)  # lease checks the original alias too
        if any(Path(s).name != s or s in ("", ".", "..") for s in (session_id, generation)):
            raise ValueError("invalid history path")
        self.parts = ("sessions", session_id, generation)
        self.key = key
        self.ids = []
        self.index = Index(admission)
        self.admission = self.index.projection.admission
        self.pending = {"records": [], "control": []}
        self.frontier = None
        self.staging = False
        self.cache = deque()
        self.bytes_cached = 0
        self.read_only = False
        self.saved_controls = 0

    @property
    def failed(self):
        return self.admission.error is not None

    @failed.setter
    def failed(self, value):
        # Legacy callers may request a halt. Only a fresh owner can reopen admission.
        if value:
            self.admission.stop(RevisionStateError("STORAGE_IO_ERROR", "history halted"))

    @property
    def read_failed(self):
        return self.index.projection.damage is not None

    @property
    def records(self):
        return Log(self, "records")

    @property
    def control(self):
        return Log(self, "control")

    @contextmanager
    def directory(self, create=False):
        try:
            fd = os.open(self.root, FLAGS)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise StorageOwnershipError("OWNERSHIP_LOST", "history root lost") from exc
        try:
            ids = [identity(fd)]
            for part in self.parts:
                if self.staging and part == self.parts[-1]:
                    part = ".initial-" + part
                if create and len(ids) == len(self.parts):
                    verify_write_lease()
                    os.mkdir(part, 0o700, dir_fd=fd)
                    os.fsync(fd)
                child = os.open(part, FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
                ids.append(identity(fd))
            if self.ids and ids != self.ids:
                raise StorageOwnershipError("OWNERSHIP_LOST", "history directory replaced")
            self.ids = ids
            yield fd
        except (FileNotFoundError, NotADirectoryError) as exc:
            if self.ids and not self.storage.joinpath(*self.parts).is_dir():
                raise StorageOwnershipError("OWNERSHIP_LOST", "history directory lost") from exc
            raise
        finally:
            os.close(fd)

    def check(self):
        self.admission.require_open()
        verify_write_lease()
        with self.directory():
            pass

    @classmethod
    def create(cls, storage, session_id, key, admission=None):
        with write_scope(storage):
            h = cls(storage, session_id, "history-" + uuid.uuid4().hex, key, admission)
            h.staging = True
            with h.directory(create=True):
                h.check()
            return h

    def _publish_generation(self, fd):
        # Only a complete, synced first HEAD may enter the startup scanner's namespace.
        parent = os.open("..", FLAGS, dir_fd=fd)
        try:
            self.check()
            if identity(parent) != self.ids[-2]:
                raise StorageOwnershipError("OWNERSHIP_LOST", "generation parent replaced")
            name = self.parts[-1]
            os.rename(".initial-" + name, name, src_dir_fd=parent, dst_dir_fd=parent)
            self.staging = False
            self.check()
            os.fsync(parent)
        finally:
            os.close(parent)

    def _write(self, fd, name, data):
        self.check()
        f = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            self.check()
            if os.write(f, data) != len(data):
                raise OSError("short history write")
            self.check()
            os.fsync(f)
        finally:
            os.close(f)

    def _remember(self, number, data, sha):
        self.cache.append((number, data, sha))
        self.bytes_cached += len(data)
        while self.bytes_cached > 16 << 20 or len(self.cache) > 32:
            self.bytes_cached -= len(self.cache.popleft()[1])

    def commit(self, meta):
        if self.failed or self.read_only:
            raise RevisionStateError("STORAGE_IO_ERROR", "history halted")
        rows, ctrl = self.records.pending, self.control.pending
        count = self.index.count
        if not rows and not ctrl and self.frontier:
            return
        number = 0 if not self.frontier else self.frontier["number"] + 1
        header = {
            "number": number,
            "generation": self.parts[-1],
            "previous": self.frontier["hash"] if self.frontier else None,
            "n": len(rows),
            "head": count["records"] + len(rows),
            "controls": count["control"] + len(ctrl),
            **meta,
        }
        payload = b"".join(dumps(entry).encode() + b"\n" for entry in (header, *rows, *ctrl))
        sha = hashlib.sha256(payload).hexdigest()
        mark = dict(header, hash=sha)
        mark["seal"] = seal_manifest(mark, self.key)
        phase = "aborted"
        try:
            self.check()
            with write_scope(self.storage) as lease, self.directory() as fd:
                try:
                    if self.frontier and json.loads(read_file(fd, "HEAD")) != self.frontier:
                        raise ValueError("history frontier changed")
                    if seal_key(self.storage) != self.key:
                        raise ValueError("history key changed")
                except (ValueError, FileNotFoundError) as exc:
                    self.index.projection.invalidate(RevisionStateError("STORAGE_IO_ERROR", str(exc)))
                    raise
                self._write(fd, f"{number}.jsonl", payload)
                self.check()
                os.fsync(fd)
                boundary("segment")
                self._write(fd, "HEAD.next", dumps(mark).encode())
                self.check()
                os.replace("HEAD.next", "HEAD", src_dir_fd=fd, dst_dir_fd=fd)
                phase = "indeterminate"
                boundary("rename")
                self.check()
                os.fsync(fd)
                if self.staging:
                    self._publish_generation(fd)
                phase = "durable"
                boundary("committed")
                self.check()
                self.index.add(number, sha, rows, ctrl)
                boundary("indexed")
                self.check()
                boundary("rechecked")
                self._remember(number, payload, sha)
                boundary("before_publish")
                self.check()
                self.saved_controls += sum(entry["type"] == "checkpoint_saved" for entry in ctrl)
                with self.index.lock:
                    self.admission.require_open()
                    self.frontier = mark
                    rows.clear()
                    ctrl.clear()
                boundary("published")
        except RevisionStateError as exc:
            self.admission.stop(exc)
            raise
        except (OSError, ValueError, sqlite3.Error, MemoryError, TypeError, KeyError) as exc:
            message = f"history {phase}: {exc}"
            if phase == "indeterminate":
                lease.mark_indeterminate(message)
                fault = PersistenceIndeterminateError(message)
            else:
                fault = RevisionStateError("STORAGE_IO_ERROR", message)
            self.admission.stop(fault)
            raise fault from exc

    def page(self, generation, start, end, limit=256):
        """An internal range request pinned to an immutable high water mark."""
        if generation != self.parts[-1]:
            raise RevisionStateError("STALE_HISTORY", "generation changed")
        if not 0 <= start <= end <= self.frontier["head"] or not 1 <= limit <= 256:
            raise ValueError("invalid committed range")
        rows = []
        size = 0
        for entry in self.records.snapshot(start, min(end, start + limit)):
            size += len(dumps(entry).encode())
            if rows and size > 1 << 20:
                break
            rows.append(entry)
        return {"generation": generation, "head": end, "start": start, "next": start + len(rows), "rows": rows}

    def events(self, generation, event_type, start, end):
        if generation != self.parts[-1] or not 0 <= start <= end <= self.frontier["head"]:
            raise RevisionStateError("STALE_HISTORY", "invalid event range")
        # Cross-check every event in the requested raw interval. In particular an
        # omitted index entry cannot silently turn a diagnosis into "no events".
        def following(cursor):
            with self.index.lock:
                self.index.projection.check_pin()
                return self.index.db.execute(
                    "SELECT r,ordinal FROM events WHERE type=? AND (r,ordinal)>(?,?) AND r<? "
                    "ORDER BY r,ordinal LIMIT 1",
                    (event_type, *cursor, end),
                ).fetchone()

        try:
            pin = self.records.snapshot(start, end)
            item = following((start, -1))
            for entry in pin:
                for ordinal, event in enumerate(entry["events"]):
                    if event["type"] != event_type:
                        continue
                    if item != (entry["row"], ordinal):
                        raise ValueError("missing or reordered event")
                    self.index.projection.check_pin()
                    yield entry["row"], ordinal, event
                    item = following(item)
            if item is not None:
                raise ValueError("unexpected indexed event")
        except (sqlite3.Error, ValueError, KeyError) as exc:
            fault = RevisionStateError("STORAGE_IO_ERROR", f"event index mismatch: {exc}")
            self.index.projection.invalidate(fault)
            raise fault from exc

    def read(self, kind, i):
        return next(self.iterate(kind, i, i + 1, recent=True))

    def iterate(self, kind, start, end, *, recent=False):
        self.admission.require_read()
        return self._iterate(kind, start, end, recent)

    def _iterate(self, kind, start, end, recent):
        """Keyset reads. No cursor or open segment survives a yield."""
        previous = None
        try:
            for i in range(start, end):
                limit = "head" if kind == "records" else "controls"
                if self.read_failed or not self.frontier or i >= self.frontier[limit]:
                    raise ValueError("history not readable")
                item = self.index.offset(kind, i)
                if not item:
                    raise ValueError("missing index entry")
                number, slot, sha = item
                if previous != (number, sha):
                    data = None
                    if recent:
                        data = next((b for n, b, h in reversed(self.cache) if n == number and h == sha), None)
                    if data is None:
                        with self.directory() as fd:
                            data = read_file(fd, f"{number}.jsonl")
                        if hashlib.sha256(data).hexdigest() != sha:
                            raise ValueError("history checksum mismatch")
                    lines = data.split(b"\n")
                    header = json.loads(lines[0])
                    if header["number"] != number or header["generation"] != self.parts[-1]:
                        raise ValueError("foreign batch")
                    # Derive the two disjoint slot domains from the canonical segment.
                    n = header["n"]
                    if kind == "records":
                        offset, length, stop = 1, n, header["head"]
                    else:
                        offset, length, stop = 1 + n, len(lines) - 2 - n, header["controls"]
                    previous = (number, sha)
                if type(slot) is not int or not 0 <= slot < length or i != stop - length + slot:
                    raise ValueError("wrong history slot or kind")
                entry = json.loads(lines[offset + slot])
                if kind == "records" and (entry.get("seq") != i or entry.get("kind") not in ("frame", "lost", "end")):
                    raise ValueError("invalid observation row")
                if kind == "control" and entry.get("origin") != "control":
                    raise ValueError("invalid control row")
                if entry["row" if kind == "records" else "index"] != i:
                    raise ValueError("index mismatch")
                self.index.projection.check_pin()
                yield entry
        except StorageOwnershipError as exc:
            self.admission.stop(exc, replace=True)
            raise
        except (sqlite3.Error, OSError, ValueError, KeyError, IndexError, TypeError, RevisionStateError) as exc:
            self.admission.check_owner()
            fault = RevisionStateError("STORAGE_IO_ERROR", f"history read refused: {exc}")
            self.index.projection.invalidate(fault)
            raise fault from exc

    @classmethod
    def recover(cls, storage, session_id, generation):
        """Rebuild only from the authenticated end. Never continue a recovered engine."""
        with write_scope(storage):
            h = cls(storage, session_id, generation, seal_key(storage))
            with h.directory() as fd:
                mark = json.loads(read_file(fd, "HEAD"))
                verify_seal(mark, h.key)
                if mark["session"] != session_id or mark["generation"] != generation or mark["number"] < 0:
                    raise ValueError("foreign generation")
                prev = None
                for number in range(mark["number"] + 1):
                    raw = read_file(fd, f"{number}.jsonl")
                    header, *entries = map(json.loads, raw.splitlines())
                    if any(header[k] != mark[k] for k in ("session", "epoch", "rev", "stream", "reference")):
                        raise ValueError("history identity changed")
                    if (header["generation"], header["number"], header["previous"]) != (generation, number, prev):
                        raise ValueError("broken history chain")
                    prev = hashlib.sha256(raw).hexdigest()
                    n = header["n"]
                    h.index.add(number, prev, entries[:n], entries[n:])
                    h.saved_controls += sum(entry["type"] == "checkpoint_saved" for entry in entries[n:])
                    if h.index.count != {"records": header["head"], "control": header["controls"]}:
                        raise ValueError("broken frontier")
                if dict(header, hash=prev, seal=mark["seal"]) != mark:
                    raise ValueError("history authentication failed")
                h.check()
                os.fsync(fd)
                h.read_only = True
                h.frontier = mark
                return h


def inspect_histories(storage):
    """Validate cold histories only after the owner and revision checks. No auto-resume."""
    try:
        for directory in (storage / "sessions").glob("*/history-*"):
            if directory.is_symlink() or not (directory / "HEAD").is_file():
                raise ValueError("ambiguous history without a committed frontier")
            history = History.recover(storage, directory.parent.name, directory.name)
            with history.index.lock:
                history.index.db.close()
    except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        raise RevisionStateError("STORAGE_IO_ERROR", f"history recovery failed: {exc}") from exc


class Plan:
    """Disk resident operator intervals and minimum retained prefix per issued revision."""

    def __init__(self, intervals, rev):
        self.db = scratch()
        self.db.executescript("""
            CREATE TABLE loss(a INTEGER,b INTEGER,origin TEXT);
            CREATE INDEX starts ON loss(a,b);
            CREATE INDEX ends ON loss(b);
            CREATE TABLE revisions(rev INTEGER PRIMARY KEY, base INTEGER);
        """)
        self.db.executemany("INSERT INTO loss VALUES(?,?,?)", intervals)
        self.rewind(rev, 0)

    def __iter__(self):
        return iter(self.db.execute("SELECT a,b,origin FROM loss ORDER BY rowid"))

    def active(self):
        return bool(self.db.execute("SELECT 1 FROM loss WHERE b IS NULL AND origin='operator' LIMIT 1").fetchone())

    def lost(self, row):
        return bool(
            self.db.execute("SELECT 1 FROM loss WHERE a<=? AND (b IS NULL OR b>?) LIMIT 1", (row, row)).fetchone()
        )

    def append(self, interval):
        self.db.execute("INSERT INTO loss VALUES(?,?,?)", interval)

    def resume(self, row):
        self.db.execute("UPDATE loss SET b=? WHERE b IS NULL AND origin='operator'", (row,))
        self.db.execute("DELETE FROM loss WHERE b<=a")

    def prefix(self, row):
        # Match P2 json.dumps(sorted(clipped)) byte for byte, including default spaces.
        sha = hashlib.sha256(b"[")
        intervals = self.db.execute(
            "SELECT a,min(coalesce(b,?),?) AS clipped FROM loss WHERE a<? ORDER BY a,clipped", (row, row, row)
        )
        for i, pair in enumerate(intervals):
            if i:
                sha.update(b", ")
            sha.update(json.dumps(pair).encode())
        sha.update(b"]")
        return sha.hexdigest()

    def rewind(self, rev, base):
        self.db.execute("INSERT INTO revisions VALUES(?,?)", (rev, base))

    def __contains__(self, rev):
        return bool(self.db.execute("SELECT 1 FROM revisions WHERE rev=?", (rev,)).fetchone())

    def keep(self, rev, head):
        return self.db.execute("SELECT coalesce(min(base),?) FROM revisions WHERE rev>?", (head, rev)).fetchone()[0]


class RowWindow(Sequence):
    """Bounded-memory result of a large advance, pinned even if the session rewinds."""

    def __init__(self, log, start, end):
        self.log = log
        self.positions = range(start, end)

    def __len__(self):
        return len(self.positions)

    def __getitem__(self, idx):
        if isinstance(idx, slice):
            return [self.log[i] for i in self.positions[idx]]
        return self.log[self.positions[idx]]

    def __iter__(self):
        return self.log.snapshot(self.positions.start, self.positions.stop)
