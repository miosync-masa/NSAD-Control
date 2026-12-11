#!/usr/bin/env python3
"""Real ext4 (loop-mounted, disposable) ENOSPC, exclusion and SIGKILL takeover.

Usage (root): python probe_ext4.py MOUNTED_EXT4_DIR OUT_JSON

No fault is injected here: ENOSPC comes from the kernel's ext4 block allocator
(the image is created with ``mkfs.ext4 -m 0`` so no reserved blocks hide it).
Each backend is a separate OS process (faultsrv.py with no rules).
"""
from __future__ import annotations

import errno
import json
import os
import shutil
import sys
import time
from pathlib import Path

from harness import LockHolder, Server, flock_inodes, tree, tree_diff  # noqa: F401

MNT = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2])


def free_bytes(path: Path) -> int:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def fill(ballast: Path, leave: int) -> int:
    """Write the ballast until at most ``leave`` bytes remain (0 = until real ENOSPC)."""
    fd = os.open(ballast, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    written = 0
    try:
        chunk = b"\0" * 65536
        while True:
            room = free_bytes(ballast.parent) - leave
            if leave and room <= 0:
                break
            try:
                n = os.write(fd, chunk if not leave else chunk[: max(4096, min(len(chunk), room))])
            except OSError as exc:
                if exc.errno != errno.ENOSPC:
                    raise
                break
            written += n
        os.fsync(fd)
    finally:
        os.close(fd)
    return written


def enospc_case(leave: int) -> dict:
    root = MNT / f"enospc-{leave}"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    storage, ctl, ballast = root / "var", root / "ctl", MNT / f"ballast-{leave}"
    out: dict = {"leave_bytes": leave}
    owner = Server(storage, ctl)
    try:
        assert owner.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
        assert owner.post("/api/session/seek", {"row": 120})[0] == 200
        s, b = owner.post("/api/checkpoints", {})
        assert s == 200, b
        id1 = b["checkpoint_id"]
        out["ballast_bytes"] = fill(ballast, leave)
        out["free_after_fill"] = free_bytes(MNT)
        before = tree(storage)
        # forward seek across the auto checkpoint at 200 and the scripted save at 360
        out["seek_forward"] = owner.post("/api/session/seek", {"row": 380})[0]
        out["after_forward"] = owner.lists()
        s, b = owner.post("/api/checkpoints", {})
        out["manual_save"] = s
        out["manual_save_detail"] = b if s != 200 else b.get("checkpoint_id")
        out["after_save"] = owner.lists()
        out["backward_seek"] = owner.post("/api/session/seek", {"row": 60})[0]
        out["after_backward"] = owner.lists()
        out["staging_leftovers"] = sorted(p.name for p in (storage / "checkpoints").iterdir() if p.name.startswith("."))
        out["storage_changed_paths"] = len(tree_diff(before, tree(storage)))
        acked = {id1}
        if out["manual_save"] == 200:
            acked.add(out["manual_save_detail"])
        out["acked"] = sorted(acked)
        listed = set(out["after_backward"]["rest"])
        out["listed_not_acked"] = sorted(listed - acked)
        ballast.unlink()
        out["free_after_release"] = free_bytes(MNT)
        out["after_release_status"] = owner.lists()
        out["restore_id1_live"] = owner.post(f"/api/checkpoints/{id1}/restore")[0]
        s, b = owner.post("/api/checkpoints", {})
        out["save_after_release"] = s
        if s == 200:
            acked.add(b["checkpoint_id"])
    finally:
        owner.kill()
    ballast.unlink(missing_ok=True)
    nxt = Server(storage, ctl)
    try:
        lst = nxt.lists()
        out["restart_lists"] = lst
        out["restart_missing_acked"] = sorted(acked - set(lst["rest"]))
        out["restart_restores"] = {cid: nxt.post(f"/api/checkpoints/{cid}/restore")[0] for cid in lst["rest"]}
        s, b = nxt.post("/api/checkpoints", {})
        out["restart_save"] = s
        if s == 200:
            out["restart_save_restore"] = nxt.post(f"/api/checkpoints/{b['checkpoint_id']}/restore")[0]
    finally:
        nxt.stop()
    ok_codes = {200, 409, 503}
    out["pass"] = (
        out["manual_save"] in ok_codes and out["seek_forward"] in ok_codes and out["backward_seek"] in ok_codes
        and not out["listed_not_acked"] and not out["staging_leftovers"]
        and not out["restart_missing_acked"] and all(v == 200 for v in out["restart_restores"].values())
        and out["restart_save"] == 200 and out.get("restart_save_restore") == 200
        and (leave > 0 or out["manual_save"] != 200)
    )
    return out


def exclusion_and_takeover() -> dict:
    root = MNT / "exclusion"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    storage = root / "var"
    out: dict = {}
    owner = Server(storage, root / "ctl-owner")
    assert owner.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
    assert owner.post("/api/session/seek", {"row": 150})[0] == 200
    s, b = owner.post("/api/checkpoints", {})
    id1 = b["checkpoint_id"]
    rev_owner = owner.get("/api/session")[1]["session"]["rev"]
    snap = tree(storage)
    contender = Server(storage, root / "ctl-contender")
    out["contender_state"] = contender.lists()
    out["contender_posts"] = {p: contender.post(p, body)[0] for p, body in (
        ("/api/session/start", {"scenario": "normal"}), ("/api/checkpoints", {}),
        (f"/api/checkpoints/{id1}/restore", None), ("/api/session/seek", {"row": 10}))}
    out["contender_storage_diff"] = len(tree_diff(snap, tree(storage)))
    out["owner_flock_inodes"] = sorted(flock_inodes(owner.pid))
    out["storage_inode"] = os.stat(storage).st_ino
    contender.stop()
    owner.kill()
    nxt = Server(storage, root / "ctl-next")
    try:
        out["next_state"] = nxt.lists()
        s, b = nxt.post(f"/api/checkpoints/{id1}/restore")
        out["next_restore"] = s
        out["next_rev"] = b["session"]["rev"] if s == 200 else None
        out["owner_rev"] = rev_owner
    finally:
        nxt.stop()
    out["pass"] = (out["contender_state"]["storage_state"] == "STORAGE_LOCKED"
                   and all(v == 409 for v in out["contender_posts"].values())
                   and out["contender_storage_diff"] == 0 and out["storage_inode"] in out["owner_flock_inodes"]
                   and out["next_state"]["storage_state"] == "OWNED" and id1 in out["next_state"]["rest"]
                   and out["next_restore"] == 200 and out["next_rev"] > rev_owner)
    return out


def main() -> int:
    res = {"mount": str(MNT), "fs": os.popen(f"findmnt -no FSTYPE,SOURCE,OPTIONS {MNT}").read().strip()}
    res["exclusion_takeover"] = exclusion_and_takeover()
    res["enospc"] = [enospc_case(leave) for leave in (0, 16384, 65536, 262144, 1048576)]
    res["pass"] = res["exclusion_takeover"]["pass"] and all(c["pass"] for c in res["enospc"])
    OUT.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
    print("exclusion", res["exclusion_takeover"]["pass"])
    for c in res["enospc"]:
        print("enospc leave", c["leave_bytes"], c["pass"], "fwd", c["seek_forward"], "save", c["manual_save"],
              "back", c["backward_seek"], "restart_missing", c["restart_missing_acked"], "listed_not_acked",
              c["listed_not_acked"], "release_save", c["save_after_release"])
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
