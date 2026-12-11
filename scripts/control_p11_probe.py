"""Process-level Control-P1.1 probe. Run with the checkout's development venv."""
from __future__ import annotations

import argparse
import errno
import json
import multiprocessing
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "audit" / "control-p1-d33"
VIEW = Path("state/checkpoint-list.json")
CATALOG = Path("state/published-checkpoints.json")
START = "/api/session/start"
NORMAL = {"scenario": "normal"}
PHASES = ("intent", "revision", "complete")
STEPS = tuple(f"{stage}.{operation}" for stage in PHASES
              for operation in ("write", "file_fsync", "replace", "directory_fsync"))


def counter_worker(storage: Path, target: str, when: str, fault: str, output=None) -> None:
    """Trace the initial publication of a real RevisionCounter in a fresh process."""
    from nsad_control.persistence import PersistenceAbortedError, RevisionStateError
    from nsad_control.session import RevisionCounter

    counter = RevisionCounter(storage)
    initial = counter.describe()
    write, fsync, replace = os.write, os.fsync, os.replace
    files = {}
    replaced = None
    fired = False

    def boundary(name, phase):
        nonlocal fired
        if (name, phase) != (target, when):
            return
        fired = True
        if fault == "kill":
            os.kill(os.getpid(), signal.SIGKILL)
        raise OSError(getattr(errno, fault), name)

    def traced_write(fd, payload):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if path.parent != counter.path.parent:
            return write(fd, payload)
        if path.name.startswith(".bootstrap-revision-"):
            phase = "intent" if bytes(payload).startswith(b"initializing-") else "complete"
        elif path.name.startswith(".revision-"):
            phase = "revision"
        else:
            return write(fd, payload)
        files[path] = phase
        boundary(f"{phase}.write", "before")
        ret = write(fd, payload)
        boundary(f"{phase}.write", "after")
        return ret

    def traced_fsync(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if path in files:
            name = f"{files[path]}.file_fsync"
        elif path == counter.path.parent and replaced is not None:
            name = f"{replaced}.directory_fsync"
        else:
            return fsync(fd)
        boundary(name, "before")
        fsync(fd)
        boundary(name, "after")

    def traced_replace(src, dst, *args, **kwargs):
        nonlocal replaced
        phase = files.get(Path(src))
        if phase is None:
            return replace(src, dst, *args, **kwargs)
        boundary(f"{phase}.replace", "before")
        replace(src, dst, *args, **kwargs)
        replaced = phase
        boundary(f"{phase}.replace", "after")

    os.write, os.fsync, os.replace = traced_write, traced_fsync, traced_replace
    try:
        counter.require_healthy()
        rev = counter.next()
    except (PersistenceAbortedError, RevisionStateError) as error:
        result = {"outcome": getattr(error, "status", "ABORTED"), "fired": fired, "initial": initial}
    else:
        boundary("return", "before")
        result = {"outcome": "COMMITTED", "rev": rev, "fired": fired, "initial": initial}
    finally:
        os.write, os.fsync, os.replace = write, fsync, replace
    if output is None:
        print(json.dumps(result), flush=True)
    else:
        output.send(result)
    if result["outcome"] == "COMMITTED":
        boundary("return", "after")


def run_worker(storage, step="-", when="-", fault="-"):
    context = multiprocessing.get_context("fork")
    reader, writer = context.Pipe(duplex=False)
    worker = context.Process(target=counter_worker, args=(storage, step, when, fault, writer))
    try:
        worker.start()
        writer.close()
        worker.join(timeout=90)
        if worker.is_alive():
            worker.kill()
            worker.join()
            raise TimeoutError(step)
        if worker.exitcode not in (0, -signal.SIGKILL):
            raise RuntimeError(f"unexpected worker exit {worker.exitcode} at {step}")
        try:
            result = reader.recv()
        except EOFError:
            result = {}
        return {"returncode": worker.exitcode, **result}
    finally:
        reader.close()
        writer.close()


def bootstrap_matrix(work):
    matrix = [(step, at, "kill") for step in (*STEPS, "return") for at in ("before", "after")]
    matrix.extend((step, "before", error) for step in STEPS for error in ("EIO", "ENOSPC"))
    rows = []
    for step, when, fault in matrix:
        storage = work / f"{step}-{when}-{fault}"
        aborted = run_worker(storage, step, when, fault)
        cold = run_worker(storage)
        again = run_worker(storage)
        issued = aborted.get("rev")
        # The completed marker can survive a crash immediately before the response.
        # An already visible revision is conservatively consumed in that case too.
        after_replace = step == "revision.directory_fsync" or step.startswith("complete.")
        expected_error = "PERSISTENCE_INDETERMINATE" if after_replace else "ABORTED"
        valid = (aborted["returncode"] == -signal.SIGKILL if fault == "kill"
                 else aborted["fired"] and aborted["outcome"] == expected_error)
        rows.append({"step": step, "phase": when, "fault": fault, "interrupted": aborted,
                     "cold": cold, "again": again, "pass": valid and cold.get("rev") in (0, 1)
                     and (issued is None or cold["rev"] > issued) and again.get("rev") == cold["rev"] + 1})
    return rows


def execution_paths(server):
    status, meta = server.get("/api/session/meta")
    assert status == 200
    return {key: meta["integrity"][key]["execution_path"] for key in ("core", "phase2")}


def public_processes(work):
    sys.path.insert(0, str(AUDIT))
    from harness import Server, read_ids, tree, tree_diff
    from probe_view import seeded

    storage, owner, ids = seeded(work, "view-before-publication")
    saved_root = storage / "checkpoints"
    try:
        paths = execution_paths(owner)
        assert owner.post("/api/session/seek", {"row": 120})[0] == 200
        owner.set_rules([{"name": "before-view", "op": "replace", "path": VIEW.name,
                          "phase": "before", "action": "pause"}])
        request = owner.post_async("/api/checkpoints")
        owner.wait_reached("before-view")
        current = read_ids(storage / CATALOG)
        assert len(current) == 3 and set(ids) < set(current)
        assert read_ids(storage / VIEW) == sorted(ids)
        tree_before = tree(storage)
        rival = Server(storage, work / "view-rival")
        try:
            lists = rival.lists()
            checks = {"locked": lists["storage_state"] == "STORAGE_LOCKED",
                      "view_ab": lists["rest"] == lists["status"] == sorted(ids),
                      "restore_409": rival.post(f"/api/checkpoints/{ids[0]}/restore")[0] == 409,
                      "save_409": rival.post("/api/checkpoints")[0] == 409}
        finally:
            rival.stop()
        checks["no_rival_writes"] = not tree_diff(tree_before, tree(storage))
        owner.kill()
        request["thread"].join(10)
        checks["no_save_ack"] = "error" in request and "status" not in request
    finally:
        owner.stop()
    next_owner = Server(storage, work / "view-next")
    try:
        lists = next_owner.lists()
        checks["abc"] = (lists["rest"] == lists["status"] == read_ids(storage / VIEW)
                         == read_ids(storage / CATALOG) == current == sorted(p.name for p in saved_root.iterdir()))
        checks["restore_abc"] = [next_owner.post(f"/api/checkpoints/{cp}/restore")[0] for cp in current] == [200] * 3
    finally:
        next_owner.stop()
    return {"execution_paths": paths, "checks": checks, "pass": all(checks.values())}


def bootstrap_contender(work):
    sys.path.insert(0, str(AUDIT))
    from harness import Server, tree, tree_diff

    storage = work / "initialization"
    owner = Server(storage, work / "init-owner")
    try:
        owner.set_rules([{"name": "before-complete", "op": "replace", "path": ".revision-initialized",
                          "phase": "before", "skip": 1, "action": "pause"}])
        request = owner.post_async(START, NORMAL)
        owner.wait_reached("before-complete")
        before = tree(storage)
        rival = Server(storage, work / "init-rival")
        try:
            checks = {"locked": rival.lists()["storage_state"] == "STORAGE_LOCKED",
                      "start_409": rival.post(START, NORMAL)[0] == 409,
                      "save_409": rival.post("/api/checkpoints")[0] == 409}
        finally:
            rival.stop()
        checks["no_rival_writes"] = not tree_diff(before, tree(storage))
        owner.kill()
        request["thread"].join(10)
        checks["no_start_ack"] = "error" in request and "status" not in request
    finally:
        owner.stop()
    after = Server(storage, work / "init-next")
    try:
        checks["initializing"] = after.lists()["revision_status"] == "INITIALIZING"
        code, body = after.post(START, NORMAL)
        checks["first_rev_0"] = code == 200 and body["session"]["rev"] == 0
        paths = execution_paths(after)
    finally:
        after.stop()
    again = Server(storage, work / "init-again")
    try:
        code, body = again.post(START, NORMAL)
        checks["next_rev_1"] = code == 200 and body["session"]["rev"] == 1
    finally:
        again.stop()
    return {"execution_paths": paths, "checks": checks, "pass": all(checks.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    os.environ["PYTHONPATH"] = str(ROOT / "backend")
    sys.path.insert(0, str(ROOT / "backend"))
    # Preload code only. Each fork opens its own lease and reads the on-disk
    # counter independently. The HTTP cases below use cold exec and uvicorn.
    __import__("nsad_control.session")
    args.work.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    result = {"requested_route": os.environ.get("NSAD_GATE1_PATH"),
              "bootstrap_syscalls": bootstrap_matrix(args.work.resolve()),
              "publication_sigkill_and_contender": public_processes(args.work.resolve()),
              "bootstrap_sigkill_and_contender": bootstrap_contender(args.work.resolve())}
    result["pass"] = (all(case["pass"] for case in result["bootstrap_syscalls"])
                      and result["publication_sigkill_and_contender"]["pass"]
                      and result["bootstrap_sigkill_and_contender"]["pass"])
    if result["requested_route"] in ("Standard", "Optimized"):
        expected_paths = dict.fromkeys(("core", "phase2"), result["requested_route"])
        result["pass"] &= all(result[key]["execution_paths"] == expected_paths for key in (
            "publication_sigkill_and_contender", "bootstrap_sigkill_and_contender",
        ))
    result["seconds"] = round(time.monotonic() - start, 1)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        counter_worker(Path(sys.argv[2]), *sys.argv[3:])
    else:
        sys.exit(main())
