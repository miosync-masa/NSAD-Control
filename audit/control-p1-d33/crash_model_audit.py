#!/usr/bin/env python3
"""Independent audit of the developer's volatile-loss (power-loss) crash model.

Usage: python crash_model_audit.py CANDIDATE_REPO WORK_DIR OUT_JSON

The script reuses only the developer's data structure ``VolatileStorageCrashModel``
(imported unchanged from ``scripts/cp1_fault_injection_harness.py``).  Tracing,
milestones, crash-image variants and acceptance checks are written here:

* Tracing: os.mkdir/open/close/fsync/rename/replace/link/unlink and shutil.rmtree,
  as in the developer's model, so the base variant must reproduce its counts.
* Milestones: start (rev0), scripted save at 360, backward seek response (rev1,
  a revision returned to the client but not tied to a save - absent from the
  developer's list) and the manual save (rev1).
* Variants per traced operation boundary:
    base         durable entries, durable data            (developer's first image)
    dev_reorder  plus every non-dot volatile entry         (developer's second image)
    dir_subset   one directory's volatile entry table in full (dot names, removals)
    writeback    durable entries, all unsynced file data reached the device
    torn         durable entries, unsynced data cut in half
* Dedup soundness: unique states counted with the developer's key
  (tree digest, number of completed milestones) and with a stricter key that also
  includes file modes; equal counts mean no distinct recovery states were merged.
* Checks per image (no relaxation of the developer's checks):
    false refusal   every completed milestone: storage healthy, last_rev >= its rev,
                    its checkpoint listed
    false accept    every listed checkpoint restores with 200, restore issues
                    rev > every completed milestone rev, listed ids were created
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

CAND = Path(sys.argv[1]).resolve()
WORK = Path(sys.argv[2]).resolve()
OUT = Path(sys.argv[3])
sys.path.insert(0, str(CAND / "backend"))
sys.path.insert(0, str(CAND / "scripts"))

import cp1_fault_injection_harness as dev  # noqa: E402  (unchanged developer module)
from fastapi.testclient import TestClient  # noqa: E402
from nsad_control.app import create_app  # noqa: E402

Model = dev.VolatileStorageCrashModel


def client_for(storage: Path) -> TestClient:
    return TestClient(create_app(storage), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))


def trace_session(live_parent: Path):
    storage = live_parent / "var"
    model = Model(live_parent)
    real = dict(mkdir=os.mkdir, open=os.open, close=os.close, fsync=os.fsync, rename=os.rename,
                replace=os.replace, link=os.link, unlink=os.unlink, rmtree=shutil.rmtree)
    fd_path: dict[int, Path] = {}

    def absorb_dir(d: Path):
        if model._rel_parts(d) is None or not d.is_dir():
            return
        model.on_mkdir(d)
        for c in d.iterdir():
            if c.is_file():
                model.on_write_file(c, c.read_bytes())

    def t_mkdir(p, mode=0o777, *a, **k):
        r = real["mkdir"](p, mode, *a, **k)
        model.on_mkdir(Path(p), mode)
        return r

    def t_open(p, flags, mode=0o777, *a, **k):
        fd = real["open"](p, flags, mode, *a, **k)
        fd_path[fd] = Path(p)
        if flags & os.O_CREAT and Path(p).is_file():
            model.on_write_file(Path(p), Path(p).read_bytes(), mode & 0o777)
        return fd

    def t_close(fd):
        p = fd_path.pop(fd, None)
        if p is not None and p.is_file():
            parts = model._rel_parts(p)
            if parts:
                ino = model._resolve_volatile(parts)
                cur = p.read_bytes()
                if ino is None or model.inodes[ino].volatile_bytes != cur:
                    model.on_write_file(p, cur)
        real["close"](fd)

    def t_fsync(fd):
        real["fsync"](fd)
        p = fd_path.get(fd)
        if p is None:
            return
        if p.is_file():
            parts = model._rel_parts(p)
            if parts:
                ino = model._resolve_volatile(parts)
                cur = p.read_bytes()
                if ino is None:
                    model.on_write_file(p, cur)
                else:
                    model.inodes[ino].volatile_bytes = cur
        elif p.is_dir():
            absorb_dir(p)
        model.on_fsync_path(p)

    def t_rename(s, d, *a, **k):
        sp = Path(s)
        if sp.is_dir():
            absorb_dir(sp)
        elif sp.is_file():
            parts = model._rel_parts(sp)
            if parts and model._resolve_volatile(parts) is None:
                model.on_write_file(sp, sp.read_bytes())
        r = real["rename"](s, d, *a, **k)
        model.on_rename(Path(s), Path(d))
        return r

    def t_replace(s, d, *a, **k):
        sp = Path(s)
        if sp.is_file():
            parts = model._rel_parts(sp)
            if parts and model._resolve_volatile(parts) is None:
                model.on_write_file(sp, sp.read_bytes())
        r = real["replace"](s, d, *a, **k)
        model.on_rename(Path(s), Path(d))
        return r

    def t_link(s, d, *a, **k):
        r = real["link"](s, d, *a, **k)
        model.on_link(Path(s), Path(d))
        return r

    def t_unlink(p, *a, **k):
        r = real["unlink"](p, *a, **k)
        model.on_unlink_or_rmtree(Path(p))
        return r

    def t_rmtree(p, *a, **k):
        r = real["rmtree"](p, *a, **k)
        model.on_unlink_or_rmtree(Path(p))
        return r

    milestones: list[dict] = []
    created_ids: set[str] = set()
    os.mkdir, os.open, os.close, os.fsync = t_mkdir, t_open, t_close, t_fsync
    os.rename, os.replace, os.link, os.unlink, shutil.rmtree = t_rename, t_replace, t_link, t_unlink, t_rmtree
    try:
        with client_for(storage) as c:
            r = c.post("/api/session/start", json={"scenario": "checkpoint_restart"})
            assert r.status_code == 200, r.text
            rev0 = r.json()["session"]["rev"]
            milestones.append(dict(idx=len(model.snapshots) - 1, name="start_rev0", ckpt=None, rev=rev0))
            r = c.post("/api/session/seek", json={"row": 410})
            assert r.status_code == 200, r.text
            sid = c.get("/api/checkpoints").json()["checkpoints"][0]["checkpoint_id"]
            created_ids.add(sid)
            milestones.append(dict(idx=len(model.snapshots) - 1, name="scripted_360", ckpt=sid, rev=rev0))
            r = c.post("/api/session/seek", json={"row": 220})
            assert r.status_code == 200, r.text
            rev1 = r.json()["session"]["rev"]
            assert rev1 > rev0
            milestones.append(dict(idx=len(model.snapshots) - 1, name="seek220_rev1_returned", ckpt=None, rev=rev1))
            r = c.post("/api/checkpoints", json={})
            assert r.status_code == 200, r.text
            mid = r.json()["checkpoint_id"]
            created_ids.add(mid)
            milestones.append(dict(idx=len(model.snapshots) - 1, name="manual_220", ckpt=mid, rev=rev1))
    finally:
        os.mkdir, os.open, os.close, os.fsync = real["mkdir"], real["open"], real["close"], real["fsync"]
        os.rename, os.replace, os.link = real["rename"], real["replace"], real["link"]
        os.unlink, shutil.rmtree = real["unlink"], real["rmtree"]
    return model, milestones, created_ids


def dirs_with_pending_entries(table, root_ino):
    out = []
    names: dict[int, str] = {}

    def walk(ino, seen, path):
        node = table[ino]
        if node.kind != "dir" or ino in seen:
            return
        seen.add(ino)
        names[ino] = path
        if node.entries_volatile != node.entries_durable:
            out.append(ino)
        for name, child in list(node.entries_durable.items()) + list(node.entries_volatile.items()):
            walk(child, seen, f"{path}/{name}" if path else name)

    walk(root_ino, set(), "")
    PATHS.update(names)
    return out


PATHS: dict[int, str] = {}


def listing(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) + ("/" if p.is_dir() else f" ({p.stat().st_size}B)")
                  for p in root.rglob("*")) if root.exists() else []


def materialize(table, root_ino, target: Path, *, entries="durable", subset_dir=None, data="durable"):
    def file_bytes(node):
        if data == "durable" or node.durable_bytes == node.volatile_bytes:
            return node.durable_bytes
        if data == "writeback":
            return node.volatile_bytes
        if data == "torn":
            return node.volatile_bytes[: len(node.volatile_bytes) // 2]
        raise ValueError(data)

    def emit(ino, cur: Path, depth=0):
        node = table[ino]
        if entries == "dir_subset" and ino == subset_dir:
            ents = dict(node.entries_volatile)
        else:
            ents = dict(node.entries_durable)
            if entries == "dev_reorder":
                for k, v in node.entries_volatile.items():
                    if not k.startswith("."):
                        ents[k] = v
        for name, child_ino in ents.items():
            child = table[child_ino]
            dest = cur / name
            if child.kind == "dir":
                dest.mkdir(parents=True, exist_ok=True)
                os.chmod(dest, child.mode)
                emit(child_ino, dest, depth + 1)
            else:
                dest.write_bytes(file_bytes(child))
                os.chmod(dest, child.mode)

    target.mkdir(parents=True, exist_ok=True)
    emit(root_ino, target)


def tree_key(root: Path, with_modes: bool) -> str:
    h = hashlib.sha256()
    if not root.exists():
        return h.hexdigest()
    for cur, dirs, files in os.walk(root):
        dirs.sort()
        files.sort()
        rel = os.path.relpath(cur, root)
        h.update(f"D:{rel}".encode())
        if with_modes:
            h.update(f":{stat.S_IMODE(os.lstat(cur).st_mode):o}".encode())
        h.update(b"\n")
        for fn in files:
            fp = Path(cur) / fn
            h.update(f"F:{os.path.relpath(fp, root)}:".encode())
            if with_modes:
                h.update(f"{stat.S_IMODE(os.lstat(fp).st_mode):o}:".encode())
            h.update(hashlib.sha256(fp.read_bytes()).digest())
    return h.hexdigest()


def check_image(storage: Path, completed: list[dict], created: set[str]) -> dict:
    res = {"healthy": None, "listed": [], "violations": [], "restores": 0}
    with client_for(storage) as c:
        sysstate = c.get("/api/system").json()["revision_state"]
        res["healthy"] = sysstate["healthy"]
        res["status"] = sysstate.get("status")
        listed = [x["checkpoint_id"] for x in c.get("/api/checkpoints").json()["checkpoints"]]
        res["listed"] = listed
        for cid in listed:
            if cid not in created:
                res["violations"].append(f"listed unknown checkpoint {cid}")
        if sysstate["healthy"]:
            for cid in listed:
                r = c.post(f"/api/checkpoints/{cid}/restore")
                if r.status_code != 200:
                    res["violations"].append(f"listed {cid} not restorable: {r.status_code} {r.text[:160]}")
                    continue
                res["restores"] += 1
                new_rev = r.json()["session"]["rev"]
                for m in completed:
                    if new_rev <= m["rev"]:
                        res["violations"].append(f"revision reuse: issued {new_rev} <= {m['name']} rev {m['rev']}")
        if completed:
            if not sysstate["healthy"]:
                res["violations"].append(f"committed storage unhealthy: {sysstate.get('status')}")
            else:
                mx = max(m["rev"] for m in completed)
                if (sysstate.get("last_rev") or 0) < mx:
                    res["violations"].append(f"last_rev {sysstate.get('last_rev')} < committed {mx}")
                for m in completed:
                    if m["ckpt"] and m["ckpt"] not in listed:
                        res["violations"].append(f"committed {m['ckpt']} ({m['name']}) not listed")
    return res


def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    t0 = time.monotonic()
    model, milestones, created = trace_session(WORK / "live")
    dev_milestone_idx = {m["idx"] for m in milestones if m["name"] != "seek220_rev1_returned"}
    snaps = model.snapshots
    variants: dict[str, dict] = {}
    seen: dict[tuple, dict] = {}
    failures: list[dict] = []
    dev_keys, strict_keys = set(), set()
    unique_states: list[dict] = []
    base_trees: list[tuple[int, str]] = []
    dev_key_by_variant = {"base": set(), "dev_reorder": set()}
    n = 0

    def run(variant, idx, table, **kw):
        nonlocal n
        completed = [m for m in milestones if m["idx"] <= idx]
        dev_completed = [m for m in completed if m["idx"] in dev_milestone_idx]
        img = WORK / f"img{n}"
        n += 1
        materialize(table, model.root_ino, img, **kw)
        st = img / "var"
        k_dev = (tree_key(st, False), len(dev_completed))
        k_strict = (tree_key(st, True), tuple(m["name"] for m in completed))
        v = variants.setdefault(variant, {"images": 0, "unique": 0, "unhealthy_uncommitted": 0, "failures": 0})
        v["images"] += 1
        if variant == "base" and (not base_trees or base_trees[-1][1] != k_dev[0]):
            base_trees.append((idx, k_dev[0]))
        if variant in dev_key_by_variant:
            dev_keys.add(k_dev)
            strict_keys.add((k_strict[0], len(dev_completed)))
        if k_strict in seen:
            shutil.rmtree(img, ignore_errors=True)
            return
        v["unique"] += 1
        r = check_image(st, completed, created)
        if not r["healthy"]:
            r["tree"] = listing(st)
        seen[k_strict] = r
        unique_states.append({"variant": variant, "snapshot": idx, "op": snaps[idx][0],
                              "subset_dir": PATHS.get(kw.get("subset_dir")) if kw.get("subset_dir") else None,
                              "completed": [m["name"] for m in completed], "tree": r.get("tree"),
                              "healthy": r["healthy"], "status": r.get("status"), "listed": r["listed"],
                              "restores": r["restores"], "violations": r["violations"]})
        if not r["healthy"] and not completed:
            v["unhealthy_uncommitted"] += 1
        if r["violations"]:
            v["failures"] += 1
            failures.append({"variant": variant, "snapshot": idx, "op": snaps[idx][0], "subset_dir": kw.get("subset_dir"),
                             "completed": [m["name"] for m in completed], **r})
        shutil.rmtree(img, ignore_errors=True)

    for idx, (label, table) in enumerate(snaps):
        run("base", idx, table)
        run("dev_reorder", idx, table, entries="dev_reorder")
        for d in dirs_with_pending_entries(table, model.root_ino):
            run("dir_subset", idx, table, entries="dir_subset", subset_dir=d)
        run("writeback", idx, table, data="writeback")
        run("torn", idx, table, data="torn")

    out = {
        "traced_operations": len(snaps),
        "milestones": [{k: m[k] for k in ("idx", "name", "ckpt", "rev")} for m in milestones],
        "developer_variants_images": variants["base"]["images"] + variants["dev_reorder"]["images"],
        "developer_key_unique_states": len(dev_keys),
        "strict_key_unique_states_same_images": len(strict_keys),
        "dedup_merged_distinct_states": len(strict_keys) != len(dev_keys),
        "variants": variants,
        "base_durable_tree_transitions": [{"snapshot": i, "op": snaps[i][0]} for i, _ in base_trees],
        "unique_states": unique_states,
        "failures": failures,
        "seconds": round(time.monotonic() - t0, 1),
        "pass": not failures,
    }
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({k: out[k] for k in out if k not in ("failures", "unique_states", "base_durable_tree_transitions")}, ensure_ascii=False))
    for f in failures[:15]:
        print("FAIL", f["variant"], f["snapshot"], f["op"], f["completed"], f["violations"][:3])
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
