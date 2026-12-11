#!/usr/bin/env python3
"""Control-P1 (CP1-B & CP1-D) Inter-Process Storage Mutual Exclusion Verification Harness.

All concurrency checks execute using independent OS processes (``subprocess``),
verifying invariants I-9, I-11, I-14 and I-15:
  1. Simultaneous 2-process boot on fresh and populated storage roots
  2. Zero storage diff (including directory mtime_ns, inodes, modes, bytes) for
     rejected STORAGE_LOCKED contender processes AND MVP stop-mode roots
  3. 3-process contention during startup maintenance (damaged seal key + stale staging)
  4. Multi-process contention during rapid revision issuance
  5. Multi-process contention during checkpoint save & restore
  6. SIGKILL of lock owner + immediate ownership takeover, restore & stale-rev 409
  7. Contention during ownership handoff across POST /api/system/restart (os.execv)
  8. Symlink & relative alias path locking, broken symlink refusal, and runtime
     detection of external storage directory replacement (OWNERSHIP_LOST)
"""
from __future__ import annotations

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
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

ALL_9_MUTATING_POSTS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("/api/session/start", {"scenario": "normal"}),
    ("/api/session/play", {"speed": 8}),
    ("/api/session/pause", {}),
    ("/api/session/speed", {"speed": 4}),
    ("/api/session/seek", {"row": 10}),
    ("/api/session/comm-loss", {"active": True}),
    ("/api/checkpoints", {}),
    ("/api/checkpoints/nonexistent/restore", {}),
    ("/api/system/restart", {}),
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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


def _wait_ready(base_url: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            code, body = _http_json(base_url, "/api/health", timeout=2.0)
            if code == 200:
                return body
        except Exception:
            time.sleep(0.04)
    raise TimeoutError(f"backend at {base_url} did not become ready within {timeout}s")


def _spawn_server(
    storage_arg: str | Path,
    port: int | None = None,
    *,
    allow_restart: bool = True,
) -> tuple[subprocess.Popen, str]:
    chosen_port = _free_port() if port is None else port
    env = {
        **os.environ,
        "NSAD_CONTROL_STORAGE": str(storage_arg),
        "NSAD_CONTROL_ALLOW_RESTART": "1" if allow_restart else "0",
        "PYTHONPATH": str(BACKEND_DIR),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "nsad_control", "--host", "127.0.0.1", "--port", str(chosen_port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc, f"http://127.0.0.1:{chosen_port}"


def _stop_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _full_tree_snapshot(root: Path) -> dict[str, dict[str, Any]]:
    """Bit-and-metadata snapshot including directory mtime_ns, inode, mode, size and SHA-256."""
    if not root.exists() and not root.is_symlink():
        return {}
    snap: dict[str, dict[str, Any]] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        files.sort()
        cur_path = Path(current)
        rel_dir = "." if cur_path == root else str(cur_path.relative_to(root))
        st = os.lstat(cur_path)
        snap[rel_dir] = {
            "kind": "dir",
            "ino": st.st_ino,
            "mode": st.st_mode,
            "mtime_ns": st.st_mtime_ns,
        }
        for name in files:
            fp = cur_path / name
            fst = os.lstat(fp)
            rel_file = str(fp.relative_to(root))
            entry: dict[str, Any] = {
                "kind": "symlink" if os.path.islink(fp) else "file",
                "ino": fst.st_ino,
                "mode": fst.st_mode,
                "size": fst.st_size,
                "mtime_ns": fst.st_mtime_ns,
            }
            if entry["kind"] == "file":
                entry["sha256"] = hashlib.sha256(fp.read_bytes()).hexdigest()
            snap[rel_file] = entry
    return snap


def _select_test_base_dir() -> tuple[Path, str]:
    ext4_probe = Path("/overlay/var-lib-disk-mounts")
    if ext4_probe.is_dir() and os.access(ext4_probe, os.W_OK | os.X_OK):
        root = Path(tempfile.mkdtemp(prefix="nsad_cp1_conc_", dir=str(ext4_probe)))
        return root, "ext4(/overlay/var-lib-disk-mounts)"
    root = Path(tempfile.mkdtemp(prefix="nsad_cp1_conc_"))
    return root, "default_tmp"


def run_all(output_json: Path | None = None) -> dict[str, Any]:
    work_root, backing_fs = _select_test_base_dir()
    started = time.time()
    cases: list[dict[str, Any]] = []
    try:
        # ------------------------------------------------------------------
        # C1: Simultaneous 2-process boot on a fresh non-existent storage root
        # ------------------------------------------------------------------
        st1 = work_root / "c1_fresh_dual_boot" / "var"
        p1, b1 = _spawn_server(st1)
        p2, b2 = _spawn_server(st1)
        try:
            _wait_ready(b1)
            _wait_ready(b2)
            s1 = _http_json(b1, "/api/system")[1]
            s2 = _http_json(b2, "/api/system")[1]
            owners = [(b1, s1), (b2, s2)]
            healthy = [(b, s) for b, s in owners if s["revision_state"]["healthy"]]
            locked = [(b, s) for b, s in owners if not s["revision_state"]["healthy"]]
            assert len(healthy) == 1 and len(locked) == 1, f"Expected 1 owner and 1 locked: {s1} vs {s2}"
            winner_base, winner_sys = healthy[0]
            loser_base, loser_sys = locked[0]
            assert winner_sys["storage_state"]["owned"] is True
            assert loser_sys["revision_state"]["status"] == "STORAGE_LOCKED"
            assert loser_sys["storage_state"]["owned"] is False
            for ep, body in ALL_9_MUTATING_POSTS:
                code, _ = _http_json(loser_base, ep, body)
                assert code == 409, f"Loser process accepted {ep} with {code}"
            assert _http_json(winner_base, "/api/session/start", {"scenario": "normal"})[0] == 200
        finally:
            _stop_proc(p2)
            _stop_proc(p1)
        cases.append({"case": "C1_simultaneous_2_process_boot_fresh_storage", "passed": True})

        # ------------------------------------------------------------------
        # C2: Zero storage diff for rejected STORAGE_LOCKED process AND MVP stop mode
        # ------------------------------------------------------------------
        st2 = work_root / "c2_zero_diff_locked_and_stop" / "var"
        p_owner, b_owner = _spawn_server(st2)
        try:
            _wait_ready(b_owner)
            assert _http_json(b_owner, "/api/session/start", {"scenario": "normal"})[0] == 200
            assert _http_json(b_owner, "/api/session/seek", {"row": 35})[0] == 200
            ckpt_code, ckpt_manifest = _http_json(b_owner, "/api/checkpoints", {})
            assert ckpt_code == 200

            # Owner is idle & paused: snapshot storage BEFORE starting contender process
            snap_before_contender = _full_tree_snapshot(st2)
            p_loser, b_loser = _spawn_server(st2)
            try:
                _wait_ready(b_loser)
                sys_loser = _http_json(b_loser, "/api/system")[1]
                assert sys_loser["revision_state"]["status"] == "STORAGE_LOCKED"
                for ep, body in (
                    *ALL_9_MUTATING_POSTS,
                    (f"/api/checkpoints/{ckpt_manifest['checkpoint_id']}/restore", {}),
                ):
                    assert _http_json(b_loser, ep, body)[0] == 409
            finally:
                _stop_proc(p_loser)
            snap_after_contender = _full_tree_snapshot(st2)
            assert snap_after_contender == snap_before_contender, (
                "Rejected STORAGE_LOCKED process mutated the storage tree!"
            )
        finally:
            _stop_proc(p_owner)

        # Also verify MVP stop mode (missing revision.json + 16B damaged key + stale staging) has 0 diff
        (st2 / "state" / "revision.json").unlink()
        key_file = st2 / "state" / "checkpoint-seal.key"
        key_file.write_bytes(key_file.read_bytes()[:16])
        stale_dir = st2 / "checkpoints" / ".normal-r000010-x.staging-112233445566"
        stale_dir.mkdir()
        (stale_dir / "manifest.json").write_text("{}", encoding="utf-8")
        snap_before_stop = _full_tree_snapshot(st2)
        p_stop, b_stop = _spawn_server(st2)
        try:
            _wait_ready(b_stop)
            sys_stop = _http_json(b_stop, "/api/system")[1]
            assert sys_stop["revision_state"]["status"] == "MISSING"
            for ep, body in ALL_9_MUTATING_POSTS:
                assert _http_json(b_stop, ep, body)[0] == 409
        finally:
            _stop_proc(p_stop)
        assert _full_tree_snapshot(st2) == snap_before_stop, "MVP stop mode mutated the storage tree!"
        cases.append({"case": "C2_zero_storage_diff_for_locked_contender_and_mvp_stop_mode", "passed": True})

        # ------------------------------------------------------------------
        # C3: 3-process contention during startup maintenance (damaged key + stale staging)
        # ------------------------------------------------------------------
        st3 = work_root / "c3_startup_maintenance_race" / "var"
        (st3 / "state").mkdir(parents=True)
        (st3 / "state" / "revision.json").write_text(json.dumps({"last_rev": 4}), encoding="utf-8")
        (st3 / "state" / ".revision-initialized").write_text("initialized\n", encoding="utf-8")
        (st3 / "state" / ".revision-999.tmp").write_text("partial", encoding="utf-8")
        (st3 / "state" / "checkpoint-seal.key").write_bytes(b"short-damaged")
        for idx in range(5):
            sd = st3 / "checkpoints" / f".race-r0000{idx}0-x.staging-abcdef01234{idx}"
            sd.mkdir(parents=True)
            (sd / "part").write_bytes(b"unfinished")

        tri = [_spawn_server(st3) for _ in range(3)]
        try:
            infos = []
            for proc, base in tri:
                _wait_ready(base)
                infos.append((proc, base, _http_json(base, "/api/system")[1]))
            winners = [x for x in infos if x[2]["revision_state"]["healthy"]]
            losers = [x for x in infos if not x[2]["revision_state"]["healthy"]]
            assert len(winners) == 1 and len(losers) == 2
            assert all(x[2]["revision_state"]["status"] == "STORAGE_LOCKED" for x in losers)
            assert len((st3 / "state" / "checkpoint-seal.key").read_bytes()) == 32
            assert len(list((st3 / "state").glob("checkpoint-seal.key.damaged-*"))) == 1
            assert list((st3 / "checkpoints").glob(".*")) == []
            assert list((st3 / "state").glob(".revision-*.tmp")) == []
        finally:
            for proc, _ in tri:
                _stop_proc(proc)
        cases.append({"case": "C3_three_process_startup_maintenance_contention", "passed": True})

        # ------------------------------------------------------------------
        # C4 & C5: Contention during revision issuance, checkpoint save & restore
        # ------------------------------------------------------------------
        st4 = work_root / "c4_c5_runtime_revision_save_restore_contention" / "var"
        p_main, b_main = _spawn_server(st4)
        try:
            _wait_ready(b_main)
            assert _http_json(b_main, "/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
            assert _http_json(b_main, "/api/session/seek", {"row": 370})[0] == 200

            # Launch 3 external worker subprocesses that hammer RevisionCounter.next(), ensure_seal_key(),
            # and Runner(storage) while p_main issues backward-seek revisions, manual saves, and restores!
            attacker_script = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import nsad_control.checkpoints as ck
from nsad_control.persistence import StorageOwnershipError
from nsad_control.runner import Runner
from nsad_control.session import RevisionCounter

st = Path(sys.argv[2])
blocked = 0
unexpected_success = 0
for _ in range(12):
    try:
        RevisionCounter(st).next()
        unexpected_success += 1
    except StorageOwnershipError as exc:
        assert exc.status == "STORAGE_LOCKED"
        blocked += 1
    try:
        ck.ensure_seal_key(st)
        unexpected_success += 1
    except StorageOwnershipError as exc:
        assert exc.status == "STORAGE_LOCKED"
        blocked += 1
    r = Runner(st)
    try:
        desc = r.revisions.describe()
        if desc["healthy"] or desc["status"] != "STORAGE_LOCKED":
            unexpected_success += 1
        else:
            blocked += 1
    finally:
        r.close()
    time.sleep(0.01)
print(json.dumps({"blocked": blocked, "unexpected_success": unexpected_success}))
"""
            attackers = [
                subprocess.Popen(
                    [sys.executable, "-c", attacker_script, str(BACKEND_DIR), str(st4)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(3)
            ]

            issued_revs = [0]
            saved_ids: list[str] = []
            for target_row in (180, 365, 120, 260):
                sc, sb = _http_json(b_main, "/api/session/seek", {"row": target_row})
                assert sc == 200
                issued_revs.append(sb["session"]["rev"])
                cc, cb = _http_json(b_main, "/api/checkpoints", {})
                assert cc == 200
                saved_ids.append(cb["checkpoint_id"])

            for proc in attackers:
                out, err = proc.communicate(timeout=30)
                assert proc.returncode == 0, err
                res = json.loads(out.strip())
                assert res["unexpected_success"] == 0 and res["blocked"] == 36

            # Every saved checkpoint restores cleanly with strictly monotonic revisions!
            prev_rev = max(issued_revs)
            for cid in saved_ids:
                rc, rb = _http_json(b_main, f"/api/checkpoints/{cid}/restore", {})
                assert rc == 200
                assert rb["session"]["rev"] > prev_rev
                prev_rev = rb["session"]["rev"]
        finally:
            _stop_proc(p_main)
        cases.append({"case": "C4_C5_multi_process_contention_during_revision_save_and_restore", "passed": True})

        # ------------------------------------------------------------------
        # C6: SIGKILL of lock owner + immediate takeover, restore & stale-rev 409
        # ------------------------------------------------------------------
        st6 = work_root / "c6_sigkill_takeover" / "var"
        p_victim, b_victim = _spawn_server(st6)
        try:
            _wait_ready(b_victim)
            assert _http_json(b_victim, "/api/session/start", {"scenario": "normal"})[0] == 200
            assert _http_json(b_victim, "/api/session/seek", {"row": 90})[0] == 200
            _, saved_c6 = _http_json(b_victim, "/api/checkpoints", {})
            # Advance to unsaved rev 1 via backward seek, then SIGKILL!
            _, rew = _http_json(b_victim, "/api/session/seek", {"row": 30})
            unsaved_rev = rew["session"]["rev"]
            unsaved_sid = rew["session"]["session_id"]
            assert unsaved_rev == 1
            os.kill(p_victim.pid, signal.SIGKILL)
            p_victim.wait(timeout=10)
        finally:
            if p_victim.poll() is None:
                p_victim.kill()
                p_victim.wait(timeout=5)

        p_takeover, b_takeover = _spawn_server(st6)
        try:
            _wait_ready(b_takeover)
            sys_tk = _http_json(b_takeover, "/api/system")[1]
            assert sys_tk["revision_state"]["healthy"] is True
            assert sys_tk["storage_state"]["owned"] is True
            rc, rb = _http_json(b_takeover, f"/api/checkpoints/{saved_c6['checkpoint_id']}/restore", {})
            assert rc == 200
            new_rev = rb["session"]["rev"]
            assert new_rev > unsaved_rev  # rev 2 > unsaved rev 1!
            # Stale command targeting unsaved_rev is rejected with 409
            stale_code, _ = _http_json(
                b_takeover,
                "/api/session/speed",
                {"speed": 4, "session_id": unsaved_sid, "rev": unsaved_rev},
            )
            assert stale_code == 409
        finally:
            _stop_proc(p_takeover)
        cases.append({"case": "C6_sigkill_lock_release_and_immediate_takeover_without_rev_reuse", "passed": True})

        # ------------------------------------------------------------------
        # C7: Ownership handoff contention across POST /api/system/restart (os.execv)
        # ------------------------------------------------------------------
        st7 = work_root / "c7_restart_handoff_race" / "var"
        port7 = _free_port()
        p_exec, b_exec = _spawn_server(st7, port=port7, allow_restart=True)
        p_racer: subprocess.Popen | None = None
        try:
            first_health = _wait_ready(b_exec)
            assert _http_json(b_exec, "/api/session/start", {"scenario": "normal"})[0] == 200
            assert _http_json(b_exec, "/api/session/seek", {"row": 50})[0] == 200
            _, ckpt7 = _http_json(b_exec, "/api/checkpoints", {})

            # Trigger os.execv restart (0.25s timer) and simultaneously launch a contender server!
            rc, rbody = _http_json(b_exec, "/api/system/restart", {})
            assert rc == 200 and rbody["restarting"] is True
            time.sleep(0.18)
            p_racer, b_racer = _spawn_server(st7)
            _wait_ready(b_racer)

            # Wait for p_exec's os.execv replacement to finish booting with a new boot_id
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                try:
                    hc, hb = _http_json(b_exec, "/api/health", timeout=1.5)
                    if hc == 200 and hb["boot_id"] != first_health["boot_id"]:
                        break
                except Exception:
                    pass
                time.sleep(0.05)

            sys_exec = _http_json(b_exec, "/api/system")[1]
            sys_racer = _http_json(b_racer, "/api/system")[1]
            pair = [(b_exec, sys_exec), (b_racer, sys_racer)]
            active_owners = [(b, s) for b, s in pair if s["storage_state"]["owned"]]
            locked_losers = [(b, s) for b, s in pair if not s["storage_state"]["owned"]]
            assert len(active_owners) == 1 and len(locked_losers) == 1, (
                f"Single-writer invariant violated across execv handoff! {sys_exec} vs {sys_racer}"
            )
            win_b, _ = active_owners[0]
            lose_b, lose_s = locked_losers[0]
            assert lose_s["revision_state"]["status"] == "STORAGE_LOCKED"
            assert _http_json(lose_b, "/api/session/start", {"scenario": "normal"})[0] == 409
            assert _http_json(win_b, f"/api/checkpoints/{ckpt7['checkpoint_id']}/restore", {})[0] == 200
        finally:
            if p_racer is not None:
                _stop_proc(p_racer)
            _stop_proc(p_exec)
        cases.append({"case": "C7_execv_restart_handoff_race_maintains_single_writer", "passed": True})

        # ------------------------------------------------------------------
        # C8: Symlink, relative alias path, broken symlink, and external root replacement
        # ------------------------------------------------------------------
        c8_parent = work_root / "c8_aliases_and_replacement"
        real_var = c8_parent / "real_var"
        sub_dir = c8_parent / "nested"
        sub_dir.mkdir(parents=True)
        sym_var = c8_parent / "symlink_to_var"
        os.symlink(real_var, sym_var)
        rel_alias = f"{sub_dir}/../real_var/."

        p_real, b_real = _spawn_server(real_var)
        try:
            _wait_ready(b_real)
            assert _http_json(b_real, "/api/session/start", {"scenario": "normal"})[0] == 200
            snap_c8 = _full_tree_snapshot(real_var)

            # Boot via symlink and via relative '..' path: both must hit the exact same inode flock!
            for alias in (sym_var, rel_alias):
                p_alias, b_alias = _spawn_server(alias)
                try:
                    _wait_ready(b_alias)
                    s_alias = _http_json(b_alias, "/api/system")[1]
                    assert s_alias["revision_state"]["healthy"] is False
                    assert s_alias["revision_state"]["status"] == "STORAGE_LOCKED"
                    assert _http_json(b_alias, "/api/session/start", {"scenario": "normal"})[0] == 409
                finally:
                    _stop_proc(p_alias)
            assert _full_tree_snapshot(real_var) == snap_c8

            # Broken symlink must fail closed (INVALID_STORAGE_ROOT) without creating target!
            missing_target = c8_parent / "does_not_exist_target"
            dangling = c8_parent / "dangling_link"
            os.symlink(missing_target, dangling)
            p_dang, b_dang = _spawn_server(dangling)
            try:
                _wait_ready(b_dang)
                s_dang = _http_json(b_dang, "/api/system")[1]
                assert s_dang["revision_state"]["healthy"] is False
                assert s_dang["revision_state"]["status"] == "INVALID_STORAGE_ROOT"
                assert not missing_target.exists()
            finally:
                _stop_proc(p_dang)

            # Uncooperative external root replacement (mv real_var real_var_moved && mkdir real_var):
            # p_real must detect (st_dev, st_ino) mismatch via fstat(lock_fd) != stat(storage)
            # and fail closed with OWNERSHIP_LOST (409), writing 0 bytes into the replacement dir!
            moved_var = c8_parent / "real_var_moved"
            os.rename(real_var, moved_var)
            real_var.mkdir()
            code_after_swap, body_after_swap = _http_json(b_real, "/api/checkpoints", {})
            assert code_after_swap == 409
            s_after_swap = _http_json(b_real, "/api/system")[1]
            assert s_after_swap["revision_state"]["status"] == "OWNERSHIP_LOST"
            assert list(real_var.iterdir()) == [], "OWNERSHIP_LOST process wrote into replaced directory!"
        finally:
            _stop_proc(p_real)
        cases.append({"case": "C8_symlink_relative_aliases_dangling_link_and_external_dir_swap", "passed": True})

        report = {
            "suite": "Control-P1 CP1-B & CP1-D Inter-Process Mutual Exclusion Harness",
            "backing_filesystem": backing_fs,
            "elapsed_seconds": round(time.time() - started, 3),
            "all_passed": all(c["passed"] for c in cases),
            "concurrency_cases": cases,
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
