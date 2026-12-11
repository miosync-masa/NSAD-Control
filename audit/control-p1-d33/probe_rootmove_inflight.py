#!/usr/bin/env python3
"""Deterministic D33-A01 residual: the root moves while an engine serializer is writing a checkpoint.

Usage: python probe_rootmove_inflight.py WORKDIR OUT.json

The owner pauses on the serializer's ``os.replace(..., core.ckpt)`` inside the
checkpoint staging directory (the auto checkpoint at 200, or the public scripted
checkpoint at 360 with skip=1) during a checkpoint_restart seek to 800.  The
driver moves the storage root while it is paused and then releases it.

Recorded: every rename/replace after the move and whether it stayed inside a
dot-named ``.staging-*`` directory of the moved original; HTTP status; ownership;
publication.  A new owner is then started on the moved directory (the operator
moving it back) to check that the staging leftovers are removed, nothing new is
published, and save/restore work.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

from harness import Server, tree


def case(work: Path, label: str, skip: int) -> dict:
    base = work / label
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    storage, moved = base / "storage", base / "storage.moved"
    owner = Server(storage, base / "ctl")
    out: dict = {"case": label}
    try:
        assert owner.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
        owner.post("/api/session/seek", {"row": 30})
        s, b = owner.post("/api/checkpoints")
        assert s == 200, b
        id30 = b["checkpoint_id"]
        owner.set_rules([{"name": "ser", "op": "replace", "path": "core.ckpt", "phase": "before",
                          "action": "pause", "skip": skip, "count": 1, "armed_at": time.monotonic_ns()}])
        pending = owner.post_async("/api/session/seek", {"row": 800})
        owner.wait_reached("ser")
        t_move = time.monotonic_ns()
        os.rename(storage, moved)
        at_move = tree(moved)
        owner.release("ser")
        pending["thread"].join(600)
        out["seek_response"] = pending.get("status")
        out["status_after"] = owner.lists()
        out["save_attempt"] = owner.post("/api/checkpoints")[0]
        writes = [e for e in owner.trace() if e["op"] in ("replace", "rename") and e["t"] > t_move]
        out["writes_after_move"] = [e["dst"] for e in writes]
        out["writes_outside_staging"] = [d for d in out["writes_after_move"] if ".staging-" not in d]
        changed = sorted(set(tree(moved)) ^ set(at_move))
        out["moved_paths_changed_after_move"] = changed
        out["changed_outside_staging"] = [p for p in changed if ".staging-" not in p]
        out["configured_path_exists"] = storage.exists()
        out["staging_dirs_in_moved"] = sorted(str(p.relative_to(moved)) for p in moved.rglob(".*staging-*"))
    finally:
        owner.stop()
    nxt = Server(moved, base / "ctl-next")
    try:
        lst = nxt.lists()
        out["recovery_lists"] = lst
        out["recovery_staging_left"] = sorted(str(p.relative_to(moved)) for p in moved.rglob(".*staging-*"))
        out["recovery_restore_id30"] = nxt.post(f"/api/checkpoints/{id30}/restore")[0]
        s, b = nxt.post("/api/checkpoints")
        out["recovery_save"] = s
        out["recovery_save_restore"] = nxt.post(f"/api/checkpoints/{b['checkpoint_id']}/restore")[0] if s == 200 else None
    finally:
        nxt.stop()
    out["pass"] = (out["seek_response"] == 409 and out["status_after"]["storage_state"] == "OWNERSHIP_LOST"
                   and out["save_attempt"] == 409 and not out["configured_path_exists"]
                   and not out["writes_outside_staging"] and not out["changed_outside_staging"]
                   and set(out["status_after"]["rest"]) <= {id30}
                   and out["recovery_lists"]["rest"] == [id30] and not out["recovery_staging_left"]
                   and out["recovery_restore_id30"] == 200 and out["recovery_save"] == 200
                   and out["recovery_save_restore"] == 200)
    return out


def main() -> int:
    work, outp = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    results = [case(work, "auto200", 0), case(work, "scripted360", 1)]
    for r in results:
        print(r["case"], r["pass"], "seek", r["seek_response"], r["status_after"]["storage_state"],
              "writes_after_move", len(r["writes_after_move"]), "outside_staging", r["writes_outside_staging"],
              r["changed_outside_staging"], "staging_before_recovery", len(r["staging_dirs_in_moved"]),
              "after_recovery", r["recovery_staging_left"], "lists", r["recovery_lists"]["rest"])
    outp.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
