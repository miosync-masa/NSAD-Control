"""R02 — durable catalog vs. public snapshot, observed from other OS processes at each boundary.

Usage: python probe_r02.py WORKDIR OUT.json

For each boundary a fresh storage gets one genuine save (id1, HTTP 200).  A second
manual save (id2) is then stopped at the boundary by a fault rule in the owner
process.  At that moment a contender backend process starts on the same storage
(STORAGE_LOCKED) and reports its REST and status lists, a restore attempt and the
storage diff over its lifetime; the on-disk catalog and snapshot are read too.
The owner is then SIGKILLed, failed with EIO, or released.  After a SIGKILL a reader
starts while a separate process holds the directory flock (so the reader is not
the owner), then a healthy next owner starts, restores id2 if it was published,
saves id3 and restores it.
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from harness import LockHolder, Server, read_ids, tree, tree_diff

CATALOG, SNAPSHOT = "published-checkpoints.json", "checkpoint-list.json"


def boundaries(storage: Path) -> list[dict]:
    state, ckpts = str(storage / "state"), str(storage / "checkpoints")
    return [
        {"id": "B1_before_catalog_replace", "rule": {"op": "replace", "path": CATALOG, "phase": "before"},
         "then": "kill"},
        {"id": "B2_after_catalog_replace_before_state_fsync", "rule": {"op": "replace", "path": CATALOG,
                                                                      "phase": "after"}, "then": "kill"},
        {"id": "B3_state_fsync_eio", "rule": {"op": "fsync", "path": state, "phase": "before",
                                              "after": f"replace:{CATALOG}"}, "then": "eio"},
        {"id": "B3b_state_fsync_pause_then_kill", "rule": {"op": "fsync", "path": state, "phase": "before",
                                                           "after": f"replace:{CATALOG}"}, "then": "kill"},
        {"id": "B4_catalog_durable_before_snapshot_replace", "rule": {"op": "replace", "path": SNAPSHOT,
                                                                     "phase": "before"}, "then": "kill"},
        {"id": "B5_right_after_snapshot_replace", "rule": {"op": "replace", "path": SNAPSHOT, "phase": "after"},
         "then": "kill"},
        {"id": "B6a_before_http_response", "rule": {"op": "save_return", "path": "response", "phase": "before"},
         "then": "kill"},
        {"id": "B6b_after_http_200", "rule": None, "then": "kill_after_200"},
        {"id": "X1_checkpoints_parent_fsync_eio", "rule": {"op": "fsync", "path": ckpts, "phase": "before",
                                                           "after": "rename-parent:checkpoints"}, "then": "eio"},
        {"id": "X2_snapshot_replace_eio", "rule": {"op": "replace", "path": SNAPSHOT, "phase": "before"},
         "then": "eio"},
    ]


def contender(storage: Path, ctl: Path, target: str | None) -> dict:
    before = tree(storage)
    c = Server(storage, ctl)
    try:
        lists = c.lists()
        restore = c.post(f"/api/checkpoints/{target}/restore")[0] if target else None
        save = c.post("/api/checkpoints")[0]
    finally:
        c.stop()
    return {**lists, "restore_http": restore, "save_http": save, "storage_diff": tree_diff(before, tree(storage))}


def disk(storage: Path) -> dict:
    return {"catalog": read_ids(storage / "state" / CATALOG), "snapshot": read_ids(storage / "state" / SNAPSHOT),
            "checkpoint_dirs": sorted(p.name for p in (storage / "checkpoints").iterdir()
                                      if not p.name.startswith("."))}


def run_boundary(work: Path, spec: dict) -> dict:
    storage, ctl = work / spec["id"] / "storage", work / spec["id"] / "ctl"
    shutil.rmtree(storage.parent, ignore_errors=True)
    storage.parent.mkdir(parents=True)
    out: dict = {"boundary": spec["id"], "then": spec["then"]}
    owner = Server(storage, ctl / "owner")
    try:
        assert owner.post("/api/session/start", {"scenario": "normal"})[0] == 200
        assert owner.post("/api/session/seek", {"row": 120})[0] == 200
        status, first = owner.post("/api/checkpoints")
        assert status == 200
        id1 = first["checkpoint_id"]
        assert owner.post("/api/session/seek", {"row": 150})[0] == 200
        out["id1"] = id1
        if spec["rule"] is not None:
            owner.set_rules([{**spec["rule"], "name": "b", "action": "pause", "armed_at": time.monotonic_ns()}])
            pending = owner.post_async("/api/checkpoints")
            owner.wait_reached("b")
        else:
            status, body = owner.post("/api/checkpoints")
            pending = {"status": status, "body": body}
        dirs = disk(storage)["checkpoint_dirs"]
        id2 = next((d for d in dirs if d != id1), None)
        out["id2"] = id2
        out["at_boundary"] = {"disk": disk(storage), "owner_lists": owner.lists() if spec["rule"] is None else None,
                              "contender": contender(storage, ctl / "contender_at", id2)}
        if spec["then"] in ("kill", "kill_after_200"):
            owner.kill()
            if "thread" in pending:
                pending["thread"].join(30)
            out["save_response"] = {k: pending.get(k) for k in ("status", "error")}
        else:  # eio
            owner.release("b", "eio")
            pending["thread"].join(120)
            out["save_response"] = {"status": pending.get("status"),
                                    "detail": (pending.get("body") or {}).get("detail") if isinstance(
                                        pending.get("body"), dict) else pending.get("body")}
            out["owner_after_eio"] = owner.lists()
            out["owner_restore_id2_http"] = owner.post(f"/api/checkpoints/{id2}/restore")[0] if id2 else None
            out["owner_saved_log"] = [e for e in owner.get("/api/session/control-log")[1].get("entries", [])
                                      if e.get("type") == "checkpoint_saved"]
            out["contender_after_eio"] = contender(storage, ctl / "contender_after", id2)
            owner.stop()
        out["after_owner_gone"] = {"disk": disk(storage)}
        holder = LockHolder(storage)
        try:
            out["after_owner_gone"]["reader_while_locked"] = contender(storage, ctl / "reader_locked", id2)
        finally:
            holder.close()
        nxt = Server(storage, ctl / "next")
        try:
            out["next_owner"] = {"lists": nxt.lists(), "disk": disk(storage)}
            out["next_owner"]["restore_id1_http"] = nxt.post(f"/api/checkpoints/{id1}/restore")[0]
            out["next_owner"]["restore_id2_http"] = nxt.post(f"/api/checkpoints/{id2}/restore")[0] if id2 else None
            assert nxt.post("/api/session/seek", {"row": 170})[0] == 200
            status, third = nxt.post("/api/checkpoints")
            out["next_owner"]["save_id3_http"] = status
            id3 = third.get("checkpoint_id") if isinstance(third, dict) else None
            out["next_owner"]["id3_listed_rest_status"] = id3 in nxt.lists()["rest"] and id3 in nxt.lists()["status"]
            out["next_owner"]["restore_id3_http"] = nxt.post(f"/api/checkpoints/{id3}/restore")[0] if id3 else None
        finally:
            nxt.stop()
    finally:
        if owner.proc.poll() is None:
            owner.kill()
    return out


def judge(r: dict) -> dict:
    id1, id2 = r["id1"], r["id2"]
    at = r["at_boundary"]["contender"]
    durable_published = r["boundary"] in ("B5_right_after_snapshot_replace", "B6a_before_http_response",
                                          "B6b_after_http_200")
    checks = {
        "contender_locked_and_zero_diff": at["storage_state"] == "STORAGE_LOCKED" and not at["storage_diff"]
        and at["restore_http"] == 409 and at["save_http"] == 409,
        "contender_lists_agree": at["rest"] == at["status"],
        "contender_sees_id1": id1 in at["rest"],
        "contender_sees_id2_only_after_snapshot": (id2 in at["rest"]) == durable_published,
        "no_http200_unless_published": r["save_response"].get("status") != 200
        or r["boundary"] == "B6b_after_http_200",
        "reader_after_owner_gone_zero_diff": not r["after_owner_gone"]["reader_while_locked"]["storage_diff"]
        and r["after_owner_gone"]["reader_while_locked"]["storage_state"] == "STORAGE_LOCKED",
        "reader_after_owner_gone_keeps_last_snapshot":
            (id2 in r["after_owner_gone"]["reader_while_locked"]["rest"]) == durable_published,
        "next_owner_restores_id1": r["next_owner"]["restore_id1_http"] == 200,
        "next_owner_new_save_restores": r["next_owner"]["save_id3_http"] == 200
        and r["next_owner"]["id3_listed_rest_status"] and r["next_owner"]["restore_id3_http"] == 200,
        "next_owner_catalog_equals_snapshot": r["next_owner"]["disk"]["catalog"] == r["next_owner"]["disk"]["snapshot"],
    }
    if "owner_after_eio" in r:
        checks["eio_is_409_not_200"] = r["save_response"]["status"] == 409
        checks["eio_owner_hides_id2"] = id2 not in r["owner_after_eio"]["rest"] and \
            r["owner_after_eio"]["storage_state"] == "PERSISTENCE_INDETERMINATE"
        checks["eio_owner_no_checkpoint_saved_for_id2"] = not any(
            e.get("checkpoint_id") == id2 for e in r["owner_saved_log"])
        checks["eio_contender_after_hides_id2"] = id2 not in r["contender_after_eio"]["rest"] and \
            not r["contender_after_eio"]["storage_diff"]
    return {"checks": checks, "pass": all(checks.values()),
            "next_owner_publishes_id2": id2 in r["next_owner"]["lists"]["rest"],
            "next_owner_restore_id2_http": r["next_owner"]["restore_id2_http"]}


def main() -> int:
    work, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    results = []
    for spec in boundaries(work / "placeholder"):
        storage = work / spec["id"] / "storage"
        spec = next(s for s in boundaries(storage) if s["id"] == spec["id"])
        try:
            r = run_boundary(work, spec)
            r["judgement"] = judge(r)
        except Exception as exc:  # recorded, counted as failure
            r = {"boundary": spec["id"], "error": f"{type(exc).__name__}: {exc}", "judgement": {"pass": False}}
        print(spec["id"], r["judgement"].get("pass"), r.get("error", ""), flush=True)
        results.append(r)
    summary = {"boundaries": len(results), "passed": sum(1 for r in results if r["judgement"]["pass"])}
    out.write_text(json.dumps({"summary": summary, "results": results}, indent=1, ensure_ascii=False) + "\n")
    print(summary)
    return 0 if summary["passed"] == summary["boundaries"] else 1


if __name__ == "__main__":
    sys.exit(main())
