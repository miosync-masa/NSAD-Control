"""R01 — storage reached through a symlink: real-parent durability and ownership.

Usage: python probe_r01.py WORKDIR OUT.json

Layout per case: WORK/<case>/real-parent/storage is the real directory,
WORK/<case>/links/st -> ../real-parent/storage is the configured path.  All fsync
calls are traced with the path of the descriptor, so syncs of the real parent are
counted by real path; faults are injected on that real path only.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from harness import Server, flock_inodes, tree, tree_diff

POSTS = [("/api/session/start", {"scenario": "normal"}), ("/api/checkpoints/x/restore", None),
         ("/api/session/play", {"speed": 8}), ("/api/session/pause", {}), ("/api/session/speed", {"speed": 4}),
         ("/api/session/seek", {"row": 10}), ("/api/session/comm-loss", {"active": True}),
         ("/api/checkpoints", {}), ("/api/system/restart", None)]


def layout(work: Path, case: str, *, create: bool = True) -> tuple[Path, Path, Path]:
    base = work / case
    shutil.rmtree(base, ignore_errors=True)
    (base / "real-parent").mkdir(parents=True)
    (base / "links").mkdir()
    real = base / "real-parent" / "storage"
    alias = base / "links" / "st"
    os.symlink("../real-parent/storage", alias)
    if create:
        real.mkdir()
    return base, real, alias


def all_posts(server: Server) -> dict:
    return {path: server.post(path, body)[0] for path, body in POSTS}


def fsyncs(trace: list[dict], path: Path) -> list[dict]:
    """fsync calls on ``path``; an injected fault is recorded as a failed call (it never reaches the kernel)."""
    return [e if e["op"] == "fsync" else dict(e, ok=False) for e in trace
            if (e["op"] == "fsync" and e["path"] == str(path))
            or (e["op"] == "fault" and e.get("key") == str(path) and e.get("action") == "eio")]


def case_alias_after_failed_real_parent(work: Path) -> dict:
    base, real, alias = layout(work, "alias_after_real_parent_eio", create=False)
    parent = real.parent
    # the first process syncs the real parent once before mkdir(storage); the sync of the new
    # entry after mkdir fails, and every later sync of the real parent fails too
    first_eio = [{"name": "parent-eio", "op": "fsync", "path": str(parent), "phase": "before", "action": "eio",
                  "skip": 1, "count": -1}]
    eio = [{"name": "parent-eio", "op": "fsync", "path": str(parent), "phase": "before", "action": "eio",
            "count": -1}]
    out: dict = {}
    first = Server(real, base / "ctl1", first_eio)  # creates storage via the real path; parent sync fails
    out["first"] = {"lists": first.lists(), "posts": all_posts(first), "storage_exists": real.is_dir()}
    first.kill()
    before = tree(real)
    second = Server(alias, base / "ctl2", eio)  # alias, EIO continues on the real parent
    out["alias_eio_continues"] = {"lists": second.lists(), "posts": all_posts(second),
                                  "real_parent_fsync_attempts": len(fsyncs(second.trace(), parent)),
                                  "real_parent_fsync_ok": sum(e["ok"] for e in fsyncs(second.trace(), parent))}
    second.stop()
    out["alias_eio_continues"]["storage_diff"] = tree_diff(before, tree(real))
    third = Server(alias, base / "ctl3")  # EIO cleared
    trace_start = third.trace()
    started = third.post("/api/session/start", {"scenario": "normal"})[0]
    third.post("/api/session/seek", {"row": 50})
    status, saved = third.post("/api/checkpoints")
    cid = saved.get("checkpoint_id") if isinstance(saved, dict) else None
    restore = third.post(f"/api/checkpoints/{cid}/restore")[0] if cid else None
    trace = third.trace()
    parent_ok = [e for e in fsyncs(trace, parent) if e["ok"]]
    first_rev = next((e for e in trace if e["op"] == "replace" and e["dst"].endswith("state/revision.json")), None)
    out["alias_eio_cleared"] = {
        "lists": third.lists(), "start_http": started, "save_http": status, "restore_http": restore,
        "listed": cid in third.lists()["rest"],
        "real_parent_fsync_ok_at_startup": sum(1 for e in parent_ok if e in trace_start),
        "real_parent_fsync_ok_before_first_revision": bool(parent_ok and first_rev and parent_ok[0]["t"] < first_rev["t"]),
        "flock_inodes": flock_inodes(third.pid), "real_inode": os.stat(real).st_ino,
        "writes_outside_real": [e["dst"] for e in trace if e["op"] in ("replace", "rename")
                                and not e["dst"].startswith(str(real) + "/")],
    }
    third.stop()
    c = out["alias_eio_cleared"]
    checks = {
        "first_process_stops": out["first"]["lists"]["revision_healthy"] is False
        and set(out["first"]["posts"].values()) == {409},
        "alias_with_continuing_eio_refuses_all_posts": set(out["alias_eio_continues"]["posts"].values()) == {409}
        and out["alias_eio_continues"]["lists"]["revision_healthy"] is False,
        "alias_with_continuing_eio_tried_real_parent": out["alias_eio_continues"]["real_parent_fsync_attempts"] >= 1
        and out["alias_eio_continues"]["real_parent_fsync_ok"] == 0,
        "cleared_start_save_restore_200": (c["start_http"], c["save_http"], c["restore_http"]) == (200, 200, 200)
        and c["listed"],
        "cleared_real_parent_synced_before_first_revision": c["real_parent_fsync_ok_before_first_revision"],
        "lock_inode_is_real_inode": c["flock_inodes"] == [c["real_inode"]],
        "all_writes_inside_real_storage": not c["writes_outside_real"],
    }
    return {"evidence": out, "checks": checks, "pass": all(checks.values())}


def swap(alias: Path, target: str) -> None:
    tmp = alias.with_name(alias.name + ".new")
    os.symlink(target, tmp)
    os.replace(tmp, alias)


def other_storage(base: Path) -> Path:
    other = base / "other-parent" / "storage"
    other.mkdir(parents=True)
    (other / "marker.txt").write_text("another storage\n")
    return other


def wait_lost(server: Server, timeout: float = 120) -> float:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.lists()["storage_state"] == "OWNERSHIP_LOST":
            return time.monotonic()
        time.sleep(0.05)
    raise TimeoutError("OWNERSHIP_LOST not reported")


def case_swap(work: Path, mode: str) -> dict:
    base, real, alias = layout(work, f"swap_{mode}")
    other = other_storage(base)
    owner = Server(alias, base / "ctl")
    assert owner.post("/api/session/start", {"scenario": "full_tour"})[0] == 200
    owner.post("/api/session/seek", {"row": 30})
    assert owner.post("/api/checkpoints")[0] == 200
    out: dict = {"mode": mode, "flock_inodes_before": flock_inodes(owner.pid), "real_inode": os.stat(real).st_ino}
    pending = None
    if mode == "idle":
        tree_real, tree_other = tree(real), tree(other)
        swap(alias, "../other-parent/storage")
    elif mode == "play":
        owner.post("/api/session/play", {"speed": 0})
        time.sleep(1.0)
        swap(alias, "../other-parent/storage")
        tree_other = tree(other)
    else:  # long seek in progress
        pending = owner.post_async("/api/session/seek", {"row": 1700})
        time.sleep(1.5)
        swap(alias, "../other-parent/storage")
        tree_other = tree(other)
    if mode == "idle":
        out["save_after_swap"] = owner.post("/api/checkpoints")
    if pending is not None:
        pending["thread"].join(600)
        out["seek_response"] = pending.get("status")
    wait_lost(owner)
    tree_real_at_loss = tree(real)
    out["posts_after_loss"] = all_posts(owner)
    out["lists_after_loss"] = owner.lists()
    time.sleep(2.0)
    out["real_diff_after_loss"] = tree_diff(tree_real_at_loss, tree(real))
    out["other_diff_since_swap"] = tree_diff(tree_other, tree(other))
    if mode == "idle":
        out["real_diff_since_swap"] = tree_diff(tree_real, tree(real))
    out["flock_inodes_after_loss"] = flock_inodes(owner.pid)
    # the original storage can be taken over through its real path; the lost process stays silent
    successor = Server(real, base / "ctl-successor")
    out["successor"] = successor.lists()
    succ_start = successor.post("/api/session/start", {"scenario": "normal"})[0]
    successor.post("/api/session/seek", {"row": 40})
    succ_save = successor.post("/api/checkpoints")
    out["successor_ops"] = [succ_start, succ_save[0]]
    out["lost_posts_during_successor"] = all_posts(owner)
    lost_writes = [e for e in owner.trace() if e["op"] in ("replace", "rename") and e["t"] > out.get("t_loss", 0)]
    successor.stop()
    owner.stop()
    out["other_diff_end"] = tree_diff(tree_other, tree(other))
    checks = {
        "save_after_idle_swap_409": mode != "idle" or out["save_after_swap"][0] == 409,
        "ownership_lost_reported": out["lists_after_loss"]["storage_state"] == "OWNERSHIP_LOST",
        "all_posts_409_after_loss": set(out["posts_after_loss"].values()) == {409}
        and set(out["lost_posts_during_successor"].values()) == {409},
        "no_write_to_real_after_loss": not out["real_diff_after_loss"],
        "no_write_to_new_target": not out["other_diff_since_swap"] and not out["other_diff_end"],
        "idle_no_write_to_real_since_swap": mode != "idle" or not out["real_diff_since_swap"],
        "lock_released_after_loss": out["flock_inodes_after_loss"] == [],
        "lock_inode_was_real": out["flock_inodes_before"] == [out["real_inode"]],
        "successor_owns_and_saves": out["successor"]["storage_state"] == "OWNED" and out["successor_ops"] == [200, 200],
    }
    out["lost_process_writes_total"] = len(lost_writes)
    return {"evidence": out, "checks": checks, "pass": all(checks.values())}


def main() -> int:
    work, outp = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, fn in [("alias_after_real_parent_eio", case_alias_after_failed_real_parent),
                     ("swap_idle", lambda w: case_swap(w, "idle")),
                     ("swap_during_play", lambda w: case_swap(w, "play")),
                     ("swap_during_long_seek", lambda w: case_swap(w, "seek"))]:
        try:
            results[name] = fn(work)
        except Exception as exc:
            results[name] = {"error": f"{type(exc).__name__}: {exc}", "pass": False}
        print(name, results[name]["pass"], results[name].get("error", ""),
              {k: v for k, v in results[name].get("checks", {}).items() if not v}, flush=True)
    summary = {"cases": len(results), "passed": sum(r["pass"] for r in results.values())}
    outp.write_text(json.dumps({"summary": summary, "results": results}, indent=1, ensure_ascii=False) + "\n")
    print(summary)
    return 0 if summary["cases"] == summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
