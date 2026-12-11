"""Loss of the public view (state/checkpoint-list.json) and of the catalog.

Usage: python probe_view.py WORKDIR OUT.json

V1  view removed while no backend runs: a reader that cannot own the storage
    (another process holds the flock) must not rebuild or change anything; the next
    healthy owner rebuilds the view from the committed catalog and the saves.
V2  catalog removed, view kept (the reverse), same expectations.
V3  view removed while the owner runs (outside the power-loss model, recorded as
    an observation): what the running owner lists, restores and commits next.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from harness import LockHolder, Server, read_ids, tree, tree_diff

VIEW, CATALOG = Path("state/checkpoint-list.json"), Path("state/published-checkpoints.json")


def seeded(work: Path, name: str) -> tuple[Path, Server, list[str]]:
    storage = work / name / "storage"
    shutil.rmtree(storage.parent, ignore_errors=True)
    storage.parent.mkdir(parents=True)
    owner = Server(storage, work / name / "ctl")
    owner.post("/api/session/start", {"scenario": "normal"})
    ids = []
    for row in (60, 90):
        owner.post("/api/session/seek", {"row": row})
        ids.append(owner.post("/api/checkpoints")[1]["checkpoint_id"])
    return storage, owner, ids


def offline_loss(work: Path, name: str, remove: Path) -> dict:
    storage, owner, ids = seeded(work, name)
    owner.stop()
    (storage / remove).unlink()
    before = tree(storage)
    holder = LockHolder(storage)
    try:
        reader = Server(storage, work / name / "ctl-reader")
        r = reader.lists()
        r["restore_http"] = reader.post(f"/api/checkpoints/{ids[0]}/restore")[0]
        reader.stop()
    finally:
        holder.close()
    r["storage_diff"] = tree_diff(before, tree(storage))
    nxt = Server(storage, work / name / "ctl-next")
    n = nxt.lists()
    n["restore_http"] = [nxt.post(f"/api/checkpoints/{i}/restore")[0] for i in ids]
    n["view"], n["catalog"] = read_ids(storage / VIEW), read_ids(storage / CATALOG)
    nxt.stop()
    checks = {"reader_locked": r["storage_state"] == "STORAGE_LOCKED", "reader_zero_diff": not r["storage_diff"],
              "reader_restore_409": r["restore_http"] == 409,
              "next_owner_lists_all": n["rest"] == sorted(ids) == n["status"],
              "next_owner_restores_all": n["restore_http"] == [200, 200],
              "view_equals_catalog": n["view"] == n["catalog"] == sorted(ids)}
    return {"ids": ids, "reader": r, "next_owner": n, "checks": checks, "pass": all(checks.values())}


def online_loss(work: Path) -> dict:
    storage, owner, ids = seeded(work, "V3_view_removed_while_owner_runs")
    (storage / VIEW).unlink()
    o = {"restore_old_http": owner.post(f"/api/checkpoints/{ids[0]}/restore")[0]}
    owner.post("/api/session/seek", {"row": 120})
    status, third = owner.post("/api/checkpoints")
    o["new_save_http"] = status
    o["lists_after_new_save"] = owner.lists()
    o["catalog_after_new_save"], o["view_after_new_save"] = read_ids(storage / CATALOG), read_ids(storage / VIEW)
    owner.stop()
    nxt = Server(storage, work / "V3_view_removed_while_owner_runs" / "ctl-next")
    o["after_restart"] = nxt.lists()
    o["after_restart_restore"] = [nxt.post(f"/api/checkpoints/{i}/restore")[0] for i in ids + [third["checkpoint_id"]]]
    nxt.stop()
    return {"ids": ids, "observation": o,
            "saves_survive_restart": o["after_restart_restore"] == [200, 200, 200]}


def main() -> int:
    work, outp = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    res = {"V1_view_removed_offline": offline_loss(work, "V1", VIEW),
           "V2_catalog_removed_offline": offline_loss(work, "V2", CATALOG),
           "V3_view_removed_while_owner_runs": online_loss(work)}
    outp.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
    for k, v in res.items():
        print(k, v.get("pass", v.get("saves_survive_restart")), v.get("checks", v.get("observation")))
    return 0 if res["V1_view_removed_offline"]["pass"] and res["V2_catalog_removed_offline"]["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
