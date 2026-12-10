"""Check whether the runtime turns a reported wheel-identity failure into a start gate.

Run exclusively with the interpreter of a disposable README install. The NSAD
module files are untouched. The PEP 610 metadata is restored on all exits.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from operations import backend, request


def exercise():
    dist = importlib.metadata.distribution("lambda3-detector")
    receipt = next(
        entry.locate() for entry in dist.files if entry.name == "direct_url.json"
    )
    original = receipt.read_bytes()
    modified = json.loads(original)
    modified["archive_info"] = {
        "hash": "sha256=" + "0" * 64,
        "hashes": {"sha256": "0" * 64},
    }
    with TemporaryDirectory(prefix="control-pin-audit-") as storage:
        try:
            receipt.write_text(json.dumps(modified))
            with backend(Path(storage)) as (client, _):
                status = request(client, "GET", "/api/system")["nsad"]
                assert status["status"] == "WHEEL_HASH_DIFFERS_FROM_PIN"
                response = client.post(
                    "/api/session/start", json={"scenario": "normal"}
                )
                return {
                    "system_status": status["status"],
                    "record_verified": status["installed_files"]["verified"],
                    "session_start_http": response.status_code,
                }
        finally:
            receipt.write_bytes(original)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--disposable-install", action="store_true", required=True)
    args = parser.parse_args()
    evidence = exercise()
    args.output.write_text(json.dumps(evidence, indent=2) + "\n")
    print(evidence)
