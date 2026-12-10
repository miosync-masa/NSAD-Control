"""Observe Chromium after a revision loss during the startup recheck."""

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from concurrent_publication import api, route_check, serve
from nsad_control.app import create_app
from nsad_control.session import RevisionCounter


def pr12_probe(path):
    spec = importlib.util.spec_from_file_location("pr12_probe", path)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe


def run(directory, mode, browser_script, output, probe):
    checkpoint, actual = probe.seed(directory, mode)
    with probe.http(directory) as client:
        client.post(f"/api/checkpoints/{checkpoint}/restore").raise_for_status()
        route_check(client, mode)
        client.post("/api/checkpoints").raise_for_status()
    probe.artifacts(directory)
    initial = None
    steps = []

    def during_startup(frame, event, _arg):
        nonlocal initial
        if frame.f_code != RevisionCounter.cleanup_temporaries.__code__:
            return
        counter = frame.f_locals["self"]
        if event == "call":
            assert counter.storage == directory and counter._status == "HEALTHY"
            (directory / probe.COUNTER).unlink()
            initial = probe.snapshot(directory)
            steps.append("HEALTHY before recheck")
        elif event == "return":
            steps.append(counter._status)

    previous = sys.getprofile()
    sys.setprofile(during_startup)
    try:
        app = create_app(directory)
    finally:
        sys.setprofile(previous)

    with serve(app) as (_, client, _):
        base = str(client.base_url).rstrip("/")
        status = api(client, "/api/session")["revision_state"]
        assert status["status"] == "MISSING" and status["healthy"] is False
        assert steps == ["HEALTHY before recheck", "MISSING"]
        path = output.with_suffix(".png")
        args = [
            "node",
            str(browser_script),
            base,
            status["status"],
            status["reason"],
            str(path),
        ]
        browser = subprocess.run(
            args, capture_output=True, text=True, timeout=60, check=True
        )
        screen = json.loads(browser.stdout)
        assert screen["outbound_posts"] == 0 and all(screen["restore"])
        assert all(disabled for _, disabled in screen["locked"])
        assert initial is not None and probe.snapshot(directory) == initial
    return {
        "actual_seed_paths": actual,
        "startup_steps": steps,
        "status": status,
        "browser": screen,
        "same_storage_tree_after_chromium": probe.snapshot(directory) == initial,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr12_startup_probe", type=Path)
    parser.add_argument("pr11_browser", type=Path)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="nsad-final-stop-browser-") as tmp:
        result = run(
            Path(tmp),
            options.route,
            options.pr11_browser,
            options.output,
            pr12_probe(options.pr12_startup_probe),
        )
    assert result["same_storage_tree_after_chromium"]
    options.output.write_text(
        json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
