#!/usr/bin/env python3
"""Run the candidate's exact ENOSPC test payload on a private Docker tmpfs."""
from __future__ import annotations

import argparse
import ast
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "python:3.13.18-slim-bookworm"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = ast.parse((ROOT / "scripts/cp1_fault_injection_harness.py").read_text())
    test = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                and node.name == "_run_real_kernel_tmpfs_enospc_test")
    payload = next(node.value.value for node in test.body if isinstance(node, ast.Assign)
                   and any(isinstance(term, ast.Name) and term.id == "child_code" for term in node.targets))
    # Keep the original test and add an actual execution-route assertion immediately after start.
    line = '    assert c.post("/api/session/start", json={"scenario": "normal"}).status_code == 200\n'
    assert payload.count(line) == 1
    payload = payload.replace(line, line + '''
    meta = c.get("/api/session/meta").raise_for_status().json()
    routes = {name: item["execution_path"] for name, item in meta["integrity"].items()}
    assert routes == {name: os.environ["NSAD_GATE1_PATH"] for name in ("core", "phase2")}, routes
    print(json.dumps({"execution_paths": routes}), flush=True)
''')
    process = subprocess.run(
        [
            "docker", "run", "--rm", "--pull", "never", "--network", "none",
            "--mount", f"type=bind,src={ROOT},dst=/repo,readonly",
            "--tmpfs", "/cp1-tmpfs:size=6m",
            "--env", f"NSAD_GATE1_PATH={args.route}",
            "--env", "OPENBLAS_NUM_THREADS=1", "--env", "OMP_NUM_THREADS=1",
            "--env", "MKL_NUM_THREADS=1", "--env", "NUMBA_CACHE_DIR=/tmp/numba",
            "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "PYTHONPATH=/repo/.venv/lib/python3.13/site-packages",
            IMAGE, "python", "-c", payload, "/repo/backend", "/cp1-tmpfs",
        ],
        check=True, text=True, capture_output=True, timeout=120,
    )
    result = {"container_image": IMAGE, "mount": "dedicated 6 MiB tmpfs"}
    for line in process.stdout.splitlines():
        result.update(json.loads(line))
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
