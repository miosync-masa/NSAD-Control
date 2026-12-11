"""R03 — regular saves through a configured symlink, compared with the real path.

Usage: python probe_r03.py WORKDIR OUT.json

The same operation sequence runs against three configured paths that all name the
same kind of fresh storage: the real directory, a symlink beside it, and a symlink
in another directory.  For each: manual save (HTTP 200, immediately on REST and
status, restore 200), the scenario's scripted save at row 360 (listed once the
seek returns, restore 200), and an internal auto checkpoint (row 200) that is
not listed but is used as the base of a backward seek.  Afterwards a new OS
process opens the storage through the *other* path kind and restores both saves.
The observable results must be identical across the three path kinds.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

from harness import Server, comparable_records


def prepare(work: Path, kind: str) -> tuple[Path, Path]:
    base = work / kind
    shutil.rmtree(base, ignore_errors=True)
    (base / "real-parent").mkdir(parents=True)
    real = base / "real-parent" / "storage"
    real.mkdir()
    if kind == "real":
        return real, real
    if kind == "alias_same_parent":
        alias = base / "real-parent" / "st-link"
        os.symlink("storage", alias)
    else:
        (base / "links").mkdir()
        alias = base / "links" / "st"
        os.symlink("../real-parent/storage", alias)
    return real, alias


def sequence(server: Server) -> dict:
    r: dict = {}
    assert server.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
    server.post("/api/session/seek", {"row": 150})
    status, manual = server.post("/api/checkpoints")
    mid = manual.get("checkpoint_id") if isinstance(manual, dict) else None
    lists = server.lists()
    r["manual"] = {"save_http": status, "kind": manual.get("kind") if isinstance(manual, dict) else None,
                   "rest_listed": mid in lists["rest"], "status_listed": mid in lists["status"]}
    r["manual"]["restore_http"] = server.post(f"/api/checkpoints/{mid}/restore")[0]
    seek = server.post("/api/session/seek", {"row": 400})
    lists = server.lists()
    rest = server.get("/api/checkpoints")[1]["checkpoints"]
    scripted = [c for c in rest if c.get("kind") == "scripted"]
    sid = scripted[0]["checkpoint_id"] if scripted else None
    r["scripted"] = {"seek_http": seek[0], "count": len(scripted), "row": scripted[0].get("row") if scripted else None,
                     "rest_listed": sid in lists["rest"], "status_listed": sid in lists["status"]}
    r["scripted"]["restore_http"] = server.post(f"/api/checkpoints/{sid}/restore")[0] if sid else None
    # auto checkpoint at row 200: forward past it, then back to 230
    server.post("/api/session/seek", {"row": 260})
    back = server.post("/api/session/seek", {"row": 230})
    log = server.get("/api/session/control-log")[1]["entries"]
    last_seek = [e for e in log if e["type"] == "seek"][-1]
    kinds = sorted({c.get("kind") for c in server.get("/api/checkpoints")[1]["checkpoints"]})
    r["auto"] = {"seek_http": back[0], "method": last_seek.get("method"), "restored_row": last_seek.get("restored_row"),
                 "public_kinds": kinds}
    records = server.get("/api/session/records")[1]
    r["records_digest_at_230"] = comparable_records(records["records"])
    r["ids"] = {"manual": mid, "scripted": sid}
    return r


def main() -> int:
    work, outp = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    results = {}
    for kind in ("real", "alias_same_parent", "alias_other_parent"):
        real, configured = prepare(work, kind)
        owner = Server(configured, work / kind / "ctl")
        try:
            res = sequence(owner)
            res["canonical_path_is_real"] = owner.get("/api/session")[1]["storage_state"]["canonical_path"] == str(real)
        finally:
            owner.kill()  # process death, then a new process through the other path kind
        other = real if kind != "real" else configured
        nxt = Server(other, work / kind / "ctl-next")
        try:
            res["next_process"] = {
                "manual_restore_http": nxt.post(f"/api/checkpoints/{res['ids']['manual']}/restore")[0],
                "scripted_restore_http": nxt.post(f"/api/checkpoints/{res['ids']['scripted']}/restore")[0],
                "lists": nxt.lists()}
        finally:
            nxt.stop()
        results[kind] = res
    def shape(r):
        return {k: r[k] for k in ("manual", "scripted", "auto", "records_digest_at_230")} | {
            "next": {k: v for k, v in r["next_process"].items() if k != "lists"}}
    checks = {}
    for kind, r in results.items():
        checks[kind] = {
            "manual_200_listed_restored": r["manual"]["save_http"] == 200 and r["manual"]["rest_listed"]
            and r["manual"]["status_listed"] and r["manual"]["restore_http"] == 200,
            "scripted_listed_on_completion_restored": r["scripted"]["count"] == 1 and r["scripted"]["rest_listed"]
            and r["scripted"]["status_listed"] and r["scripted"]["restore_http"] == 200,
            "auto_used_as_seek_base_not_public": r["auto"]["method"] == "checkpoint_restore_and_recompute"
            and r["auto"]["restored_row"] == 200 and "auto" not in r["auto"]["public_kinds"],
            "other_process_restores_both": r["next_process"]["manual_restore_http"] == 200
            and r["next_process"]["scripted_restore_http"] == 200,
            "canonical_is_real": r["canonical_path_is_real"],
        }
    same = {kind: shape(r) == shape(results["real"]) for kind, r in results.items()}
    ok = all(all(c.values()) for c in checks.values()) and all(same.values())
    outp.write_text(json.dumps({"pass": ok, "checks": checks, "same_as_real_path": same, "results": results},
                               indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({"pass": ok, "checks": checks, "same_as_real_path": same}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
