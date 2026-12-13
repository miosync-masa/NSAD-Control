#!/usr/bin/env python3
"""CP3-S2-A02 Independent Probe: Durability, Ownership & Fault Injection (Real ext4 + Kernel tmpfs).

Independently tests on real ext4 (and real Linux kernel mount-namespace tmpfs ENOSPC via unshare -Ur -m):
1. Commit syscall & boundary fault matrix: short write, EIO, mock ENOSPC, and real child SIGKILL
   (explicitly NOT treated as physical power-loss proof) before/after segment write & fsync,
   segment parent dir fsync, HEAD.next write & fsync, os.replace("HEAD.next", "HEAD"), HEAD parent
   dir fsync (PERSISTENCE_INDETERMINATE), SQLite index.add, ownership recheck, and internal publish.
2. Real kernel capacity-bounded tmpfs ENOSPC during ongoing segment commits (errno 28, zero mocks):
   verifies prior committed HEAD stays intact and next owner recovers cleanly to prior HEAD.
3. Failure Isolation (I-13 / I-15) across pre-HEAD abort during History.create -> first commit
   (tested BOTH via real kernel tmpfs ENOSPC AND via real ext4 SIGKILL/EIO): verifies whether a
   previously committed manual checkpoint C1 remains listed and restorable after reboot (`CP3-S2-F03`).
4. os.fork() child ownership isolation + contender process STORAGE_LOCKED zero-mutation check
   comparing full tree snapshot (content sha256, file set, permissions, mtime_ns, inode).
5. Active path replacements (storage root, session dir, generation dir, child segment file, symlink
   alias), zero writes after stop latch, and zero mutation when revision trust is lost
   (MISSING / CORRUPTED / ROLLED_BACK).
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from nsad_control import history, replay
from nsad_control.app import create_app
from nsad_control.checkpoints import ensure_seal_key
from nsad_control.history import History
from nsad_control.persistence import PersistenceIndeterminateError, RevisionStateError, StorageLease
from nsad_control.runner import Runner
from nsad_control.session import RevisionCounter

BASE_URL = "http://127.0.0.1:8765"
LOCAL_CLIENT = ("127.0.0.1", 50000)
META = {"session": "s2-a02", "rev": 0, "epoch": 0, "stream": "st", "reference": "rf"}


def snapshot_tree(root: Path) -> list[dict[str, Any]]:
    """Capture full tree state: relative path, kind, mode, size, mtime_ns, ino, and content/target sha256."""
    if not root.exists():
        return []
    entries: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        dp = Path(dirpath)
        for name in [".", *dirnames, *filenames]:
            target = dp if name == "." else (dp / name)
            if name != "." and target.is_dir() and not target.is_symlink():
                continue
            rel = "." if target == root else str(target.relative_to(root))
            st = os.lstat(target)
            mode = stat.S_IFMT(st.st_mode)
            item: dict[str, Any] = {
                "path": rel,
                "mode_oct": oct(st.st_mode),
                "size": st.st_size if mode == stat.S_IFREG else 0,
                "mtime_ns": st.st_mtime_ns,
                "ino": st.st_ino,
            }
            if mode == stat.S_IFREG:
                item["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
            elif mode == stat.S_IFLNK:
                item["link_target"] = os.readlink(target)
            entries.append(item)
    entries.sort(key=lambda x: x["path"])
    return entries


def _prepare_mini_catalog(work: Path) -> Path:
    cat = work / "cat"
    cat.mkdir(parents=True, exist_ok=True)
    csv_p = work / "s.csv"
    lines = ["source_id,timestamp,p,f,tag,tag_available_at"]
    for i in range(620):
        t = i * 10
        tag = "load_a" if (i // 50) % 2 == 0 else "load_b"
        lines.append(f"r{i},{t},{10.0 + (i % 7) * 0.5},{i * 3.0},{tag},{t}")
    csv_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    spec_p = work / "spec.json"
    spec_p.write_text(
        json.dumps(
            {
                "schema": "local-replay-v1",
                "id": "replay-a02",
                "dataset": "a02",
                "version": "1",
                "origin": "audit",
                "data_origin": "synthetic",
                "equipment_id": "eq-a02",
                "stream_id": "eq-a02/s1",
                "time_origin": "s",
                "csv_sha256": hashlib.sha256(csv_p.read_bytes()).hexdigest(),
                "sampling_interval": 10,
                "rate_time_unit": 10,
                "reference": [0, 5000],
                "evaluation": [5000, 6200],
                "features": [
                    {"name": "p", "kind": "instantaneous", "unit": "kPa", "engine_unit": "kPa"},
                    {"name": "f", "kind": "counter", "unit": "L", "engine_unit": "L/10s"},
                ],
                "tag_source": "cmd",
            }
        ),
        encoding="utf-8",
    )
    replay.prepare(spec_p, csv_p, cat)
    return cat


def _seed_history(root: Path) -> History:
    RevisionCounter(root).next()
    key, _ = ensure_seal_key(root)
    (root / "sessions/s2-a02").mkdir(parents=True, exist_ok=True)
    h = History.create(root, "s2-a02", key)
    h.records.append({"kind": "lost", "row": 0, "seq": 0, "events": []})
    h.commit(META)
    return h


def _commit_second_row(h: History) -> None:
    h.records.append({"kind": "end", "row": 1, "seq": 1, "events": [{"type": "decision"}]})
    h.commit(META)


def _run_kernel_tmpfs_subtest(catalog: Path, mode: str) -> dict[str, Any]:
    """Execute real kernel capacity-bounded tmpfs ENOSPC inside unprivileged mount namespace."""
    child_code = """
import errno, json, os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from nsad_control.app import create_app
from nsad_control.history import History

cat = Path(sys.argv[1])
mnt = Path(sys.argv[2])
mode = sys.argv[3]
os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
st = mnt / "storage"
filler = mnt / "filler.bin"
BASE = "http://127.0.0.1:8765"
CLIENT = ("127.0.0.1", 50000)

if mode == "mid_stream":
    app = create_app(st)
    with TestClient(app, base_url=BASE, client=CLIENT) as c:
        c.post("/api/session/start", json={"scenario": "replay-a02"}).raise_for_status()
        c.post("/api/session/seek", json={"row": 32}).raise_for_status()
        sid = app.state.runner.session.session_id
        gen = app.state.runner.session.history.parts[-1]
        # Exhaust nearly all remaining space on tmpfs so writing 2.jsonl hits kernel ENOSPC (28)!
        free_b = os.statvfs(mnt).f_bavail * os.statvfs(mnt).f_frsize
        filler.write_bytes(b"X" * max(0, free_b - 4096))
        r_fail = c.post("/api/session/seek", json={"row": 96})
        pub_head = c.get("/api/session").json()["session"]["head"]
        rev_status = c.get("/api/session").json()["revision_state"]["status"]
    filler.unlink(missing_ok=True)
    rec = History.recover(st, sid, gen)
    rec_head = rec.frontier["head"]
    rec.index.db.close()
    print(json.dumps({
        "fail_http": r_fail.status_code,
        "published_head_unchanged_at_32": pub_head == 32,
        "latched_status": rev_status,
        "recovered_canonical_head": rec_head,
        "pass": r_fail.status_code == 409 and pub_head == 32 and rec_head == 32,
    }))
elif mode == "pre_head_isolation":
    app = create_app(st)
    with TestClient(app, base_url=BASE, client=CLIENT) as c:
        c.post("/api/session/start", json={"scenario": "replay-a02"}).raise_for_status()
        c.post("/api/session/seek", json={"row": 32}).raise_for_status()
        c1 = c.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
        # Leave 0 free data blocks so mkdir history-<uuid> succeeds in tmpfs inode metadata,
        # while writing 0.jsonl fails with genuine kernel ENOSPC (errno 28) before HEAD exists!
        chunks = []
        try:
            with filler.open("wb") as f:
                while True:
                    f.write(b"Z" * 4096)
                    f.flush()
        except OSError as exc:
            assert exc.errno == errno.ENOSPC
        r_bwd = c.post("/api/session/seek", json={"row": 10})
        bwd_status = r_bwd.status_code
        bwd_detail = r_bwd.json().get("detail", "")
    # Disk space is now completely freed and a new backend process boots!
    filler.unlink(missing_ok=True)
    orphan_no_head = [
        p.name for p in (st / "sessions").glob("*/history-*") if not (p / "HEAD").is_file()
    ]
    app2 = create_app(st)
    with TestClient(app2, base_url=BASE, client=CLIENT) as c2:
        rev_state = c2.get("/api/session").json()["revision_state"]
        listed = [x["checkpoint_id"] for x in c2.get("/api/checkpoints").json()["checkpoints"]]
        r_restore = c2.post(f"/api/checkpoints/{c1}/restore")
    print(json.dumps({
        "prior_committed_checkpoint": c1,
        "enospc_seek_http": bwd_status,
        "enospc_detail": bwd_detail,
        "orphan_history_dirs_without_head": orphan_no_head,
        "reboot_revision_state": rev_state,
        "reboot_listed_checkpoints": listed,
        "reboot_restore_c1_http": r_restore.status_code,
        "pass": (c1 in listed and r_restore.status_code == 200 and rev_state["healthy"] is True),
    }))
"""
    import shlex

    quoted_py = shlex.quote(sys.executable)
    quoted_code = shlex.quote(child_code)
    quoted_cat = shlex.quote(str(catalog))
    shell_cmd = (
        "MNT=$(mktemp -d) && "
        'mount -t tmpfs -o size=32M tmpfs "$MNT" && '
        f'PYTHONPATH=backend {quoted_py} -c {quoted_code} {quoted_cat} "$MNT" {mode}; '
        'RC=$?; umount "$MNT" 2>/dev/null || true; rmdir "$MNT" 2>/dev/null || true; exit $RC'
    )
    proc = subprocess.run(
        ["unshare", "-Ur", "-m", "sh", "-c", shell_cmd],
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_a02(work_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    fs_stat = subprocess.run(
        ["stat", "-f", "-c", "%T", str(work_dir)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    cat = _prepare_mini_catalog(work_dir)
    cases: dict[str, dict[str, Any]] = {}

    try:
        # ------------------------------------------------------------------
        # 1. Syscall & boundary fault-injection matrix on real ext4
        #    (short write, 4 fsync cuts, SQLite failure, 7 boundaries x {EIO, ENOSPC, SIGKILL})
        # ------------------------------------------------------------------
        boundary_results: list[dict[str, Any]] = []
        orig_boundary = history.boundary
        cuts = ("segment", "rename", "committed", "indexed", "rechecked", "before_publish", "published")
        for point in cuts:
            for err_kind in ("EIO", "ENOSPC", "SIGKILL"):
                croot = work_dir / f"cut_{point}_{err_kind}"
                h = _seed_history(croot)
                expected_head_on_disk = 1 if point == "segment" else 2
                indeterminate_raised = False
                if err_kind == "SIGKILL":
                    pid = os.fork()
                    if pid == 0:
                        try:
                            def _kill_cut(where: str, target: str = point) -> None:
                                if where == target:
                                    os.kill(os.getpid(), signal.SIGKILL)
                            history.boundary = _kill_cut
                            _commit_second_row(h)
                        finally:
                            os._exit(9)
                    _, wstatus = os.waitpid(pid, 0)
                    killed_ok = os.waitstatus_to_exitcode(wstatus) == -signal.SIGKILL
                else:
                    code = errno.EIO if err_kind == "EIO" else errno.ENOSPC

                    def _err_cut(where: str, target: str = point, c: int = code) -> None:
                        if where == target:
                            raise OSError(c, f"injected {target}")

                    history.boundary = _err_cut
                    try:
                        _commit_second_row(h)
                        killed_ok = False
                    except PersistenceIndeterminateError:
                        indeterminate_raised = True
                        killed_ok = point == "rename"
                    except RevisionStateError:
                        killed_ok = point != "rename"
                    finally:
                        history.boundary = orig_boundary

                rec = History.recover(croot, "s2-a02", h.parts[-1])
                disk_head = rec.frontier["head"]
                seq_list = [r["seq"] for r in rec.records.snapshot()]
                rec.index.db.close()
                h.index.db.close()
                ok = (
                    killed_ok
                    and disk_head == expected_head_on_disk
                    and seq_list == list(range(expected_head_on_disk))
                    and (indeterminate_raised if (point == "rename" and err_kind != "SIGKILL") else True)
                )
                boundary_results.append(
                    {
                        "point": point,
                        "fault": err_kind,
                        "disk_head": disk_head,
                        "expected_disk_head": expected_head_on_disk,
                        "indeterminate_latched": indeterminate_raised,
                        "pass": ok,
                    }
                )

        # Short write & individual fsync ordinal faults (1=seg_file, 2=seg_dir, 3=head_file, 4=head_dir) + SQLite error
        io_subcases: dict[str, bool] = {}
        for mode in ("short_write", "fsync_1_seg", "fsync_2_segdir", "fsync_3_headnext", "fsync_4_headdir", "sqlite"):
            iroot = work_dir / f"io_{mode}"
            h = _seed_history(iroot)
            real_fsync = os.fsync
            real_write = os.write
            real_add = h.index.add
            fcalls = 0

            def _wrapped_fsync(fd: int, m: str = mode, _orig_fsync: Any = real_fsync) -> None:
                nonlocal fcalls
                fcalls += 1
                target_n = {
                    "fsync_1_seg": 1,
                    "fsync_2_segdir": 2,
                    "fsync_3_headnext": 3,
                    "fsync_4_headdir": 4,
                }.get(m)
                if fcalls == target_n:
                    raise OSError(errno.EIO, f"injected {m}")
                _orig_fsync(fd)

            try:
                os.fsync = _wrapped_fsync  # type: ignore[assignment]
                if mode == "short_write":
                    os.write = lambda fd, data: max(0, len(data) - 5)  # type: ignore[assignment]
                elif mode == "sqlite":
                    h.index.add = lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError("sqlite full"))  # type: ignore[method-assign]
                caught_expected = False
                try:
                    _commit_second_row(h)
                except PersistenceIndeterminateError:
                    caught_expected = mode == "fsync_4_headdir"
                except RevisionStateError:
                    caught_expected = mode != "fsync_4_headdir"
            finally:
                os.fsync = real_fsync  # type: ignore[assignment]
                os.write = real_write  # type: ignore[assignment]
                h.index.add = real_add  # type: ignore[method-assign]

            rec = History.recover(iroot, "s2-a02", h.parts[-1])
            exp_h = 2 if mode in ("fsync_4_headdir", "sqlite") else 1
            io_subcases[mode] = caught_expected and h.failed and rec.frontier["head"] == exp_h
            rec.index.db.close()
            h.index.db.close()

        cases["a02_01_commit_boundaries_and_syscall_faults"] = {
            "pass": all(x["pass"] for x in boundary_results) and all(io_subcases.values()),
            "backing_filesystem": fs_stat,
            "boundary_cases_total": len(boundary_results),
            "boundary_cases_passed": sum(1 for x in boundary_results if x["pass"]),
            "io_subcases": io_subcases,
            "sigkill_not_claimed_as_physical_power_loss_proof": True,
        }

        # ------------------------------------------------------------------
        # 2. Real Linux kernel capacity-bounded tmpfs ENOSPC (mid-stream commit)
        # ------------------------------------------------------------------
        tmpfs_mid = _run_kernel_tmpfs_subtest(cat, "mid_stream")
        cases["a02_02_real_kernel_tmpfs_enospc_mid_stream"] = tmpfs_mid

        # ------------------------------------------------------------------
        # 3. Pre-HEAD abort Failure Isolation (I-13 / I-15) on real kernel tmpfs ENOSPC & real ext4 [CP3-S2-F03]
        # ------------------------------------------------------------------
        tmpfs_pre_head = _run_kernel_tmpfs_subtest(cat, "pre_head_isolation")

        # Also reproduce on real ext4 via EIO on first 0.jsonl write during backward seek after saving C1!
        st_ext4_f03 = work_dir / "st_ext4_pre_head"
        old_cat = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
        os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
        try:
            app_f03 = create_app(st_ext4_f03)
            with TestClient(app_f03, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
                c.post("/api/session/start", json={"scenario": "replay-a02"}).raise_for_status()
                c.post("/api/session/seek", json={"row": 32}).raise_for_status()
                c1_ext4 = c.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
                real_write_fn = History._write

                def _fail_0jsonl(self_h: History, fd: int, name: str, data: bytes) -> None:
                    if name == "0.jsonl":
                        raise OSError(errno.EIO, "injected EIO on initial 0.jsonl before HEAD")
                    real_write_fn(self_h, fd, name, data)

                History._write = _fail_0jsonl  # type: ignore[method-assign]
                try:
                    r_bwd_ext4 = c.post("/api/session/seek", json={"row": 10})
                finally:
                    History._write = real_write_fn  # type: ignore[method-assign]

            app_f03_reboot = create_app(st_ext4_f03)
            with TestClient(app_f03_reboot, base_url=BASE_URL, client=LOCAL_CLIENT) as c2:
                ext4_rev_state = c2.get("/api/session").json()["revision_state"]
                ext4_listed = [x["checkpoint_id"] for x in c2.get("/api/checkpoints").json()["checkpoints"]]
                ext4_rest_r = c2.post(f"/api/checkpoints/{c1_ext4}/restore")
        finally:
            if old_cat is None:
                os.environ.pop("NSAD_CONTROL_REPLAY_CATALOG", None)
            else:
                os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = old_cat

        ext4_f03_pass = (
            c1_ext4 in ext4_listed
            and ext4_rest_r.status_code == 200
            and ext4_rev_state["healthy"] is True
        )
        cases["a02_03_pre_head_abort_prior_checkpoint_isolation"] = {
            "pass": bool(tmpfs_pre_head["pass"]) and ext4_f03_pass,
            "finding_id": "CP3-S2-F03",
            "real_kernel_tmpfs_enospc": tmpfs_pre_head,
            "real_ext4_pre_head_eio": {
                "prior_committed_checkpoint": c1_ext4,
                "failed_backward_seek_http": r_bwd_ext4.status_code,
                "reboot_revision_state": ext4_rev_state,
                "reboot_listed_checkpoints": ext4_listed,
                "reboot_restore_c1_http": ext4_rest_r.status_code,
                "pass": ext4_f03_pass,
            },
        }

        # ------------------------------------------------------------------
        # 4. Fork child ownership isolation + STORAGE_LOCKED contender full-tree zero-diff
        # ------------------------------------------------------------------
        st_fork = work_dir / "st_fork"
        h_fork = _seed_history(st_fork)
        owner_lease = StorageLease.acquire_owner(st_fork)
        try:
            snap_before_contend = snapshot_tree(st_fork)
            # Fork child must NOT inherit active write lease and must fail closed without mutating disk!
            pid = os.fork()
            if pid == 0:
                try:
                    _commit_second_row(h_fork)
                    os._exit(2)
                except RevisionStateError:
                    os._exit(0)
                except BaseException:
                    os._exit(3)
            _, st_child = os.waitpid(pid, 0)
            fork_child_blocked = os.waitstatus_to_exitcode(st_child) == 0

            # Separate contender Runner on the same real ext4 directory must enter STORAGE_LOCKED with 0 tree diff!
            contender = Runner(st_fork)
            try:
                contender_status = contender.status()["revision_state"]["status"]
            finally:
                contender.close()
            snap_after_contend = snapshot_tree(st_fork)
            zero_contender_diff = snap_before_contend == snap_after_contend
        finally:
            owner_lease.release()
            h_fork.index.db.close()

        cases["a02_04_fork_isolation_and_contender_zero_tree_diff"] = {
            "pass": fork_child_blocked and contender_status == "STORAGE_LOCKED" and zero_contender_diff,
            "fork_child_write_blocked": fork_child_blocked,
            "contender_revision_status": contender_status,
            "zero_tree_diff_content_mode_mtime_inode": zero_contender_diff,
        }

        # ------------------------------------------------------------------
        # 5. Path replacement (root / session / generation / child file), post-stop zero writes,
        #    and untrusted revision.json (MISSING / CORRUPTED / ROLLED_BACK) zero tree diff
        # ------------------------------------------------------------------
        replace_checks: dict[str, bool] = {}
        for target_kind in ("storage_root", "session_dir", "generation_dir", "child_segment_symlink"):
            rroot = work_dir / f"rep_{target_kind}"
            h_rep = _seed_history(rroot)
            gen_dir = rroot.joinpath(*h_rep.parts)
            moved = work_dir / f"rep_{target_kind}_moved"

            if target_kind == "child_segment_symlink":
                # Pre-plant symlink at 1.jsonl -> O_NOFOLLOW | O_EXCL must refuse without touching symlink target!
                outside = work_dir / "outside_victim.txt"
                outside.write_bytes(b"UNTOUCHED")
                (gen_dir / "1.jsonl").symlink_to(outside)
                refused = False
                try:
                    _commit_second_row(h_rep)
                except RevisionStateError:
                    refused = True
                snap_halted = snapshot_tree(rroot)
                second_refused = False
                try:
                    _commit_second_row(h_rep)
                except RevisionStateError:
                    second_refused = True
                replace_checks[target_kind] = (
                    refused
                    and second_refused
                    and outside.read_bytes() == b"UNTOUCHED"
                    and snapshot_tree(rroot) == snap_halted
                )
            else:
                victim = (
                    rroot
                    if target_kind == "storage_root"
                    else (rroot / "sessions/s2-a02" if target_kind == "session_dir" else gen_dir)
                )

                def _swap_cut(where: str, v: Path = victim, m: Path = moved) -> None:
                    if where == "segment":
                        v.rename(m)
                        v.mkdir(mode=0o700)

                history.boundary = _swap_cut
                refused = False
                try:
                    _commit_second_row(h_rep)
                except RevisionStateError:
                    refused = True
                finally:
                    history.boundary = orig_boundary

                replacement_empty = list(victim.iterdir()) == []
                moved_snap = snapshot_tree(moved)
                # Post-stop write attempt must be strictly forbidden with zero diff on both trees!
                post_stop_refused = False
                try:
                    _commit_second_row(h_rep)
                except RevisionStateError:
                    post_stop_refused = True
                replace_checks[target_kind] = (
                    refused
                    and post_stop_refused
                    and replacement_empty
                    and snapshot_tree(moved) == moved_snap
                    and list(victim.iterdir()) == []
                )
            h_rep.index.db.close()

        # Untrusted revision.json (MISSING, CORRUPTED, ROLLED_BACK) -> zero mutation on storage tree!
        untrusted_checks: dict[str, bool] = {}
        old_cat2 = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
        os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
        try:
            st_rev = work_dir / "st_rev_trust"
            app_rev = create_app(st_rev)
            with TestClient(app_rev, base_url=BASE_URL, client=LOCAL_CLIENT) as c:
                c.post("/api/session/start", json={"scenario": "replay-a02"}).raise_for_status()
                c.post("/api/session/seek", json={"row": 32}).raise_for_status()
                ckpt_rev = c.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
                c.post("/api/session/seek", json={"row": 10}).raise_for_status()  # issues rev 1

            rev_path = st_rev / "state" / "revision.json"
            for mode_name, raw_content in (
                ("MISSING", None),
                ("CORRUPTED", "{broken_json"),
                ("ROLLED_BACK", json.dumps({"last_rev": 0})),
            ):
                if raw_content is None:
                    rev_path.unlink(missing_ok=True)
                else:
                    rev_path.write_text(raw_content, encoding="utf-8")
                before_snap = snapshot_tree(st_rev)
                app_bad = create_app(st_rev)
                with TestClient(app_bad, base_url=BASE_URL, client=LOCAL_CLIENT) as cb:
                    r_st = cb.get("/api/session").json()["revision_state"]
                    r1 = cb.post("/api/session/start", json={"scenario": "replay-a02"})
                    r2 = cb.post(f"/api/checkpoints/{ckpt_rev}/restore")
                after_snap = snapshot_tree(st_rev)
                untrusted_checks[mode_name] = (
                    r_st["healthy"] is False
                    and r_st["status"] == mode_name
                    and r1.status_code == 409
                    and r2.status_code == 409
                    and before_snap == after_snap
                )
        finally:
            if old_cat2 is None:
                os.environ.pop("NSAD_CONTROL_REPLAY_CATALOG", None)
            else:
                os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = old_cat2

        cases["a02_05_path_replacement_post_stop_and_untrusted_revision_zero_writes"] = {
            "pass": all(replace_checks.values()) and all(untrusted_checks.values()),
            "path_replacements": replace_checks,
            "untrusted_revision_zero_diff": untrusted_checks,
        }
    finally:
        history.boundary = orig_boundary
        shutil.rmtree(work_dir, ignore_errors=True)

    all_passed = all(c["pass"] for c in cases.values())
    failed_cases = [k for k, v in cases.items() if not v["pass"]]
    return {
        "area": "CP3-S2-A02",
        "backing_filesystem": fs_stat,
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all_passed,
        "cases_total": len(cases),
        "cases_passed": sum(1 for c in cases.values() if c["pass"]),
        "failed_cases": failed_cases,
        "cases": cases,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_a02(args.work_dir.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "CP3-S2-A02",
                "backing_filesystem": report["backing_filesystem"],
                "all_passed": report["all_passed"],
                "failed_cases": report["failed_cases"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
