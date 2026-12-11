#!/usr/bin/env python3
"""Run the original fault harness with a readiness barrier for its B7 subprocesses."""
from __future__ import annotations

import runpy
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: fault_ready.py OUTPUT.json")
    real_popen = subprocess.Popen

    def start_with_ready(command, *positional, **options):
        is_backend = command[1:3] == ["-m", "nsad_control"] and "--port" in command
        if not is_backend:
            return real_popen(command, *positional, **options)
        port = command[command.index("--port") + 1]
        backend = real_popen(command, *positional, **options)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and backend.poll() is None:
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as response:
                    if response.status == 200:
                        return backend
            except (URLError, TimeoutError):
                time.sleep(0.1)
        if backend.poll() is None:
            backend.kill()
            backend.wait(timeout=10)
        raise RuntimeError(f"B7 backend on port {port} did not start. Exit: {backend.returncode}")

    subprocess.Popen = start_with_ready
    try:
        runpy.run_path(str(ROOT / "scripts/cp1_fault_injection_harness.py"), run_name="__main__")
    finally:
        subprocess.Popen = real_popen


if __name__ == "__main__":
    main()
