"""Process orchestration helpers for the independent D-33 audit (no product code imported)."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PYTHON = sys.executable
EXCLUDED = {"latency_ms", "returned_wall_utc"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """One backend OS process (faultsrv.py) on its own port."""

    def __init__(self, storage: Path, ctl: Path, rules: list[dict] | None = None, *, cwd: Path | None = None,
                 env: dict | None = None):
        self.storage, self.ctl = Path(storage), Path(ctl)
        self.ctl.mkdir(parents=True, exist_ok=True)
        (self.ctl / "rules.json").write_text(json.dumps(rules or []))
        self.port = free_port()
        self.log = open(self.ctl / f"server-{self.port}.log", "w")
        self.proc = subprocess.Popen(
            [PYTHON, str(HERE / "faultsrv.py"), str(self.storage), str(self.port), str(self.ctl)],
            stdout=self.log, stderr=subprocess.STDOUT, cwd=cwd, env={**os.environ, **(env or {})})
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited {self.proc.returncode}: {(self.ctl / f'server-{self.port}.log').read_text()[-2000:]}")
            try:
                if self.get("/api/health")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.1)
        raise RuntimeError("server did not start")

    @property
    def pid(self) -> int:
        return self.proc.pid

    def set_rules(self, rules: list[dict]) -> None:
        tmp = self.ctl / "rules.json.tmp"
        tmp.write_text(json.dumps(rules))
        os.replace(tmp, self.ctl / "rules.json")

    def request(self, method: str, path: str, body=None, timeout: float = 600):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw.decode(errors="replace")

    def get(self, path: str, **k):
        return self.request("GET", path, **k)

    def post(self, path: str, body=None, **k):
        return self.request("POST", path, body, **k)

    def post_async(self, path: str, body=None) -> dict:
        box: dict = {}

        def run():
            try:
                box["status"], box["body"] = self.post(path, body)
            except Exception as exc:  # connection dropped by SIGKILL etc.
                box["error"] = f"{type(exc).__name__}: {exc}"
        box["thread"] = threading.Thread(target=run, daemon=True)
        box["thread"].start()
        return box

    def wait_reached(self, name: str, timeout: float = 300) -> None:
        marker = self.ctl / f"reached-{name}"
        deadline = time.monotonic() + timeout
        while not marker.exists():
            if self.proc.poll() is not None:
                raise RuntimeError(f"server died before {name}")
            if time.monotonic() > deadline:
                raise TimeoutError(name)
            time.sleep(0.01)

    def release(self, name: str, action: str = "ok") -> None:
        (self.ctl / f"release-{name}").write_text(action)

    def kill(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.proc.pid, signal.SIGKILL)
        self.proc.wait(30)
        self.log.close()

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(60)
            except subprocess.TimeoutExpired:
                self.kill()
                return
        self.log.close()

    def trace(self) -> list[dict]:
        path = self.ctl / f"trace-{self.pid}.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def lists(self) -> dict:
        rest = self.get("/api/checkpoints")[1]["checkpoints"]
        status = self.get("/api/session")[1]
        return {"rest": sorted(c["checkpoint_id"] for c in rest),
                "status": sorted(c["checkpoint_id"] for c in status.get("checkpoints", [])),
                "storage_state": status.get("storage_state", {}).get("status"),
                "revision_status": status.get("revision_state", {}).get("status"),
                "revision_healthy": status.get("revision_state", {}).get("healthy")}


class LockHolder:
    """A process that holds the storage directory flock, so a reader starts as STORAGE_LOCKED."""

    def __init__(self, storage: Path):
        code = ("import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY)\n"
                "fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)\nprint('locked',flush=True)\ntime.sleep(3600)\n")
        self.proc = subprocess.Popen([PYTHON, "-c", code, str(storage)], stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline().strip() == "locked"

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait()


def tree(root: Path) -> dict:
    """Content snapshot: relative path -> (type, inode, size, mtime_ns, sha256)."""
    root = Path(root)
    out: dict = {}
    if not os.path.lexists(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            st = os.lstat(p)
            rel = str(p.relative_to(root))
            if os.path.islink(p):
                out[rel] = ["link", st.st_ino, os.readlink(p)]
            elif p.is_dir():
                out[rel] = ["dir", st.st_ino, st.st_mtime_ns]
            else:
                out[rel] = ["file", st.st_ino, st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()]
    st = os.lstat(root)
    out["."] = ["root", st.st_ino, st.st_mtime_ns]
    return out


def tree_diff(a: dict, b: dict) -> list:
    keys = sorted(set(a) | set(b))
    return [[k, a.get(k), b.get(k)] for k in keys if a.get(k) != b.get(k)]


def flock_inodes(pid: int) -> list[int]:
    """Inodes on which ``pid`` holds a FLOCK, from /proc/locks."""
    found = []
    for line in Path("/proc/locks").read_text().splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[1] == "FLOCK" and parts[4] == str(pid):
            found.append(int(parts[5].split(":")[2]))
    return found


def read_ids(path: Path):
    try:
        return sorted(json.loads(Path(path).read_text())["published"])
    except (OSError, ValueError, KeyError):
        return None


def comparable_records(records: list[dict]) -> str:
    return hashlib.sha256(json.dumps([{k: v for k, v in r.items() if k not in EXCLUDED} for r in records],
                                     sort_keys=True).encode()).hexdigest()
