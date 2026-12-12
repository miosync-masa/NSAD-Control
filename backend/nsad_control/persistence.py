"""Control-P1 persistence transactions and OS-level storage write ownership.

Implements the two guarantees formalised in ``docs/control_p1_design.md`` and
``docs/state_transition_model.md`` (Section 5, invariants I-9..I-15):

* **CP1-A (Persistence Transactions)**: strict file and directory ``fsync``
  without error suppression, recursive durability of newly created ancestor
  directories, exact-length write verification (short-write detection), and
  explicit separation between ``COMMITTED``, ``ABORTED`` (pre-publish failure,
  target untouched) and ``INDETERMINATE`` (post-rename/replace parent directory
  ``fsync`` failure, fail-closed stop).
* **CP1-B (Single-Writer Storage Ownership)**: zero-file kernel ``flock`` lease
  held directly on the canonical storage root directory descriptor
  (``O_RDONLY | O_DIRECTORY | O_CLOEXEC``), preserving zero storage diff in
  fail-closed stop mode while preventing multi-process split-brain, symlink
  alias bypass, and startup check-to-maintenance TOCTOU.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import stat
import threading
import uuid
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


class RevisionStateError(RuntimeError):
    """Raised when storage ownership, persistence durability or revision trust is unhealthy (HTTP 409)."""

    def __init__(
        self,
        status: str,
        reason: str,
        *,
        found_last_rev: int | None = None,
        recorded_max_rev: int | None = None,
    ) -> None:
        self.status = status
        self.reason = reason
        self.found_last_rev = found_last_rev
        self.recorded_max_rev = recorded_max_rev
        super().__init__(reason)


class StorageOwnershipError(RevisionStateError):
    """Raised when another process owns the storage root or directory identity was lost (HTTP 409)."""

    def __init__(self, status: str, message: str) -> None:
        super().__init__(status, message)


class PersistenceAbortedError(OSError):
    """Raised when a persistence transaction fails BEFORE atomic name publication.

    No committed target name was modified in VFS or on disk; temporary/staging
    artifacts are rolled back and existing committed artifacts remain intact.
    """

    def __init__(self, message: str, *, err_no: int | None = None, filename: str | None = None) -> None:
        code = errno.EIO if err_no is None else int(err_no)
        super().__init__(code, message, filename)
        self.outcome = "ABORTED"


class PersistenceIndeterminateError(RevisionStateError):
    """Raised when atomic ``rename`` / ``replace`` / ``link`` succeeded in VFS
    but the subsequent parent-directory ``fsync`` failed.

    Because VFS state and crash-recovery disk state may diverge, the transaction
    must NEVER be reported as committed and the owning runner latches into
    ``PERSISTENCE_INDETERMINATE`` fail-closed stop mode (HTTP 409).
    """

    def __init__(self, message: str, *, path: Path | None = None, cause: BaseException | None = None) -> None:
        super().__init__("PERSISTENCE_INDETERMINATE", message)
        self.outcome = "INDETERMINATE"
        self.path = path
        self.cause = cause


# --------------------------------------------------------- low-level fsync I/O
def _to_aborted(exc: OSError, context: str, target: Path) -> PersistenceAbortedError:
    if isinstance(exc, PersistenceAbortedError):
        return exc
    return PersistenceAbortedError(
        f"{context} ({type(exc).__name__}: {exc})",
        err_no=exc.errno,
        filename=str(target),
    )


def fsync_file_strict(path: Path) -> None:
    """Flush file data and metadata of ``path`` to storage; never suppress errors."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise PersistenceAbortedError(
                f"refusing to fsync non-regular file {path}",
                err_no=errno.EINVAL,
                filename=str(path),
            )
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        raise _to_aborted(exc, f"file fsync failed for {path.name}", path) from exc


def fsync_dir_strict(path: Path) -> None:
    """Flush directory entries of ``path`` to storage; never suppress errors."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_bytes_exact(fd: int, payload: bytes, *, target: Path) -> None:
    """Write every byte of ``payload`` to ``fd``; treat short writes or <= 0 returns as I/O faults."""
    view = memoryview(payload)
    total = len(payload)
    offset = 0
    while offset < total:
        try:
            written = os.write(fd, view[offset:])
        except OSError as exc:
            raise _to_aborted(exc, f"write failed for {target.name}", target) from exc
        if written <= 0:
            raise PersistenceAbortedError(
                f"short write on {target.name}: wrote {offset} of {total} bytes",
                err_no=errno.ENOSPC,
                filename=str(target),
            )
        offset += written


def create_temp_file_durable(
    directory: Path,
    prefix: str,
    payload: bytes | Callable[[], bytes],
    *,
    mode: int = 0o600,
    suffix: str = ".tmp",
) -> Path:
    """Create a unique temporary file in ``directory``, write ``payload`` completely and ``fsync`` it."""
    temp = directory / f"{prefix}{uuid.uuid4().hex[:12]}{suffix}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd: int | None = None
    verify_write_lease()
    try:
        fd = os.open(temp, flags, mode)
        os.fchmod(fd, mode)
        raw_bytes = payload() if callable(payload) else payload
        write_bytes_exact(fd, raw_bytes, target=temp)
        os.fsync(fd)
        os.close(fd)
        fd = None
        if os.lstat(temp).st_size != len(raw_bytes):
            raise PersistenceAbortedError(
                f"size mismatch after fsync on {temp.name}",
                err_no=errno.EIO,
                filename=str(temp),
            )
        return temp
    except BaseException as exc:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        verify_write_lease()
        with contextlib.suppress(OSError):
            os.unlink(temp)
        if isinstance(exc, OSError):
            raise _to_aborted(exc, f"temporary file write/fsync failed for {temp.name}", temp) from exc
        raise


_UNSYNCED_PARENTS_LOCK = threading.Lock()
_UNSYNCED_PARENTS: set[str] = set()


def _mark_parent_dirty(parent: Path) -> None:
    with _UNSYNCED_PARENTS_LOCK:
        _UNSYNCED_PARENTS.add(os.path.abspath(parent))


def _sync_dir_and_clear(directory: Path, synced_in_call: set[str] | None = None) -> None:
    key = os.path.abspath(directory)
    if synced_in_call is not None and key in synced_in_call:
        return
    fsync_dir_strict(directory)
    with _UNSYNCED_PARENTS_LOCK:
        _UNSYNCED_PARENTS.discard(key)
    if synced_in_call is not None:
        synced_in_call.add(key)


def ensure_durable_dir(target: Path, *, boundary: Path | None = None, mode: int = 0o700) -> list[Path]:
    """Ensure ``target`` exists as a real directory and ``fsync`` its ancestor chain.

    * Tracks every ``mkdir`` parent as dirty until its ``fsync`` succeeds.
    * Never early-returns without syncing when ``target`` already exists in VFS
      (e.g. after a failed parent ``fsync`` on a prior attempt or a ``SIGKILL``
      in an earlier process): every ancestor from ``boundary`` (and any dirty
      ancestor above it) down to ``target`` is ``fsync``ed before returning.
    """
    verify_write_lease()
    resolved_target = Path(os.path.abspath(target))
    resolved_boundary = Path(os.path.abspath(boundary)) if boundary is not None else None
    if resolved_target.is_symlink() and not resolved_target.is_dir():
        raise PersistenceAbortedError(
            f"directory path {target} is a broken or non-directory symlink",
            err_no=errno.ENOTDIR,
            filename=str(target),
        )
    if resolved_target.exists() and not resolved_target.is_dir():
        raise PersistenceAbortedError(
            f"path {target} exists and is not a directory",
            err_no=errno.ENOTDIR,
            filename=str(target),
        )

    missing: list[Path] = []
    cursor = resolved_target
    while not cursor.exists() and not cursor.is_symlink():
        missing.append(cursor)
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent

    if cursor.is_symlink() and not cursor.is_dir():
        raise PersistenceAbortedError(
            f"ancestor {cursor} is not a valid directory",
            err_no=errno.ENOTDIR,
            filename=str(cursor),
        )
    if cursor.exists() and not cursor.is_dir():
        raise PersistenceAbortedError(
            f"ancestor {cursor} is not a directory",
            err_no=errno.ENOTDIR,
            filename=str(cursor),
        )

    created: list[Path] = []
    synced_in_call: set[str] = set()
    try:
        for level in reversed(missing):
            verify_write_lease()
            try:
                os.mkdir(level, mode)
                created.append(level)
                if level.parent != level:
                    _mark_parent_dirty(level.parent)
                    synced_in_call.discard(os.path.abspath(level.parent))
            except FileExistsError:
                if not level.is_dir():
                    raise
            _sync_dir_and_clear(level, synced_in_call)
            if level.parent != level:
                _sync_dir_and_clear(level.parent, synced_in_call)

        ancestors_up = [resolved_target, *resolved_target.parents]
        with _UNSYNCED_PARENTS_LOCK:
            dirty_snapshot = set(_UNSYNCED_PARENTS)
        dirty_ancestors = [anc for anc in reversed(ancestors_up) if os.path.abspath(anc) in dirty_snapshot]

        chain: list[Path] = list(dirty_ancestors)
        if resolved_boundary is not None and (
            resolved_target == resolved_boundary or resolved_boundary in resolved_target.parents
        ):
            rel_levels: list[Path] = []
            step = resolved_target
            while True:
                rel_levels.append(step)
                if step == resolved_boundary or step.parent == step:
                    break
                step = step.parent
            if resolved_boundary.parent != resolved_boundary:
                rel_levels.append(resolved_boundary.parent)
            chain.extend(reversed(rel_levels))
        else:
            if resolved_target.parent != resolved_target:
                chain.append(resolved_target.parent)
            chain.append(resolved_target)

        for directory in chain:
            if directory.exists() and directory.is_dir():
                _sync_dir_and_clear(directory, synced_in_call)
    except OSError as exc:
        verify_write_lease()
        raise _to_aborted(exc, f"durable directory creation/sync failed for {target}", target) from exc
    return created


def sync_storage_ancestors(storage: Path) -> None:
    """Sync the leased directory, its real parent and writable same-mount ancestors."""
    try:
        resolved = storage.resolve(strict=True)
        ensure_durable_dir(resolved, boundary=resolved, mode=0o700)
        storage_dev = resolved.stat().st_dev
        parent = resolved.parent
        upper: list[Path] = []
        cursor = parent.parent if parent != resolved else resolved
        while cursor != cursor.parent:
            try:
                st = os.lstat(cursor)
            except OSError:
                break
            if st.st_dev != storage_dev or not stat.S_ISDIR(st.st_mode):
                break
            if not os.access(cursor, os.R_OK | os.W_OK):
                break
            upper.append(cursor)
            cursor = cursor.parent
        for anc in reversed(upper):
            _sync_dir_and_clear(anc)
        if parent != resolved:
            _sync_dir_and_clear(parent)
        _sync_dir_and_clear(resolved)
    except OSError as exc:
        raise _to_aborted(exc, f"storage root ancestor sync failed for {storage}", storage) from exc


# ------------------------------------------------ single-writer storage lease
_REGISTRY_LOCK = threading.Lock()
_PROCESS_LEASES: dict[tuple[int, int], StorageLease] = {}
_WRITE_LEASE: ContextVar[StorageLease | None] = ContextVar("storage_write_lease", default=None)


@dataclass
class StorageLease:
    """OS-level single-writer lease backed by ``flock(LOCK_EX)`` on the storage root directory FD."""

    storage: Path
    owned: bool
    # "OWNED" | "RELEASED_STOP" | "STORAGE_LOCKED" | "INVALID_STORAGE_ROOT"
    # | "OWNERSHIP_LOST" | "PERSISTENCE_INDETERMINATE"
    status: str
    canonical_path: str
    fd: int | None = None
    dev_ino: tuple[int, int] | None = None
    reason: str | None = None
    persistence_healthy: bool = True
    scoped_depth: int = 0
    long_lived: bool = False
    thread_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @classmethod
    def acquire_owner(cls, storage: Path, *, create_if_missing: bool = True) -> StorageLease:
        """Acquire a long-lived process-owner lease on ``storage`` (non-blocking).

        * If ``storage`` already exists (including stop-mode roots), zero files
          or directories are created, removed or touched.
        * If ``storage`` does not exist and ``create_if_missing`` is True,
          ``storage`` is created durably and locked immediately.
        * If another OS process (or another ``Runner`` in this process) already
          holds the lock, returns ``owned=False, status="STORAGE_LOCKED"`` with
          zero filesystem modifications.
        """
        return _acquire_lease(storage, create_if_missing=create_if_missing, long_lived=True)

    def verify_still_valid(self, expected_storage: Path | None = None) -> None:
        """Verify this lease is still owned, healthy and bound to the live directory inode."""
        if not self.persistence_healthy or self.status == "PERSISTENCE_INDETERMINATE":
            default_msg = "永続化コミット結果が不確定（PERSISTENCE_INDETERMINATE）となったため操作を受け付けません。"
            raise PersistenceIndeterminateError(self.reason or default_msg)
        fd = self.fd
        if not self.owned or fd is None or self.dev_ino is None:
            raise StorageOwnershipError(
                self.status,
                self.reason or f"保存領域 {self.storage} の書き込み所有権を保持していないため操作を受け付けません。",
            )
        paths = dict.fromkeys((self.storage, Path(self.canonical_path), expected_storage or self.storage))
        try:
            fd_st = os.fstat(fd)
            if (fd_st.st_dev, fd_st.st_ino) != self.dev_ino:
                raise OSError(errno.ESTALE, "storage lease descriptor changed")
            for path in paths:
                path_st = path.stat()
                if not stat.S_ISDIR(path_st.st_mode) or (path_st.st_dev, path_st.st_ino) != self.dev_ino:
                    raise OSError(errno.ESTALE, f"storage path {path} no longer names the leased directory")
        except OSError as exc:
            self._latch_lost(
                f"保存領域ルート {self.storage} の書き込み所有権を喪失しました（OWNERSHIP_LOST: {exc}）。"
            )
            raise StorageOwnershipError(self.status, self.reason or "storage root lost") from exc

    def mark_indeterminate(self, reason: str) -> None:
        """Latch fail-closed stop mode after a post-rename directory fsync failure."""
        self.persistence_healthy = False
        self.status = "PERSISTENCE_INDETERMINATE"
        self.reason = reason

    def _latch_lost(self, reason: str) -> None:
        self.owned = False
        self.status = "OWNERSHIP_LOST"
        self.reason = reason
        self._close_fd()

    def release_for_readonly_stop(self, reason: str | None = None) -> None:
        """Release the kernel directory lock once a runner has permanently latched read-only stop mode."""
        with _REGISTRY_LOCK:
            self._release_locked(new_status="RELEASED_STOP", reason=reason)

    def release(self) -> None:
        """Release the kernel directory lock on normal stop, teardown or ``execv`` restart."""
        with _REGISTRY_LOCK:
            self._release_locked(new_status="RELEASED", reason=self.reason)

    def _release_locked(self, *, new_status: str, reason: str | None) -> None:
        if self.dev_ino is not None and _PROCESS_LEASES.get(self.dev_ino) is self:
            _PROCESS_LEASES.pop(self.dev_ino, None)
        self._close_fd()
        self.owned = False
        self.long_lived = False
        self.scoped_depth = 0
        if self.status not in ("PERSISTENCE_INDETERMINATE", "OWNERSHIP_LOST", "STORAGE_LOCKED", "INVALID_STORAGE_ROOT"):
            self.status = new_status
        if reason is not None:
            self.reason = reason

    def _close_fd(self) -> None:
        fd = self.fd
        self.fd = None
        if fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)

    def describe(self) -> dict:
        return {
            "owned": bool(self.owned and self.persistence_healthy),
            "status": self.status,
            "canonical_path": self.canonical_path,
            "persistence_healthy": self.persistence_healthy,
            "reason": self.reason,
        }


def _open_and_verify_storage_dir(
    storage: Path,
    *,
    create_if_missing: bool,
) -> tuple[int | None, tuple[int, int] | None, str | None, str | None]:
    """Open ``storage`` as a directory FD without mutating existing trees.

    Returns ``(fd, (dev, ino), fail_status, fail_reason)``.
    """
    if storage.is_symlink() and not storage.exists():
        return (
            None,
            None,
            "INVALID_STORAGE_ROOT",
            f"保存領域パス {storage} はリンク先が存在しない壊れたシンボリックリンクであるため起動停止しました。",
        )
    if storage.exists() and not storage.is_dir():
        return (
            None,
            None,
            "INVALID_STORAGE_ROOT",
            f"保存領域パス {storage} がディレクトリではないため起動停止しました。",
        )
    if not storage.exists() and not storage.is_symlink():
        if not create_if_missing:
            return (
                None,
                None,
                "INVALID_STORAGE_ROOT",
                f"保存領域ディレクトリ {storage} が存在しません。",
            )
        ensure_durable_dir(storage.parent, boundary=storage.parent, mode=0o755)
        try:
            os.mkdir(storage, 0o700)
            if storage.parent != storage:
                _mark_parent_dirty(storage.parent)
        except FileExistsError:
            if not storage.is_dir():
                return (
                    None,
                    None,
                    "INVALID_STORAGE_ROOT",
                    f"保存領域パス {storage} がディレクトリとして作成できませんでした。",
                )
        _sync_dir_and_clear(storage.parent)

    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    for _ in range(3):
        fd = os.open(storage, flags)
        try:
            fd_st = os.fstat(fd)
            path_st = os.stat(storage)
            if stat.S_ISDIR(path_st.st_mode) and (fd_st.st_dev, fd_st.st_ino) == (path_st.st_dev, path_st.st_ino):
                return fd, (fd_st.st_dev, fd_st.st_ino), None, None
        except OSError:
            os.close(fd)
            raise
        os.close(fd)
    return (
        None,
        None,
        "OWNERSHIP_LOST",
        f"保存領域パス {storage} のディレクトリ inode が起動中に安定しませんでした。",
    )


def _acquire_lease(storage: Path, *, create_if_missing: bool, long_lived: bool) -> StorageLease:
    canonical = os.path.realpath(storage)
    with _REGISTRY_LOCK:
        for _ in range(2):
            try:
                fd, dev_ino, fail_status, fail_reason = _open_and_verify_storage_dir(
                    storage, create_if_missing=create_if_missing
                )
            except OSError as exc:
                raise _to_aborted(exc, f"failed to open storage root {storage}", storage) from exc
            if fd is None or dev_ino is None:
                return StorageLease(
                    storage=storage,
                    owned=False,
                    status=fail_status or "INVALID_STORAGE_ROOT",
                    canonical_path=canonical,
                    reason=fail_reason,
                )

            existing = _PROCESS_LEASES.get(dev_ino)
            if existing is not None:
                os.close(fd)
                if long_lived:
                    real = os.path.realpath(storage)
                    return StorageLease(
                        storage=storage,
                        owned=False,
                        status="STORAGE_LOCKED",
                        canonical_path=real,
                        reason=(
                            f"保存領域 {real} は既に別インスタンスが書き込み所有権を保持しているため、"
                            "保存領域を変更せず安全停止しました（STORAGE_LOCKED）。"
                        ),
                    )
                existing.scoped_depth += 1
                return existing

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return StorageLease(
                    storage=storage,
                    owned=False,
                    status="STORAGE_LOCKED",
                    canonical_path=os.path.realpath(storage),
                    reason=(
                        f"保存領域 {os.path.realpath(storage)} は既に別プロセスが排他ロックを保持しているため、"
                        "保存領域を変更せず安全停止しました（STORAGE_LOCKED）。"
                    ),
                )

            # Re-verify inode identity AFTER flock acquisition so a concurrent rename/recreate
            # between open() and flock() cannot split ownership.
            try:
                fd_st = os.fstat(fd)
                path_st = os.stat(storage)
                canonical = os.path.realpath(storage)
                canonical_st = os.stat(canonical)
            except OSError:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                continue
            locked_inode = (fd_st.st_dev, fd_st.st_ino)
            if (
                locked_inode != (path_st.st_dev, path_st.st_ino)
                or locked_inode != (canonical_st.st_dev, canonical_st.st_ino)
            ):
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                continue

            lease = StorageLease(
                storage=storage,
                owned=True,
                status="OWNED",
                canonical_path=canonical,
                fd=fd,
                dev_ino=locked_inode,
                scoped_depth=0 if long_lived else 1,
                long_lived=long_lived,
            )
            _PROCESS_LEASES[lease.dev_ino] = lease
            return lease

        return StorageLease(
            storage=storage,
            owned=False,
            status="OWNERSHIP_LOST",
            canonical_path=os.path.realpath(storage),
            reason=f"保存領域 {storage} のディレクトリ inode がロック取得中に置換されたため停止しました。",
        )


def active_lease_for(storage: Path) -> StorageLease | None:
    """Return this process's active ``StorageLease`` for ``storage`` if one is held."""
    with _REGISTRY_LOCK:
        with contextlib.suppress(OSError):
            st = os.stat(storage)
            return _PROCESS_LEASES.get((st.st_dev, st.st_ino))
    return None


def verify_write_lease() -> None:
    """Check the original lease again before mutating a path within a write scope."""
    lease = _WRITE_LEASE.get()
    if lease is not None:
        lease.verify_still_valid()


@contextlib.contextmanager
def pinned_staging_directory(path: Path) -> Iterator[Path]:
    """Give serializers an existing directory without a creatable path back to the root."""
    verify_write_lease()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(path, flags)
    try:
        verify_write_lease()
        yield Path("/proc/self/fd") / str(fd)
        verify_write_lease()
    finally:
        os.close(fd)


def latch_indeterminate_for_storage(storage: Path, reason: str) -> None:
    """Stop the owner after a commit error, distinguishing a lost storage root."""
    lease = _WRITE_LEASE.get()
    if lease is not None:
        lease.verify_still_valid(storage)
    else:
        lease = active_lease_for(storage)
    if lease is not None:
        lease.mark_indeterminate(reason)


@contextlib.contextmanager
def write_scope(storage: Path, *, lease: StorageLease | None = None) -> Iterator[StorageLease]:
    """Reuse the operation's lease, or acquire a scoped lease for a standalone writer."""
    bound = _WRITE_LEASE.get()
    if bound is not None and lease is not None and bound is not lease:
        raise StorageOwnershipError("OWNERSHIP_LOST", "cannot replace the current operation's storage lease")
    lease = bound if bound is not None else lease
    acquired = lease is None
    if lease is None:
        lease = _acquire_lease(storage, create_if_missing=True, long_lived=False)
    if not lease.owned:
        raise StorageOwnershipError(
            lease.status,
            lease.reason or f"保存領域 {storage} は別プロセスが排他所有しているため書き込みできません。",
        )
    try:
        with lease.thread_lock:
            lease.verify_still_valid(storage)
            token = _WRITE_LEASE.set(lease)
            try:
                yield lease
            finally:
                _WRITE_LEASE.reset(token)
    finally:
        if acquired:
            with _REGISTRY_LOCK:
                if lease.scoped_depth > 0:
                    lease.scoped_depth -= 1
                if not lease.long_lived and lease.scoped_depth == 0:
                    lease._release_locked(new_status="RELEASED", reason=lease.reason)


def _after_fork_child() -> None:
    """A fork inherits file descriptions, never authority to act for the parent."""
    global _REGISTRY_LOCK
    _REGISTRY_LOCK = threading.Lock()
    _WRITE_LEASE.set(None)
    for lease in _PROCESS_LEASES.values():
        if lease.fd is not None:
            # LOCK_UN on the shared open file description would also unlock the parent.
            os.close(lease.fd)
            lease.fd = None
        lease.owned = False
        lease.status = "STORAGE_LOCKED"
    _PROCESS_LEASES.clear()


os.register_at_fork(after_in_child=_after_fork_child)
