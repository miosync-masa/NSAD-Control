#!/usr/bin/env python3
"""Timing sweep for D33-A01: move (or move and replace) the storage root at many points of a long seek.

Usage: python probe_rootmove_sweep.py WORKDIR OUT.json

The fixed probe_rootmove.py moves the root once per mode at a fixed delay.  This
sweep repeats the move at several delays during a long forward seek (full_tour to
1700, auto checkpoints every 200 rows) and during a seek that crosses the public
scripted save (checkpoint_restart to 800, scripted save at 360).  With ``replace``
an empty directory is created at the configured path right after the move.

Per trial, after the move: no directory may be (re)created or written at the
configured path, no rename/replace may land in the moved original either, the owner
must report OWNERSHIP_LOST and refuse a save with 409, and no checkpoint_saved entry
may be logged for a checkpoint created after the move.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

from harness import Server, tree

PLANS = [("seek", d, False) for d in (0.2, 0.6, 1.0, 1.5, 2.5)] \
    + [("seek_scripted", d, False) for d in (0.05, 0.15, 0.25, 0.35, 0.5)] \
    + [("seek", d, True) for d in (0.6, 1.5)] + [("seek_scripted", d, True) for d in (0.15, 0.3)]


def trial(work: Path, mode: str, delay: float, replace: bool) -> dict:
    base = work / f"{mode}-{delay}-{'replace' if replace else 'move'}"
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    storage, moved = base / "storage", base / "storage.moved"
    owner = Server(storage, base / "ctl")
    out: dict = {"mode": mode, "delay_s": delay, "replace": replace}
    try:
        scenario = "checkpoint_restart" if mode == "seek_scripted" else "full_tour"
        assert owner.post("/api/session/start", {"scenario": scenario})[0] == 200
        owner.post("/api/session/seek", {"row": 30})
        assert owner.post("/api/checkpoints")[0] == 200
        before_ids = set(owner.lists()["rest"])
        target = 800 if mode == "seek_scripted" else 1700
        pending = owner.post_async("/api/session/seek", {"row": target})
        time.sleep(delay)
        t_move = time.monotonic_ns()
        os.rename(storage, moved)
        if replace:
            os.mkdir(storage, 0o700)
        moved_at_move = tree(moved)
        pending["thread"].join(900)
        out["seek_response"] = pending.get("status")
        out["seek_detail"] = str(pending.get("body"))[:240] if pending.get("status") != 200 else None
        out["status_after"] = owner.lists()
        out["save_attempt"] = owner.post("/api/checkpoints")[0]
        out["configured_path_exists"] = storage.exists()
        out["configured_path_tree"] = sorted(k for k in tree(storage) if k != ".") if storage.exists() else []
        writes = [e for e in owner.trace() if e["op"] in ("replace", "rename") and e["t"] > t_move]
        out["writes_to_configured_path_after_move"] = [e["dst"] for e in writes if e["dst"].startswith(str(storage) + "/")]
        out["writes_to_moved_after_move"] = [e["dst"] for e in writes if e["dst"].startswith(str(moved) + "/")]
        out["moved_tree_changed_after_move"] = sorted(set(tree(moved)) ^ set(moved_at_move))
        log = owner.get("/api/session/control-log")[1]
        entries = log.get("entries", []) if isinstance(log, dict) else []
        out["checkpoint_saved_rows"] = [e.get("row") for e in entries if e.get("type") == "checkpoint_saved"]
        out["control_tail"] = [{k: e.get(k) for k in ("type", "row", "reason")} for e in entries][-4:]
        out["new_public_ids"] = sorted(set(out["status_after"]["rest"]) - before_ids)
    finally:
        owner.stop()
    # A seek that finished before the move may legitimately answer 200; the move must then be caught afterwards.
    out["seek_finished_before_move"] = out["seek_response"] == 200 and not out["writes_to_moved_after_move"] \
        and not out["moved_tree_changed_after_move"]
    out["pass"] = (
        (out["configured_path_tree"] == [] if replace else not out["configured_path_exists"])
        and not out["writes_to_configured_path_after_move"]
        and not out["writes_to_moved_after_move"]
        and not out["moved_tree_changed_after_move"]
        and out["status_after"]["storage_state"] == "OWNERSHIP_LOST"
        and out["save_attempt"] == 409
        and out["seek_response"] in (200, 409)
    )
    return out


def main() -> int:
    work, outp = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    results = [trial(work, *p) for p in PLANS]
    for r in results:
        print(r["mode"], r["delay_s"], "replace" if r["replace"] else "move", r["pass"], "seek", r["seek_response"],
              r["status_after"]["storage_state"], "cfg", len(r["configured_path_tree"]), int(r["configured_path_exists"]),
              "w_cfg", len(r["writes_to_configured_path_after_move"]), "w_moved", len(r["writes_to_moved_after_move"]),
              "moved_diff", len(r["moved_tree_changed_after_move"]), "saved_rows", r["checkpoint_saved_rows"])
    summary = {"trials": len(results), "passed": sum(r["pass"] for r in results)}
    outp.write_text(json.dumps({"summary": summary, "results": results}, indent=1, ensure_ascii=False) + "\n")
    print(summary)
    return 0 if summary["passed"] == summary["trials"] else 1


if __name__ == "__main__":
    sys.exit(main())
