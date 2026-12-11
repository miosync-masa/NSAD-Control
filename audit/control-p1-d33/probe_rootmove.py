"""Storage root moved away while the owner runs: does the process write anywhere afterwards?

Usage: python probe_rootmove.py WORKDIR OUT.json

The real storage directory (no symlink) is renamed to ``storage.moved`` while the
owner is idle, playing at maximum speed, or in the middle of a long forward seek
(auto checkpoints every 200 rows).  I-9/I-14 require OWNERSHIP_LOST and no further
writes: neither into the moved directory after the loss, nor into a new directory
at the configured path.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

from harness import Server, tree


def run(work: Path, mode: str) -> dict:
    base = work / f"move_{mode}"
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    storage, moved = base / "storage", base / "storage.moved"
    owner = Server(storage, base / "ctl")
    out: dict = {"mode": mode}
    try:
        scenario = "checkpoint_restart" if mode == "seek_scripted" else "full_tour"
        assert owner.post("/api/session/start", {"scenario": scenario})[0] == 200
        owner.post("/api/session/seek", {"row": 30})
        assert owner.post("/api/checkpoints")[0] == 200
        pending = None
        if mode == "play":
            owner.post("/api/session/play", {"speed": 0})
            time.sleep(1.0)
        elif mode == "seek":
            pending = owner.post_async("/api/session/seek", {"row": 1700})
            time.sleep(1.5)
        elif mode == "seek_scripted":  # the scenario saves a public scripted checkpoint at row 360
            pending = owner.post_async("/api/session/seek", {"row": 800})
            time.sleep(0.3)
        t_move = time.monotonic_ns()
        os.rename(storage, moved)
        moved_at_move = tree(moved)
        if mode == "idle":
            out["save_after_move"] = owner.post("/api/checkpoints")[0]
        if pending is not None:
            pending["thread"].join(900)
            out["seek_response"] = pending.get("status")
        if mode == "play":
            time.sleep(6.0)
        out["status_after"] = owner.lists()
        out["save_attempt"] = owner.post("/api/checkpoints")[0]
        out["configured_path_recreated"] = storage.exists()
        out["configured_path_tree"] = sorted(tree(storage)) if storage.exists() else []
        writes = [e for e in owner.trace() if e["op"] in ("replace", "rename") and e["t"] > t_move]
        out["writes_after_move"] = [e["dst"] for e in writes]
        out["writes_to_configured_path_after_move"] = [e["dst"] for e in writes if e["dst"].startswith(str(storage) + "/")]
        out["new_storage_catalog"] = (storage / "state" / "published-checkpoints.json").read_text() \
            if (storage / "state" / "published-checkpoints.json").exists() else None
        out["moved_tree_changed_after_move"] = sorted(set(tree(moved)) ^ set(moved_at_move))
        control = owner.get("/api/session/control-log")[1]
        out["control_tail"] = [{k: e.get(k) for k in ("type", "row", "reason", "base_row")}
                               for e in (control.get("entries", []) if isinstance(control, dict) else [])][-6:]
    finally:
        owner.stop()
    out["pass"] = (not out["configured_path_recreated"] and not out["writes_to_configured_path_after_move"]
                   and out["status_after"]["storage_state"] == "OWNERSHIP_LOST" and out["save_attempt"] == 409)
    return out


def main() -> int:
    work, outp = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    results = {mode: run(work, mode) for mode in ("idle", "play", "seek", "seek_scripted")}
    for mode, r in results.items():
        print(mode, r["pass"], "recreated:", r["configured_path_recreated"], "writes:",
              len(r["writes_to_configured_path_after_move"]), r["status_after"]["storage_state"], r["save_attempt"])
    outp.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    return 0 if all(r["pass"] for r in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
