"""Observe restore after a legitimate backward seek, using the public HTTP API."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from nsad_control.app import create_app


def request(client, path, body=None, *, post=False):
    response = client.post(path, json=body) if post else client.get(path)
    assert response.status_code == 200, (path, response.status_code, response.text)
    return response.json()


def snapshot(client):
    return {
        "session": request(client, "/api/session")["session"],
        "records": request(client, "/api/session/records")["records"],
        "control": request(client, "/api/session/control-log")["entries"],
    }


def observe(client, route, steps):
    request(client, "/api/session/start", {"scenario": "normal"}, post=True)
    meta = request(client, "/api/session/meta")
    paths = {name: item["execution_path"] for name, item in meta["integrity"].items()}
    assert paths == {"core": route, "phase2": route}
    for row in steps:
        outcome = request(client, "/api/session/seek", {"row": row}, post=True)
        assert outcome["session"]["head"] == row
    checkpoint = request(client, "/api/checkpoints", post=True)
    before = snapshot(client)
    assert before["session"]["head"] == steps[-1]
    assert [item["row"] for item in before["records"]] == list(range(steps[-1]))
    advertised = request(client, "/api/checkpoints")["checkpoints"]
    assert checkpoint["checkpoint_id"] in [item["checkpoint_id"] for item in advertised]
    response = client.post(f"/api/checkpoints/{checkpoint['checkpoint_id']}/restore")
    assert response.status_code in (200, 400), response.text
    after = snapshot(client)
    if response.status_code == 400:
        assert after == before, "refusal changed the active session"
    else:
        assert after["records"] == before["records"], (
            "successful restore changed the timeline"
        )
        assert after["session"]["head"] == steps[-1]
    return {
        "route": paths,
        "seek_steps": steps,
        "saved_row": checkpoint["position"]["next_row"],
        "save_http": 200,
        "listed_after_save": True,
        "restore_http": response.status_code,
        "restore_detail": response.json().get("detail"),
        "active_snapshot_unchanged_on_refusal": after == before
        if response.status_code == 400
        else None,
        "pre_restore_control": [
            {key: item.get(key) for key in ("type", "index", "row", "rev")}
            for item in before["control"]
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    assert os.environ["NSAD_GATE1_PATH"] == options.route
    with (
        tempfile.TemporaryDirectory(prefix="control-rewind-qa-") as directory,
        TestClient(
            create_app(Path(directory)),
            base_url="http://127.0.0.1:8765",
            client=("127.0.0.1", 50000),
        ) as client,
    ):
        result = {
            "forward_to_250": observe(client, options.route, [250]),
            "backward_to_250": observe(client, options.route, [310, 250]),
            "forward_past_previous_head": observe(
                client, options.route, [310, 250, 311]
            ),
        }
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
