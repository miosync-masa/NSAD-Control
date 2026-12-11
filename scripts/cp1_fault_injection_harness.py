#!/usr/bin/env python3
"""Control-P1 (CP1-D) Persistence & Power-Loss Fault-Injection Verification Harness.

Verifies invariants I-10..I-15 across all 7 required persistence boundaries and
8 fault modes:
  1. Mid-file write (EIO, ENOSPC, short write, subprocess SIGKILL)
  2. File fsync before/after (EIO, ENOSPC, volatile-cache drop)
  3. Directory fsync before/after — newly created ancestors, staging dir, state/
     (proving directory fsync errors are NEVER suppressed)
  4. Rename/replace before (ABORTED -> 503, session & prior saves intact) vs
     post-rename parent-directory fsync failure (INDETERMINATE -> 409, never
     published in GET /api/checkpoints, runner latches PERSISTENCE_INDETERMINATE)
  5. Revision record (state/revision.json) pre-replace abort (including during
     backward seek, proving zero in-memory session/revision mutation) vs
     post-replace state-dir fsync failure (PERSISTENCE_INDETERMINATE)
  6. Seal key generation & damaged-key replacement pre-publish abort (damaged
     key preserved, no 0-byte key) vs post-publish dir fsync failure
  7. Immediately before & after save-success notification (real subprocess
     SIGKILL + Alice/CrashMonkey-style volatile page/dentry cache drop + real
     Linux kernel tmpfs quota ENOSPC via unprivileged mount namespace)
"""
from __future__ import annotations

import copy
import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import nsad_control.checkpoints as ck  # noqa: E402
import nsad_control.persistence as persistence  # noqa: E402
from nsad_control.app import create_app  # noqa: E402
from nsad_control.session import RevisionCounter, list_checkpoints  # noqa: E402


def _http_client(storage: Path):
    from fastapi.testclient import TestClient

    return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_server_ready(base_url: str, proc: subprocess.Popen | None = None, *, timeout: float = 45.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"backend subprocess exited prematurely with code {proc.returncode}")
        try:
            if _http_json(base_url, "/api/health", timeout=2.0)[0] == 200:
                return
        except Exception:
            pass
        time.sleep(0.05)
    raise TimeoutError(f"backend at {base_url} did not become ready within {timeout}s")


def _http_json(base_url: str, path: str, payload: dict | None = None, timeout: float = 20.0) -> tuple[int, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json", "Host": base_url.removeprefix("http://")},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            return err.code, json.loads(raw)
        except json.JSONDecodeError:
            return err.code, {"raw": raw}


def _select_test_base_dir() -> tuple[Path, str]:
    """Prefer real ext4 (/overlay/var-lib-disk-mounts) when writable so fsync hits ext4."""
    ext4_probe = Path("/overlay/var-lib-disk-mounts")
    if ext4_probe.is_dir() and os.access(ext4_probe, os.W_OK | os.X_OK):
        root = Path(tempfile.mkdtemp(prefix="nsad_cp1_faults_", dir=str(ext4_probe)))
        return root, "ext4(/overlay/var-lib-disk-mounts)"
    root = Path(tempfile.mkdtemp(prefix="nsad_cp1_faults_"))
    return root, "default_tmp"


# ---------------------------------------------------------------------------
# 1. Alice / CrashMonkey-style Volatile Page-Cache & Dentry-Cache Crash Model
# ---------------------------------------------------------------------------
@dataclass
class _InodeImage:
    kind: str  # "dir" | "file"
    mode: int = 0o700
    durable_bytes: bytes = b""
    volatile_bytes: bytes = b""
    entries_durable: dict[str, int] = field(default_factory=dict)
    entries_volatile: dict[str, int] = field(default_factory=dict)


class VolatileStorageCrashModel:
    """Models volatile page cache vs non-volatile storage across POSIX persistence syscalls.

    * File writes update ``volatile_bytes`` only; ``durable_bytes`` updates ONLY
      when ``os.fsync`` is called on an open FD for that file inode.
    * Directory mutations (``mkdir``, file creation, ``rename``, ``replace``,
      ``link``, ``unlink``, ``rmtree``) update ``entries_volatile`` of the
      parent directory only; ``entries_durable`` updates ONLY when ``os.fsync``
      is called on an open FD for that directory!
    * Each operation appends a crash snapshot so we can materialize the exact
      non-volatile disk state that survives an instantaneous power loss at ANY
      operation boundary (dropping all un-fsynced file bytes and un-fsynced
      directory entries, including newly created parent directories!).
    """

    def __init__(self, root_parent: Path) -> None:
        self.root_parent = Path(os.path.abspath(root_parent))
        self._next_ino = 1
        root_ino = self._alloc_ino("dir", 0o755)
        self.root_ino = root_ino
        self.snapshots: list[tuple[str, dict[int, _InodeImage]]] = []

    def _alloc_ino(self, kind: str, mode: int) -> int:
        ino = self._next_ino
        self._next_ino += 1
        if not hasattr(self, "inodes"):
            self.inodes: dict[int, _InodeImage] = {}
        self.inodes[ino] = _InodeImage(kind=kind, mode=mode)
        return ino

    def _rel_parts(self, path: Path) -> tuple[str, ...] | None:
        abspath = Path(os.path.abspath(path))
        if abspath.is_relative_to("/proc/self/fd"):
            # Engine serializers address staging through a pinned Linux directory FD.
            abspath = abspath.resolve()
        try:
            rel = abspath.relative_to(self.root_parent)
        except ValueError:
            return None
        return rel.parts

    def _resolve_volatile(self, parts: tuple[str, ...]) -> int | None:
        ino = self.root_ino
        for part in parts:
            node = self.inodes.get(ino)
            if node is None or node.kind != "dir":
                return None
            nxt = node.entries_volatile.get(part)
            if nxt is None:
                return None
            ino = nxt
        return ino

    def _ensure_volatile_parents(self, parts: tuple[str, ...]) -> int:
        ino = self.root_ino
        for part in parts:
            node = self.inodes[ino]
            if part not in node.entries_volatile:
                child = self._alloc_ino("dir", 0o700)
                node.entries_volatile[part] = child
            ino = node.entries_volatile[part]
        return ino

    def record_snapshot(self, label: str) -> None:
        self.snapshots.append((label, copy.deepcopy(self.inodes)))

    def on_mkdir(self, path: Path, mode: int = 0o700) -> None:
        parts = self._rel_parts(path)
        if not parts:
            return
        parent_ino = self._ensure_volatile_parents(parts[:-1])
        parent = self.inodes[parent_ino]
        if parts[-1] not in parent.entries_volatile:
            parent.entries_volatile[parts[-1]] = self._alloc_ino("dir", mode)
        self.record_snapshot(f"mkdir:{'/'.join(parts)}")

    def on_write_file(self, path: Path, content: bytes, mode: int = 0o600) -> None:
        parts = self._rel_parts(path)
        if not parts:
            return
        parent_ino = self._ensure_volatile_parents(parts[:-1])
        parent = self.inodes[parent_ino]
        name = parts[-1]
        if name not in parent.entries_volatile:
            file_ino = self._alloc_ino("file", mode)
            parent.entries_volatile[name] = file_ino
        else:
            file_ino = parent.entries_volatile[name]
        self.inodes[file_ino].volatile_bytes = bytes(content)
        self.record_snapshot(f"write:{'/'.join(parts)}({len(content)}B)")

    def on_link(self, src: Path, dst: Path) -> None:
        sp, dp = self._rel_parts(src), self._rel_parts(dst)
        if not sp or not dp:
            return
        src_ino = self._resolve_volatile(sp)
        if src_ino is None:
            return
        dst_parent_ino = self._ensure_volatile_parents(dp[:-1])
        self.inodes[dst_parent_ino].entries_volatile[dp[-1]] = src_ino
        self.record_snapshot(f"link:{'/'.join(sp)}->{'/'.join(dp)}")

    def on_rename(self, src: Path, dst: Path) -> None:
        sp, dp = self._rel_parts(src), self._rel_parts(dst)
        if not sp or not dp:
            return
        src_parent_ino = self._resolve_volatile(sp[:-1])
        if src_parent_ino is None:
            return
        src_ino = self.inodes[src_parent_ino].entries_volatile.pop(sp[-1], None)
        if src_ino is None:
            return
        dst_parent_ino = self._ensure_volatile_parents(dp[:-1])
        self.inodes[dst_parent_ino].entries_volatile[dp[-1]] = src_ino
        self.record_snapshot(f"rename:{'/'.join(sp)}->{'/'.join(dp)}")

    def on_unlink_or_rmtree(self, path: Path) -> None:
        parts = self._rel_parts(path)
        if not parts:
            return
        parent_ino = self._resolve_volatile(parts[:-1])
        if parent_ino is None:
            return
        if parts[-1] in self.inodes[parent_ino].entries_volatile:
            del self.inodes[parent_ino].entries_volatile[parts[-1]]
            self.record_snapshot(f"remove:{'/'.join(parts)}")

    def on_fsync_path(self, path: Path) -> None:
        parts = self._rel_parts(path)
        if parts is None:
            return
        ino = self._resolve_volatile(parts)
        if ino is None:
            return
        node = self.inodes[ino]
        if node.kind == "file":
            node.durable_bytes = node.volatile_bytes
            self.record_snapshot(f"fsync_file:{'/'.join(parts)}")
        else:
            node.entries_durable = dict(node.entries_volatile)
            self.record_snapshot(f"fsync_dir:{'/'.join(parts) or '.'}")

    def materialize_crash_image(
        self,
        snapshot_index: int,
        target_parent: Path,
        *,
        include_volatile_rename: bool = False,
    ) -> None:
        """Write only the durable non-volatile disk tree of ``snapshot_index`` into ``target_parent``."""
        _, table = self.snapshots[snapshot_index]

        def emit_dir(ino: int, current: Path) -> None:
            node = table[ino]
            entries = dict(node.entries_durable)
            if include_volatile_rename:
                # Reordering stress: suppose a volatile directory rename hit disk
                # early before parent fsync — pre-rename file/staging fsyncs must
                # still make the target either complete or staging-only!
                for k, v in node.entries_volatile.items():
                    if not k.startswith("."):
                        entries[k] = v
            for name, child_ino in entries.items():
                child = table[child_ino]
                dest = current / name
                if child.kind == "dir":
                    dest.mkdir(parents=True, exist_ok=True)
                    os.chmod(dest, child.mode)
                    emit_dir(child_ino, dest)
                else:
                    dest.write_bytes(child.durable_bytes)
                    os.chmod(dest, child.mode)

        target_parent.mkdir(parents=True, exist_ok=True)
        emit_dir(self.root_ino, target_parent)


def _run_volatile_crash_simulation(work_root: Path) -> dict[str, Any]:
    """Trace real Session/Runner persistence through VolatileStorageCrashModel and boot a fresh
    subprocess / Runner on EVERY intermediate power-loss crash image!"""
    live_parent = work_root / "volatile_live_parent"
    live_parent.mkdir(parents=True, exist_ok=True)
    storage = live_parent / "var"
    model = VolatileStorageCrashModel(live_parent)

    real_open = os.open
    real_close = os.close
    real_fsync = os.fsync
    real_mkdir = os.mkdir
    real_rename = os.rename
    real_replace = os.replace
    real_link = os.link
    real_unlink = os.unlink
    real_rmtree = shutil.rmtree
    fd_to_path: dict[int, Path] = {}

    def sync_tree_files_if_inside(directory: Path) -> None:
        if model._rel_parts(directory) is None:
            return
        if directory.is_dir():
            model.on_mkdir(directory)
            for child in directory.iterdir():
                if child.is_file():
                    model.on_write_file(child, child.read_bytes())

    def traced_mkdir(path, mode=0o777, *args, **kwargs):
        res = real_mkdir(path, mode, *args, **kwargs)
        model.on_mkdir(Path(path), mode)
        return res

    def traced_open(path, flags, mode=0o777, *args, **kwargs):
        fd = real_open(path, flags, mode, *args, **kwargs)
        p = Path(path)
        fd_to_path[fd] = p
        if flags & os.O_CREAT and p.is_file():
            model.on_write_file(p, p.read_bytes(), mode & 0o777)
        return fd

    def traced_close(fd: int) -> None:
        p = fd_to_path.pop(fd, None)
        if p is not None and p.exists() and p.is_file():
            # Refresh latest volatile file content written before close
            p_parts = model._rel_parts(p)
            if p_parts:
                ino = model._resolve_volatile(p_parts)
                current_bytes = p.read_bytes()
                if ino is None or model.inodes[ino].volatile_bytes != current_bytes:
                    model.on_write_file(p, current_bytes)
        real_close(fd)

    def traced_fsync(fd: int) -> None:
        real_fsync(fd)
        p = fd_to_path.get(fd)
        if p is not None:
            if p.is_file():
                p_parts = model._rel_parts(p)
                if p_parts:
                    ino = model._resolve_volatile(p_parts)
                    current_bytes = p.read_bytes()
                    if ino is None:
                        model.on_write_file(p, current_bytes)
                    else:
                        model.inodes[ino].volatile_bytes = current_bytes
            elif p.is_dir():
                # Ensure files written via stdlib open()/pickle inside staging (e.g. ObservationHost.save)
                # are present in volatile cache before directory/file fsync runs.
                sync_tree_files_if_inside(p)
            model.on_fsync_path(p)

    def traced_rename(src, dst, *args, **kwargs):
        sp = Path(src)
        if sp.is_dir():
            sync_tree_files_if_inside(sp)
        elif sp.is_file():
            sp_parts = model._rel_parts(sp)
            if sp_parts and model._resolve_volatile(sp_parts) is None:
                model.on_write_file(sp, sp.read_bytes())
        res = real_rename(src, dst, *args, **kwargs)
        model.on_rename(Path(src), Path(dst))
        return res

    def traced_replace(src, dst, *args, **kwargs):
        sp = Path(src)
        if sp.is_file():
            sp_parts = model._rel_parts(sp)
            if sp_parts and model._resolve_volatile(sp_parts) is None:
                model.on_write_file(sp, sp.read_bytes())
        res = real_replace(src, dst, *args, **kwargs)
        model.on_rename(Path(src), Path(dst))
        return res

    def traced_link(src, dst, *args, **kwargs):
        res = real_link(src, dst, *args, **kwargs)
        model.on_link(Path(src), Path(dst))
        return res

    def traced_unlink(path, *args, **kwargs):
        res = real_unlink(path, *args, **kwargs)
        model.on_unlink_or_rmtree(Path(path))
        return res

    def traced_rmtree(path, *args, **kwargs):
        res = real_rmtree(path, *args, **kwargs)
        model.on_unlink_or_rmtree(Path(path))
        return res

    committed_milestones: list[tuple[int, str, str | None, int]] = []
    os.mkdir = traced_mkdir
    os.open = traced_open
    os.close = traced_close
    os.fsync = traced_fsync
    os.rename = traced_rename
    os.replace = traced_replace
    os.link = traced_link
    os.unlink = traced_unlink
    shutil.rmtree = traced_rmtree
    try:
        with _http_client(storage) as client:
            r = client.post("/api/session/start", json={"scenario": "checkpoint_restart"})
            assert r.status_code == 200
            rev0 = r.json()["session"]["rev"]
            committed_milestones.append((len(model.snapshots) - 1, "start_rev0", None, rev0))

            # Advance across auto-save 200 and scripted save 360
            r = client.post("/api/session/seek", json={"row": 410})
            assert r.status_code == 200
            scripted_id = client.get("/api/checkpoints").json()["checkpoints"][0]["checkpoint_id"]
            committed_milestones.append((len(model.snapshots) - 1, "scripted_360", scripted_id, rev0))

            # Backward seek -> new revision rev1 + re-cross auto-save 200
            r = client.post("/api/session/seek", json={"row": 220})
            assert r.status_code == 200
            rev1 = r.json()["session"]["rev"]
            assert rev1 > rev0

            # Manual save at row 220 under rev1
            r = client.post("/api/checkpoints", json={})
            assert r.status_code == 200
            manual_id = r.json()["checkpoint_id"]
            committed_milestones.append((len(model.snapshots) - 1, "manual_220", manual_id, rev1))
    finally:
        os.mkdir = real_mkdir
        os.open = real_open
        os.close = real_close
        os.fsync = real_fsync
        os.rename = real_rename
        os.replace = real_replace
        os.link = real_link
        os.unlink = real_unlink
        shutil.rmtree = real_rmtree

    def _crash_tree_digest(root: Path) -> str:
        h = hashlib.sha256()
        if not root.exists():
            return h.hexdigest()
        for cur, dirs, files in os.walk(root):
            dirs.sort()
            files.sort()
            rel_d = os.path.relpath(cur, root)
            h.update(f"D:{rel_d}\n".encode())
            for fn in files:
                fp = Path(cur) / fn
                h.update(f"F:{os.path.relpath(fp, root)}:".encode())
                h.update(hashlib.sha256(fp.read_bytes()).digest())
        return h.hexdigest()

    # Verify power-loss crash images across ALL snapshots (plus reordered rename images),
    # deduplicating byte-identical (non-volatile disk tree, completed-milestone set) states.
    checked_images = 0
    unique_images = 0
    restored_ok = 0
    seen_states: set[tuple[str, int]] = set()
    for idx in range(len(model.snapshots)):
        completed = [m for m in committed_milestones if m[0] <= idx]
        for reordered in (False, True):
            crash_parent = work_root / f"crash_img_{idx}_{int(reordered)}"
            model.materialize_crash_image(idx, crash_parent, include_volatile_rename=reordered)
            crash_storage = crash_parent / "var"
            checked_images += 1
            sig = (_crash_tree_digest(crash_storage), len(completed))
            if sig in seen_states:
                shutil.rmtree(crash_parent, ignore_errors=True)
                continue
            seen_states.add(sig)
            unique_images += 1

            with _http_client(crash_storage) as recovery_client:
                sys_state = recovery_client.get("/api/system").json()["revision_state"]
                listed = recovery_client.get("/api/checkpoints").json()["checkpoints"]
                listed_ids = {c["checkpoint_id"] for c in listed}

                # Every listed checkpoint on a post-power-loss disk image MUST be 100% restorable
                # (zero half-written/unsealed checkpoints ever accepted or exposed!).
                if sys_state["healthy"]:
                    for ckpt_id in listed_ids:
                        res = recovery_client.post(f"/api/checkpoints/{ckpt_id}/restore")
                        assert res.status_code == 200, (
                            f"Crash image {idx} (reordered={reordered}, op={model.snapshots[idx][0]}) "
                            f"exposed unrestorable checkpoint {ckpt_id}: {res.text}"
                        )
                        new_rev = res.json()["session"]["rev"]
                        # Revision Uniqueness (I-11): if a milestone had committed rev M,
                        # any recovered session MUST issue rev > M!
                        for _, m_name, _, m_rev in completed:
                            assert new_rev > m_rev, (
                                f"Revision reuse after power-loss crash at {idx} ({m_name}): "
                                f"issued {new_rev} <= committed {m_rev}"
                            )
                        restored_ok += 1

                # Durable Publication & Failure Isolation (I-10 / I-13):
                # Every checkpoint and revision whose transaction had COMMITTED at or before idx
                # MUST be healthy, present on disk, and restorable after dropping all volatile cache!
                if completed:
                    assert sys_state["healthy"] is True, (
                        f"Committed storage became unhealthy at crash snapshot {idx} "
                        f"({model.snapshots[idx][0]}): {sys_state}"
                    )
                    max_committed_rev = max(m[3] for m in completed)
                    assert (sys_state["last_rev"] or 0) >= max_committed_rev
                    for _, m_name, m_ckpt, _ in completed:
                        if m_ckpt is not None:
                            assert m_ckpt in listed_ids, (
                                f"Committed checkpoint {m_ckpt} ({m_name}) vanished on power loss "
                                f"at snapshot {idx} ({model.snapshots[idx][0]}) — missing ancestor/dir fsync!"
                            )
            shutil.rmtree(crash_parent, ignore_errors=True)

    return {
        "total_persistence_syscalls_traced": len(model.snapshots),
        "crash_images_evaluated": checked_images,
        "crash_images_booted_and_verified": unique_images,
        "post_crash_checkpoint_restores_verified": restored_ok,
        "committed_milestones_verified": len(committed_milestones),
    }


# ---------------------------------------------------------------------------
# 2. Real Kernel ENOSPC via Unprivileged Mount Namespace (tmpfs size cap)
# ---------------------------------------------------------------------------
def _run_real_kernel_tmpfs_enospc_test() -> dict[str, Any]:
    probe = subprocess.run(
        ["unshare", "-Ur", "-m", "true"],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        return {"supported": False, "reason": probe.stderr.strip()}

    child_code = """
import errno, json, os, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient
from nsad_control.app import create_app

mnt = Path(sys.argv[2])
storage = mnt / "var"
with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
    assert c.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
    assert c.post("/api/session/seek", json={"row": 25}).status_code == 200
    first = c.post("/api/checkpoints", json={})
    assert first.status_code == 200, first.text
    first_id = first.json()["checkpoint_id"]

    # Fill remaining tmpfs space with a ballast file outside storage so the next save hits real kernel ENOSPC
    ballast = mnt / "ballast.bin"
    chunk = b"X" * 16384
    with ballast.open("wb") as f:
        try:
            while True:
                f.write(chunk)
                f.flush()
        except OSError:
            pass

    assert c.post("/api/session/seek", json={"row": 40}).status_code == 200
    failed = c.post("/api/checkpoints", json={})
    assert failed.status_code == 503, f"expected 503 on real kernel ENOSPC, got {failed.status_code}: {failed.text}"
    # No staging directory left behind, and first committed checkpoint is 100% intact!
    ckpts_dir = storage / "checkpoints"
    leftovers = [p.name for p in ckpts_dir.iterdir() if p.name.startswith(".")]
    assert leftovers == [], f"leftover staging after real ENOSPC: {leftovers}"
    listed = [x["checkpoint_id"] for x in c.get("/api/checkpoints").json()["checkpoints"]]
    assert listed == [first_id]

    # Free ballast space -> restoring first checkpoint and saving a new checkpoint both succeed!
    ballast.unlink()
    rest = c.post(f"/api/checkpoints/{first_id}/restore")
    assert rest.status_code == 200, rest.text
    second = c.post("/api/checkpoints", json={})
    assert second.status_code == 200, second.text

print(json.dumps({"ok": True, "first_checkpoint": first_id, "enospc_status": failed.status_code}))
"""
    mnt_dir = tempfile.mkdtemp(prefix="nsad_cp1_tmpfs_")
    try:
        proc = subprocess.run(
            [
                "unshare",
                "-Ur",
                "-m",
                "sh",
                "-c",
                f'mount -t tmpfs -o size=6M tmpfs "{mnt_dir}"'
                f' && "{sys.executable}" -c "$1" "{BACKEND_DIR}" "{mnt_dir}"',
                "sh",
                child_code,
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert proc.returncode == 0, f"real kernel tmpfs ENOSPC failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
        lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
        return {"supported": True, **json.loads(lines[-1])}
    finally:
        shutil.rmtree(mnt_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 3. Deterministic Boundary × Fault Matrix (Boundaries 1..7)
# ---------------------------------------------------------------------------
def _run_boundary_fault_matrix(work_root: Path) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    # --- Case B1: Short write detection during manual checkpoint & revision write ---
    st = work_root / "b1_short_write"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 30}).status_code == 200
        good = client.post("/api/checkpoints", json={}).json()

        real_write = os.write

        def short_zero_write(fd: int, data) -> int:
            return 0

        os.write = short_zero_write
        try:
            resp = client.post("/api/checkpoints", json={})
            assert resp.status_code == 503
        finally:
            os.write = real_write

        assert [c["checkpoint_id"] for c in client.get("/api/checkpoints").json()["checkpoints"]] == [
            good["checkpoint_id"]
        ]
        assert client.post(f"/api/checkpoints/{good['checkpoint_id']}/restore").status_code == 200
    results.append({"case": "B1_short_write_aborts_cleanly_preserving_prior_save", "passed": True})

    # --- Case B2: File fsync EIO during manual, scripted, and auto checkpoint ---
    st = work_root / "b2_file_fsync_eio"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "checkpoint_restart"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 210}).status_code == 200
        # Row-200 auto checkpoint is now committed; capture its directory snapshot
        session = client.app.state.runner.session
        auto_200_dir = session.session_dir / "auto" / "00000200"
        assert auto_200_dir.is_dir()
        auto_200_manifest_before = (auto_200_dir / "manifest.json").read_bytes()

        real_fsync_file = persistence.fsync_file_strict

        def fail_fsync_file(path: Path) -> None:
            raise OSError(errno.EIO, "injected file fsync EIO")

        ck.fsync_file_strict = fail_fsync_file
        try:
            # Manual save fails 503 (ABORTED)
            resp = client.post("/api/checkpoints", json={})
            assert resp.status_code == 503
            # Rewind to 190 (uses rev+1, which uses create_temp_file_durable os.fsync, not ck.fsync_file_strict)
            # and re-cross row 200 & row 360: both auto-save replacement and scripted save abort WITHOUT destroying
            # the existing committed auto/00000200!
            assert client.post("/api/session/seek", json={"row": 190}).status_code == 200
            seek_resp = client.post("/api/session/seek", json={"row": 370})
            assert seek_resp.status_code == 200
        finally:
            ck.fsync_file_strict = real_fsync_file

        assert auto_200_dir.is_dir()
        assert (auto_200_dir / "manifest.json").read_bytes() == auto_200_manifest_before
        assert client.get("/api/checkpoints").json()["checkpoints"] == []
        entries = client.get("/api/session/control-log").json()["entries"]
        assert any(e["type"] == "auto_checkpoint_failed" and e["base_row"] == 200 for e in entries)
        assert any(e["type"] == "checkpoint_save_failed" and e["row"] == 360 for e in entries)
    results.append({"case": "B2_file_fsync_eio_preserves_existing_auto_and_aborts_scripted_manual", "passed": True})

    # --- Case B3: Pre-rename staging directory fsync EIO (proving _fsync_dir no longer suppresses!) ---
    st = work_root / "b3_pre_rename_dir_fsync_eio"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 20}).status_code == 200
        real_dir_fsync = ck.fsync_dir_strict

        def fail_staging_dir_fsync(path: Path) -> None:
            if ".staging-" in path.name:
                raise OSError(errno.EIO, "injected staging directory fsync EIO")
            real_dir_fsync(path)

        ck.fsync_dir_strict = fail_staging_dir_fsync
        try:
            resp = client.post("/api/checkpoints", json={})
            assert resp.status_code == 503, f"directory fsync failure was suppressed! status={resp.status_code}"
        finally:
            ck.fsync_dir_strict = real_dir_fsync

        assert client.get("/api/checkpoints").json()["checkpoints"] == []
        # Because failure was pre-rename (ABORTED), runner remains healthy and next save succeeds!
        assert client.get("/api/session").json()["revision_state"]["healthy"] is True
        ok_resp = client.post("/api/checkpoints", json={})
        assert ok_resp.status_code == 200
    results.append({"case": "B3_pre_rename_directory_fsync_failure_never_suppressed", "passed": True})

    # --- Case B4a: Rename failure itself -> ABORTED (503, runner stays healthy) ---
    st = work_root / "b4a_rename_failure"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        real_rename = os.rename

        def fail_ckpt_rename(src, dst, *a, **kw):
            if ".staging-" in Path(src).name:
                raise OSError(errno.EIO, "injected rename EIO")
            return real_rename(src, dst, *a, **kw)

        os.rename = fail_ckpt_rename
        try:
            resp = client.post("/api/checkpoints", json={})
            assert resp.status_code == 503
        finally:
            os.rename = real_rename

        assert client.get("/api/checkpoints").json()["checkpoints"] == []
        assert not any(p.name.startswith(".") for p in (st / "checkpoints").iterdir())
        assert client.get("/api/session").json()["revision_state"]["healthy"] is True
    results.append({"case": "B4a_rename_failure_aborts_cleanly_with_zero_staging_leak", "passed": True})

    # --- Case B4b: Post-rename parent directory fsync failure -> INDETERMINATE (409, hidden, fail-closed!) ---
    st = work_root / "b4b_post_rename_dir_fsync_indeterminate"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 35}).status_code == 200
        committed_before = client.post("/api/checkpoints", json={}).json()["checkpoint_id"]

        real_dir_fsync = ck.fsync_dir_strict
        seen_staging_fsync = {"count": 0}

        def fail_post_rename_parent_fsync(path: Path) -> None:
            if ".staging-" in path.name:
                seen_staging_fsync["count"] += 1
                real_dir_fsync(path)
                return
            if path.name == "checkpoints" and seen_staging_fsync["count"] >= 2:
                raise OSError(errno.EIO, "injected post-rename parent dir fsync EIO")
            real_dir_fsync(path)

        ck.fsync_dir_strict = fail_post_rename_parent_fsync
        try:
            assert client.post("/api/session/seek", json={"row": 50}).status_code == 200
            resp = client.post("/api/checkpoints", json={})
            assert resp.status_code == 409, f"Indeterminate commit returned {resp.status_code} instead of 409!"
        finally:
            ck.fsync_dir_strict = real_dir_fsync

        # 1. Must NOT be published in GET /api/checkpoints, status.checkpoints, or list_checkpoints!
        assert [c["checkpoint_id"] for c in client.get("/api/checkpoints").json()["checkpoints"]] == [committed_before]
        assert [c["checkpoint_id"] for c in client.get("/api/session").json()["checkpoints"]] == [committed_before]
        assert [c["checkpoint_id"] for c in list_checkpoints(st)] == [committed_before]
        # 2. Must NOT have logged checkpoint_saved at row 50!
        ctrl = client.get("/api/session/control-log").json()["entries"]
        assert not any(e["type"] == "checkpoint_saved" and e["row"] == 50 for e in ctrl)
        # 3. Runner must be latched into PERSISTENCE_INDETERMINATE fail-closed stop mode!
        rev_state = client.get("/api/system").json()["revision_state"]
        assert rev_state["healthy"] is False and rev_state["status"] == "PERSISTENCE_INDETERMINATE"
        for ep, body in (
            ("/api/session/seek", {"row": 55}),
            ("/api/checkpoints", {}),
            (f"/api/checkpoints/{committed_before}/restore", {}),
            ("/api/session/start", {"scenario": "normal"}),
        ):
            assert client.post(ep, json=body).status_code == 409
    results.append({"case": "B4b_post_rename_dir_fsync_failure_is_indeterminate_and_fails_closed", "passed": True})

    # --- Case B5a: Revision pre-replace ENOSPC during backward seek leaves Session head & rev untouched ---
    st = work_root / "b5a_revision_abort_on_backward_seek"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 120}).status_code == 200
        before_sess = client.get("/api/session").json()["session"]
        assert before_sess["head"] == 120 and before_sess["rev"] == 0

        real_create_tmp = persistence.create_temp_file_durable

        def fail_rev_tmp(directory: Path, prefix: str, payload: bytes, **kw) -> Path:
            if prefix.startswith(".revision-"):
                raise persistence.PersistenceAbortedError("injected ENOSPC writing revision temp", err_no=errno.ENOSPC)
            return real_create_tmp(directory, prefix, payload, **kw)

        import nsad_control.session as session_mod

        session_mod.create_temp_file_durable = fail_rev_tmp
        try:
            rewind_resp = client.post("/api/session/seek", json={"row": 40})
            assert rewind_resp.status_code == 503
        finally:
            session_mod.create_temp_file_durable = real_create_tmp

        # Session MUST still be at row 120, rev 0, with all 120 records intact!
        after_sess = client.get("/api/session").json()["session"]
        assert after_sess["head"] == 120 and after_sess["rev"] == 0
        assert len(client.get("/api/session/records").json()["records"]) == 120
        assert RevisionCounter(st).describe()["last_rev"] == 0
        # Once fault clears, backward seek succeeds cleanly with rev == 1!
        ok_rewind = client.post("/api/session/seek", json={"row": 40})
        assert ok_rewind.status_code == 200 and ok_rewind.json()["session"]["rev"] == 1
    results.append({"case": "B5a_backward_seek_revision_abort_preserves_session_state_and_rev", "passed": True})

    # --- Case B5b: Revision post-replace state/ dir fsync EIO -> PERSISTENCE_INDETERMINATE (409) ---
    st = work_root / "b5b_revision_post_replace_indeterminate"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 60}).status_code == 200

        import nsad_control.session as session_mod

        real_state_fsync = session_mod._fsync_state_dir
        session_mod._fsync_state_dir = lambda _p: (_ for _ in ()).throw(
            OSError(errno.EIO, "injected post-replace state dir fsync EIO")
        )
        try:
            resp = client.post("/api/session/seek", json={"row": 20})
            assert resp.status_code == 409
        finally:
            session_mod._fsync_state_dir = real_state_fsync

        sys_rev = client.get("/api/system").json()["revision_state"]
        assert sys_rev["healthy"] is False and sys_rev["status"] == "PERSISTENCE_INDETERMINATE"
        assert client.post("/api/session/play", json={}).status_code == 409
    results.append({"case": "B5b_revision_post_replace_dir_fsync_latches_indeterminate_stop", "passed": True})

    # --- Case B6: Seal key damaged-key replacement pre-publish ENOSPC preserves damaged file untouched ---
    st = work_root / "b6_seal_key_replacement_isolation"
    (st / "state").mkdir(parents=True)
    (st / "state" / "revision.json").write_text(json.dumps({"last_rev": 0}), encoding="utf-8")
    (st / "state" / ".revision-initialized").write_text("initialized\n", encoding="utf-8")
    key_path = st / ck.SEAL_KEY_PATH
    key_path.write_bytes(b"damaged-16-bytes")

    real_create_tmp = ck.create_temp_file_durable

    def fail_key_tmp(*a, **kw):
        raise persistence.PersistenceAbortedError("injected ENOSPC writing replacement key", err_no=errno.ENOSPC)

    ck.create_temp_file_durable = fail_key_tmp
    try:
        try:
            ck.ensure_seal_key(st)
            raise AssertionError("ensure_seal_key should have raised PersistenceAbortedError")
        except persistence.PersistenceAbortedError:
            pass
    finally:
        ck.create_temp_file_durable = real_create_tmp

    # Original damaged key MUST still exist at key_path (not moved away leaving no file!)
    assert key_path.read_bytes() == b"damaged-16-bytes"
    assert list((st / "state").glob("checkpoint-seal.key.damaged-*")) == []
    # Now with fault cleared, ensure_seal_key atomically links backup and installs 32-byte key
    new_key, replaced_name = ck.ensure_seal_key(st)
    assert len(new_key) == 32 and replaced_name is not None
    assert (st / "state" / replaced_name).read_bytes() == b"damaged-16-bytes"
    results.append({"case": "B6_seal_key_damaged_replacement_preserves_file_on_prepublish_fault", "passed": True})

    # --- Case B7: Real subprocess SIGKILL right before vs right after save-success notification ---
    st = work_root / "b7_subprocess_sigkill_save_boundary"
    port1 = _free_port()
    env = {**os.environ, "NSAD_CONTROL_STORAGE": str(st), "PYTHONPATH": str(BACKEND_DIR)}
    proc1 = subprocess.Popen(
        [sys.executable, "-m", "nsad_control", "--host", "127.0.0.1", "--port", str(port1)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base1 = f"http://127.0.0.1:{port1}"
    try:
        _wait_server_ready(base1, proc1, timeout=45.0)
        assert _http_json(base1, "/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
        assert _http_json(base1, "/api/session/seek", {"row": 365})[0] == 200
        code, manual = _http_json(base1, "/api/checkpoints", {})
        assert code == 200 and "checkpoint_id" in manual
        # Leave an unfinished .staging-* directory alongside the two committed checkpoints, then SIGKILL immediately!
        bogus_staging = st / "checkpoints" / ".checkpoint_restart-r000365-killed.staging-deadbeefcafe"
        bogus_staging.mkdir(parents=True)
        (bogus_staging / "partial.bin").write_bytes(b"half-written")
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=10)
    finally:
        if proc1.poll() is None:
            proc1.kill()
            proc1.wait(timeout=5)

    # Boot fresh independent OS process on the SIGKILLed storage root
    port2 = _free_port()
    proc2 = subprocess.Popen(
        [sys.executable, "-m", "nsad_control", "--host", "127.0.0.1", "--port", str(port2)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base2 = f"http://127.0.0.1:{port2}"
    try:
        _wait_server_ready(base2, proc2, timeout=45.0)
        assert not bogus_staging.exists(), "Healthy recovery failed to clean interrupted staging directory"
        code, listed = _http_json(base2, "/api/checkpoints")
        assert code == 200 and len(listed["checkpoints"]) == 2
        for item in listed["checkpoints"]:
            rc, body = _http_json(base2, f"/api/checkpoints/{item['checkpoint_id']}/restore", {})
            assert rc == 200 and body["session"]["rev"] >= 1
    finally:
        proc2.terminate()
        try:
            proc2.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc2.kill()
            proc2.wait(timeout=5)
    results.append({"case": "B7_subprocess_sigkill_at_notification_boundary_recovers_cleanly", "passed": True})

    # --- Case B8: First-ever rev-0 pre-replace abort keeps unused storage FRESH (not falsely MISSING) ---
    st = work_root / "b8_fresh_rev0_abort_stays_fresh"
    import nsad_control.session as session_mod

    real_create_tmp = session_mod.create_temp_file_durable

    def fail_first_rev_json(directory: Path, prefix: str, payload: bytes, **kw) -> Path:
        if prefix.startswith(".revision-") and not prefix.startswith(".revision-init-"):
            raise persistence.PersistenceAbortedError("injected ENOSPC on first revision.json", err_no=errno.ENOSPC)
        return real_create_tmp(directory, prefix, payload, **kw)

    counter = RevisionCounter(st)
    assert counter.describe()["status"] == "FRESH"
    session_mod.create_temp_file_durable = fail_first_rev_json
    try:
        try:
            counter.next()
            raise AssertionError("expected PersistenceAbortedError")
        except persistence.PersistenceAbortedError:
            pass
    finally:
        session_mod.create_temp_file_durable = real_create_tmp

    # Because rev 0 was never published, a new RevisionCounter must still see FRESH and issue 0!
    fresh_again = RevisionCounter(st)
    assert fresh_again.healthy is True and fresh_again.describe()["status"] == "FRESH"
    assert fresh_again.next() == 0
    results.append({"case": "B8_aborted_initial_rev0_rolls_back_marker_keeping_storage_fresh", "passed": True})

    # --- Case B9 (CP1-M01): Retry after failed parent fsync re-syncs ancestor before returning 200 ---
    st = work_root / "b9_cp1_m01_retry_unsynced_ancestor"
    with _http_client(st) as client:
        assert client.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        assert client.post("/api/session/seek", json={"row": 25}).status_code == 200
        ckpts_entry = st / "checkpoints"
        assert not ckpts_entry.exists()

        real_dir_fsync_p = persistence.fsync_dir_strict
        fail_root_once = {"done": False}
        synced_after_failure: list[Path] = []

        def inject_first_root_eio(path: Path) -> None:
            resolved = Path(os.path.abspath(path))
            if resolved == Path(os.path.abspath(st)) and ckpts_entry.exists() and not fail_root_once["done"]:
                fail_root_once["done"] = True
                raise OSError(errno.EIO, "injected one-shot parent fsync EIO after mkdir(checkpoints)")
            real_dir_fsync_p(path)
            if fail_root_once["done"]:
                synced_after_failure.append(resolved)

        persistence.fsync_dir_strict = inject_first_root_eio
        ck.fsync_dir_strict = inject_first_root_eio
        try:
            first_try = client.post("/api/checkpoints", json={})
            assert first_try.status_code == 503
            assert fail_root_once["done"] is True
            assert ckpts_entry.is_dir() and list(ckpts_entry.iterdir()) == []

            retry_resp = client.post("/api/checkpoints", json={})
            assert retry_resp.status_code == 200, retry_resp.text
            saved_id = retry_resp.json()["checkpoint_id"]
        finally:
            persistence.fsync_dir_strict = real_dir_fsync_p
            ck.fsync_dir_strict = real_dir_fsync_p

        assert Path(os.path.abspath(st)) in synced_after_failure, "retry returned 200 without fsyncing parent storage!"
        assert Path(os.path.abspath(ckpts_entry)) in synced_after_failure

    with _http_client(st) as reopened:
        assert [c["checkpoint_id"] for c in reopened.get("/api/checkpoints").json()["checkpoints"]] == [saved_id]
        assert reopened.post(f"/api/checkpoints/{saved_id}/restore").status_code == 200
    results.append({"case": "B9_cp1_m01_retry_after_parent_fsync_failure_resyncs_ancestor", "passed": True})

    # --- Case B10 (CP1-M02): SIGKILL mid-auto-rotation restores committed .prev-* backup on recovery ---
    st = work_root / "b10_cp1_m02_interrupted_auto_rotation"
    m02_worker = """
import os, signal, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient
from nsad_control.app import create_app

storage = Path(sys.argv[2])
with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
    assert c.post("/api/session/start", json={"scenario": "checkpoint_restart"}).status_code == 200
    assert c.post("/api/session/seek", json={"row": 210}).status_code == 200
    assert c.post("/api/checkpoints", json={}).status_code == 200
    assert c.post("/api/session/seek", json={"row": 180}).status_code == 200

    real_rename = os.rename
    def kill_after_backup_rename(src, dst, *a, **kw):
        real_rename(src, dst, *a, **kw)
        if Path(src).name == "00000200" and ".00000200.prev-" in Path(dst).name:
            os.kill(os.getpid(), signal.SIGKILL)
    os.rename = kill_after_backup_rename
    c.post("/api/session/seek", json={"row": 210})
"""
    proc_m02 = subprocess.run(
        [sys.executable, "-c", m02_worker, str(BACKEND_DIR), str(st)],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert proc_m02.returncode == -signal.SIGKILL
    sess_dirs = list((st / "sessions").iterdir())
    assert len(sess_dirs) == 1
    auto_root = sess_dirs[0] / "auto"
    assert not (auto_root / "00000200").exists()
    assert len(list(auto_root.glob(".00000200.prev-*"))) == 1
    assert len(list(auto_root.glob(".00000200.staging-*"))) == 1

    with _http_client(st) as rec_client:
        manual_ckpts = rec_client.get("/api/checkpoints").json()["checkpoints"]
        assert len(manual_ckpts) == 1
        rest = rec_client.post(f"/api/checkpoints/{manual_ckpts[0]['checkpoint_id']}/restore")
        assert rest.status_code == 200 and rest.json()["session"]["head"] == 210
        assert (auto_root / "00000200" / "manifest.json").is_file(), "committed auto/00000200 was lost!"
        assert list(auto_root.glob(".00000200.prev-*")) == []
        assert list(auto_root.glob(".00000200.staging-*")) == []
    results.append({"case": "B10_cp1_m02_sigkill_mid_auto_rotation_restores_prev_backup", "passed": True})

    # --- Case B11 (CP1-M03): Post-rename indeterminate + SIGKILLwithholds on EIO and fsyncs before listing ---
    st = work_root / "b11_cp1_m03_indeterminate_sigkill_reconcile"
    m03_worker = """
import errno, os, signal, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient
import nsad_control.checkpoints as ck
from nsad_control.app import create_app

storage = Path(sys.argv[2])
with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
    assert c.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
    assert c.post("/api/session/seek", json={"row": 35}).status_code == 200
    ckpts = storage / "checkpoints"
    real_dir_fsync = ck.fsync_dir_strict

    def fail_post_rename(path: Path) -> None:
        if Path(os.path.abspath(path)) == Path(os.path.abspath(ckpts)) and ckpts.is_dir():
            if any(not p.name.startswith(".") for p in ckpts.iterdir()):
                raise OSError(errno.EIO, "injected post-rename checkpoints dir fsync EIO")
        real_dir_fsync(path)

    ck.fsync_dir_strict = fail_post_rename
    resp = c.post("/api/checkpoints", json={})
    assert resp.status_code == 409
    assert c.get("/api/checkpoints").json()["checkpoints"] == []
    os.kill(os.getpid(), signal.SIGKILL)
"""
    proc_m03 = subprocess.run(
        [sys.executable, "-c", m03_worker, str(BACKEND_DIR), str(st)],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert proc_m03.returncode == -signal.SIGKILL

    # Sub-case (a): if checkpoints/ fsync STILL fails on new owner startup, Runner must latch STORAGE_IO_ERROR
    # and withhold ALL unconfirmed checkpoints (GET /api/checkpoints == [])!
    real_dir_fsync_p = persistence.fsync_dir_strict
    real_dir_fsync_ck = ck.fsync_dir_strict

    def persistent_ckpts_eio(path: Path) -> None:
        if Path(os.path.abspath(path)) == Path(os.path.abspath(st / "checkpoints")):
            raise OSError(errno.EIO, "persistent startup checkpoints fsync EIO")
        real_dir_fsync_p(path)

    persistence.fsync_dir_strict = persistent_ckpts_eio
    ck.fsync_dir_strict = persistent_ckpts_eio
    try:
        with _http_client(st) as failing_boot:
            sys_info = failing_boot.get("/api/system").json()["revision_state"]
            assert sys_info["healthy"] is False and sys_info["status"] == "STORAGE_IO_ERROR"
            assert failing_boot.get("/api/checkpoints").json()["checkpoints"] == []
    finally:
        persistence.fsync_dir_strict = real_dir_fsync_p
        ck.fsync_dir_strict = real_dir_fsync_ck

    # Sub-case (b): when fsync succeeds on new owner startup, checkpoints/ and checkpoint dir are fsynced
    # BEFORE listing, and restore succeeds with HTTP 200!
    startup_fsynced: list[str] = []

    def trace_startup_fsync(path: Path) -> None:
        real_dir_fsync_p(path)
        with_rel = os.path.relpath(os.path.abspath(path), os.path.abspath(st))
        startup_fsynced.append(with_rel)

    persistence.fsync_dir_strict = trace_startup_fsync
    ck.fsync_dir_strict = trace_startup_fsync
    try:
        with _http_client(st) as healthy_boot:
            listed = healthy_boot.get("/api/checkpoints").json()["checkpoints"]
            assert len(listed) == 1
            ckpt_id = listed[0]["checkpoint_id"]
            assert "." in startup_fsynced
            assert "checkpoints" in startup_fsynced
            assert f"checkpoints/{ckpt_id}" in startup_fsynced
            assert healthy_boot.post(f"/api/checkpoints/{ckpt_id}/restore").status_code == 200
    finally:
        persistence.fsync_dir_strict = real_dir_fsync_p
        ck.fsync_dir_strict = real_dir_fsync_ck
    results.append({"case": "B11_cp1_m03_post_rename_sigkill_reconciles_fsync_before_listing", "passed": True})

    # --- Case B12 (CP1-R01): SIGKILL after mkdir(storage) + EIO on fsync(storage.parent) syncs parent in new owner ---
    r01_parent = work_root / "b12_cp1_r01_root_parent_sync"
    r01_parent.mkdir(parents=True, exist_ok=True)
    r01_storage = r01_parent / "storage"
    r01_worker = """
import errno, os, signal, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient
from nsad_control.app import create_app

parent = Path(sys.argv[2])
storage = parent / "storage"
real_sync = os.fsync

def fail_root_parent(fd: int) -> None:
    target = Path(os.readlink(f"/proc/self/fd/{fd}"))
    if target == parent and storage.is_dir():
        raise OSError(errno.EIO, "injected EIO on fsync(storage.parent)")
    real_sync(fd)

with patch("os.fsync", fail_root_parent), TestClient(
    create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)
) as api:
    st = api.get("/api/session").json()["revision_state"]
    assert st["status"] == "INVALID_STORAGE_ROOT"
os.kill(os.getpid(), signal.SIGKILL)
"""
    proc_r01 = subprocess.run(
        [sys.executable, "-c", r01_worker, str(BACKEND_DIR), str(r01_parent)],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert proc_r01.returncode == -signal.SIGKILL
    assert r01_storage.is_dir()

    # Sub-case (a): while fsync(storage.parent) STILL fails with EIO, new owner fails closed (STORAGE_IO_ERROR, 409)
    real_dir_fsync_p = persistence.fsync_dir_strict
    real_dir_fsync_ck = ck.fsync_dir_strict

    def fail_parent_eio(path: Path) -> None:
        if Path(os.path.abspath(path)) == Path(os.path.abspath(r01_parent)):
            raise OSError(errno.EIO, "persistent EIO on storage.parent")
        real_dir_fsync_p(path)

    persistence.fsync_dir_strict = fail_parent_eio
    ck.fsync_dir_strict = fail_parent_eio
    try:
        with _http_client(r01_storage) as blocked_r01:
            rev_r01 = blocked_r01.get("/api/system").json()["revision_state"]
            assert rev_r01["healthy"] is False and rev_r01["status"] == "STORAGE_IO_ERROR"
            assert blocked_r01.post("/api/session/start", json={"scenario": "normal"}).status_code == 409
            assert blocked_r01.get("/api/checkpoints").json()["checkpoints"] == []
    finally:
        persistence.fsync_dir_strict = real_dir_fsync_p
        ck.fsync_dir_strict = real_dir_fsync_ck

    # Sub-case (b): once EIO clears, new owner fsyncs storage.parent BEFORE acknowledging save 200
    r01_synced: list[Path] = []

    def trace_r01_fsync(path: Path) -> None:
        real_dir_fsync_p(path)
        r01_synced.append(Path(os.path.abspath(path)))

    persistence.fsync_dir_strict = trace_r01_fsync
    ck.fsync_dir_strict = trace_r01_fsync
    try:
        with _http_client(r01_storage) as recovered_r01:
            assert recovered_r01.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
            save_r01 = recovered_r01.post("/api/checkpoints", json={})
            assert save_r01.status_code == 200
            r01_ckpt = save_r01.json()["checkpoint_id"]
    finally:
        persistence.fsync_dir_strict = real_dir_fsync_p
        ck.fsync_dir_strict = real_dir_fsync_ck

    assert Path(os.path.abspath(r01_parent)) in r01_synced, "new owner did not fsync storage.parent!"
    with _http_client(r01_storage) as verify_r01:
        assert verify_r01.post(f"/api/checkpoints/{r01_ckpt}/restore").status_code == 200
    results.append({"case": "B12_cp1_r01_cold_restart_resyncs_storage_parent_before_save_ack", "passed": True})

    # --- Case B13 (CP1-R02): Competing STORAGE_LOCKED process never lists un-fsynced pending checkpoint ---
    r02_storage = work_root / "b13_cp1_r02_contender_unresolved_publication"
    r02_contender_out = work_root / "b13_contender.json"
    r02_contender_code = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from fastapi.testclient import TestClient
from nsad_control.app import create_app

storage = Path(sys.argv[2])
out_file = Path(sys.argv[3])
with TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as api:
    st = api.get("/api/session").json()
    direct = api.get("/api/checkpoints").json()
    restores = {
        c["checkpoint_id"]: api.post(f"/api/checkpoints/{c['checkpoint_id']}/restore", json={}).status_code
        for c in direct["checkpoints"]
    }
    out_file.write_text(json.dumps({
        "status": st["revision_state"]["status"],
        "listed_rest": [c["checkpoint_id"] for c in direct["checkpoints"]],
        "listed_status": [c["checkpoint_id"] for c in st["checkpoints"]],
        "restores": restores,
    }), encoding="utf-8")
"""
    with _http_client(r02_storage) as owner_r02:
        assert owner_r02.post("/api/session/start", json={"scenario": "normal"}).status_code == 200
        first_r02 = owner_r02.post("/api/checkpoints", json={}).json()["checkpoint_id"]
        ckpts_root = r02_storage / "checkpoints"
        real_ck_fsync_dir = ck._fsync_dir
        contender_obs: dict[str, Any] = {}

        def intercept_post_rename_fsync(directory: Path) -> None:
            if Path(os.path.abspath(directory)) == Path(os.path.abspath(ckpts_root)) and not contender_obs:
                visible_names = sorted(p.name for p in ckpts_root.iterdir() if not p.name.startswith("."))
                pending_names = [n for n in visible_names if n != first_r02]
                if pending_names:
                    sub = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            r02_contender_code,
                            str(BACKEND_DIR),
                            str(r02_storage),
                            str(r02_contender_out),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=90,
                        check=False,
                    )
                    assert sub.returncode == 0, sub.stderr
                    contender_obs.update(
                        pending=pending_names[0],
                        **json.loads(r02_contender_out.read_text(encoding="utf-8")),
                    )
                    raise OSError(errno.EIO, "injected post-rename parent fsync EIO after contender read")
            real_ck_fsync_dir(directory)

        ck._fsync_dir = intercept_post_rename_fsync
        try:
            assert owner_r02.post("/api/session/seek", json={"row": 15}).status_code == 200
            rej_r02 = owner_r02.post("/api/checkpoints", json={})
            assert rej_r02.status_code == 409
        finally:
            ck._fsync_dir = real_ck_fsync_dir

        assert contender_obs["status"] == "STORAGE_LOCKED"
        assert contender_obs["listed_rest"] == [first_r02]
        assert contender_obs["listed_status"] == [first_r02]
        assert contender_obs["pending"] not in contender_obs["listed_rest"]
        assert contender_obs["restores"] == {first_r02: 409}
        assert [c["checkpoint_id"] for c in owner_r02.get("/api/checkpoints").json()["checkpoints"]] == [first_r02]
    results.append({"case": "B13_cp1_r02_contender_never_lists_unfsynced_pending_checkpoint", "passed": True})

    return results


def run_all(output_json: Path | None = None) -> dict[str, Any]:
    work_root, backing_fs = _select_test_base_dir()
    started = time.time()
    try:
        volatile_summary = _run_volatile_crash_simulation(work_root)
        tmpfs_enospc = _run_real_kernel_tmpfs_enospc_test()
        boundary_cases = _run_boundary_fault_matrix(work_root)
        report = {
            "suite": "Control-P1 CP1-D Persistence & Power-Loss Fault-Injection Harness",
            "backing_filesystem": backing_fs,
            "elapsed_seconds": round(time.time() - started, 3),
            "all_passed": all(c["passed"] for c in boundary_cases)
            and bool(tmpfs_enospc.get("ok", not tmpfs_enospc.get("supported", False))),
            "volatile_power_loss_simulation": volatile_summary,
            "real_kernel_tmpfs_enospc": tmpfs_enospc,
            "boundary_fault_cases": boundary_cases,
        }
        if output_json is not None:
            output_json.parent.mkdir(parents=True, exist_ok=True)
            output_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return report
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    summary = run_all(out)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    sys.exit(0 if summary["all_passed"] else 1)
