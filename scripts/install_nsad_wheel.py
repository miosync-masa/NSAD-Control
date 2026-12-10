#!/usr/bin/env python3
"""Install the pinned NSAD wheel into the current interpreter, hash-checked.

Run with the backend virtual environment's interpreter after
``scripts/build_nsad_wheel.py``.  pip records the verified SHA-256 in the
distribution's ``direct_url.json`` (PEP 610), which the backend re-checks at
start-up together with every installed file listed in the wheel's RECORD.
Runtime dependencies come from ``backend/requirements.lock``, so this step
installs the wheel alone (``--no-deps``).
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = json.loads((ROOT / "deploy" / "nsad_pin.json").read_text(encoding="utf-8"))


def main() -> int:
    wheel = ROOT / "vendor" / "nsad" / PIN["wheel_filename"]
    if not wheel.is_file():
        raise SystemExit(f"{wheel} not found: run scripts/build_nsad_wheel.py first")
    line = f"{PIN['distribution']} @ {wheel.resolve().as_uri()} --hash=sha256:{PIN['wheel_sha256']}\n"
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as handle:
        handle.write(line)
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--force-reinstall",
                    "--require-hashes", "-r", handle.name], check=True)
    Path(handle.name).unlink()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
