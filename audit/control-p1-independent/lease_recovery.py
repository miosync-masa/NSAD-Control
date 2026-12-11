#!/usr/bin/env python3
"""Reuse immutable MVP oracles in a real-process Control-P1 lock and recovery test."""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operations", type=Path)
    parser.add_argument("stop_probe", type=Path)
    parser.add_argument("startup_probe", type=Path)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    legacy = load(args.operations, "mvp_operations")
    stop = load(args.stop_probe, "mvp_stop")
    startup = load(args.startup_probe, "mvp_startup")
    with TemporaryDirectory(prefix="cp1-lease-recovery-") as temporary:
        root = Path(temporary)
        storage = root / "storage"
        seed = stop.prepare(legacy.backend, storage, args.route)
        restored = stop.healthy(legacy.backend, storage, args.route, seed)

        with legacy.backend(storage, requested=args.route) as (winner, _):
            system = stop.call(winner, "/api/system")
            assert system["storage_state"]["status"] == "OWNED"
            before = startup.snapshot(storage)
            with legacy.backend(storage, requested=args.route) as (loser, _):
                state = stop.call(loser, "/api/session")["revision_state"]
                assert state["status"] == "STORAGE_LOCKED" and not state["healthy"]
                script = args.stop_probe.with_name("stop.cjs")
                screenshot = args.output.with_suffix(".png")
                chromium = subprocess.run(
                    ["node", str(script), str(loser.base_url), state["status"], state["reason"], str(screenshot)],
                    capture_output=True, text=True, check=True, timeout=60,
                )
                screen = json.loads(chromium.stdout)
                assert screen["outbound_posts"] == 0 and all(screen["restore"])
            unchanged = before == startup.snapshot(storage)
            assert unchanged
    args.output.write_text(json.dumps({
        "asserted_actual_engine_route": args.route,
        "healthy": restored,
        "locked": {"state": state, "screen": screen, "tree_unchanged": unchanged},
    }, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
