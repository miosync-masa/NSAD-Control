"""A real NSAD-Control backend process with syscall-level fault points (independent audit).

Usage: python faultsrv.py STORAGE PORT CTL_DIR

* Serves ``create_app(STORAGE)`` with uvicorn on 127.0.0.1:PORT (a real OS process,
  so contenders, SIGKILL and restarts are process boundaries, not threads).
* Traces every ``os.fsync`` (with the resolved path of the descriptor),
  ``os.replace`` and ``os.rename`` to CTL_DIR/trace-<pid>.jsonl.
* Fault rules are read from CTL_DIR/rules.json on every hooked call, so the driver
  can arm a fault while the process runs.  A rule is a dict:
    {"name": str, "op": "fsync"|"replace"|"rename"|"save_return",
     "path": exact real path (fsync) or destination basename (replace/rename),
     "parent": optional destination parent basename (rename),
     "phase": "before"|"after", "action": "pause"|"eio"|"enospc",
     "after": optional event ("replace:<name>", "fsync:<path>", "rename-parent:<dir>") that must
              have happened in this process after "armed_at" (CLOCK_MONOTONIC ns, set by the driver),
     "skip": let this many matching calls pass first (default 0),
     "count": how many times (default 1, -1 = always)}
  ``pause`` writes CTL_DIR/reached-<name> and waits for CTL_DIR/release-<name>; the
  release file may contain "eio" to fail the call after the pause.
The product code is not modified: only os-level functions and one coroutine are wrapped.
"""
from __future__ import annotations

import asyncio
import errno
import json
import os
import sys
import threading
import time
from pathlib import Path

STORAGE, PORT, CTL = Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])
CTL.mkdir(parents=True, exist_ok=True)
TRACE = CTL / f"trace-{os.getpid()}.jsonl"
_lock = threading.Lock()
_fired: dict[str, int] = {}
_events: dict[str, int] = {}
_real_fsync, _real_replace, _real_rename = os.fsync, os.replace, os.rename


def _trace(op: str, **fields) -> None:
    line = json.dumps({"t": time.monotonic_ns(), "pid": os.getpid(), "op": op, **fields}) + "\n"
    with _lock:
        fd = os.open(TRACE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)


def _rules() -> list[dict]:
    try:
        return json.loads((CTL / "rules.json").read_text())
    except (OSError, ValueError):
        return []


def _apply(op: str, phase: str, key: str, parent: str | None = None) -> None:
    for rule in _rules():
        if rule.get("op") != op or rule.get("phase", "before") != phase or rule.get("path") != key:
            continue
        if rule.get("parent") is not None and rule["parent"] != parent:
            continue
        if rule.get("after") and _events.get(rule["after"], -1) <= rule.get("armed_at", -1):
            continue
        name = rule["name"]
        with _lock:
            seen = _fired.get("seen:" + name, 0) + 1
            _fired["seen:" + name] = seen
            if seen <= rule.get("skip", 0):
                continue
            used = _fired.get(name, 0)
            limit = rule.get("count", 1)
            if limit != -1 and used >= limit:
                continue
            _fired[name] = used + 1
        action = rule.get("action", "pause")
        _trace("fault", name=name, action=action, key=key, phase=phase)
        if action == "pause":
            (CTL / f"reached-{name}").write_text(str(os.getpid()))
            release = CTL / f"release-{name}"
            while not release.exists():
                time.sleep(0.01)
            action = release.read_text().strip() or "ok"
        if action == "eio":
            raise OSError(errno.EIO, f"injected EIO at {name}")
        if action == "enospc":
            raise OSError(errno.ENOSPC, f"injected ENOSPC at {name}")


def _fd_path(fd: int) -> str:
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return "?"


def fsync(fd):
    path = _fd_path(fd)
    _apply("fsync", "before", path)
    try:
        _real_fsync(fd)
    except OSError as exc:
        _trace("fsync", path=path, ok=False, errno=exc.errno)
        raise
    _trace("fsync", path=path, ok=True)
    _events[f"fsync:{path}"] = time.monotonic_ns()
    _apply("fsync", "after", path)


def replace(src, dst, *a, **k):
    name = os.path.basename(os.fspath(dst))
    _apply("replace", "before", name)
    _real_replace(src, dst, *a, **k)
    _trace("replace", src=os.fspath(src), dst=os.path.realpath(os.fspath(dst)))
    _events[f"replace:{name}"] = time.monotonic_ns()
    _apply("replace", "after", name)


def rename(src, dst, *a, **k):
    dst_s = os.fspath(dst)
    name, parent = os.path.basename(dst_s), os.path.basename(os.path.dirname(dst_s))
    _apply("rename", "before", name, parent)
    _real_rename(src, dst, *a, **k)
    _trace("rename", src=os.fspath(src), dst=os.path.realpath(dst_s))
    _events[f"rename:{parent}/{name}"] = _events[f"rename-parent:{parent}"] = time.monotonic_ns()
    _apply("rename", "after", name, parent)


os.fsync, os.replace, os.rename = fsync, replace, rename

import uvicorn  # noqa: E402

from nsad_control.app import create_app  # noqa: E402
from nsad_control.runner import Runner  # noqa: E402

_orig_save = Runner.save_checkpoint


async def _save(self, *args, **kwargs):
    result = await _orig_save(self, *args, **kwargs)
    _events["save_return"] = time.monotonic_ns()
    await asyncio.to_thread(_apply, "save_return", "before", "response")
    return result


Runner.save_checkpoint = _save

app = create_app(STORAGE)
_trace("ready", storage=str(STORAGE))
uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning", lifespan="on")
