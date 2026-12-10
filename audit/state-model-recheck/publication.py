"""Check scripted save publication directly after seek without a manual save."""

import argparse
import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from nsad_control.app import create_app
from revision_recovery import operate, read, verify_route


def inventory(client, status):
    public = read(client, "/api/checkpoints")["checkpoints"]
    latest = read(client, "/api/session")
    assert status["checkpoints"] == latest["checkpoints"] == public
    assert all(item["kind"] == "scripted" for item in public)
    return public


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=("Standard", "Optimized"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with (
        tempfile.TemporaryDirectory(prefix="nsad-checkpoint-publication-") as directory,
        TestClient(
            create_app(Path(directory)),
            base_url="http://127.0.0.1:8765",
            client=("127.0.0.1", 50000),
        ) as client,
    ):
        operate(client, "/api/session/start", scenario="checkpoint_restart")
        verify_route(client, args.route)
        ahead = operate(client, "/api/session/seek", row=700)
        initial = inventory(client, ahead)
        assert len(initial) == 1 and initial[0]["position"]["next_row"] == 360
        operate(client, f"/api/checkpoints/{initial[0]['checkpoint_id']}/restore")
        operate(client, "/api/session/seek", row=700)
        rewind = operate(client, "/api/session/seek", row=380)
        published = inventory(client, rewind)
        created = [item for item in published if item not in initial]
        assert len(created) == 1 and created[0]["position"]["next_row"] == 360
        assert rewind["seek"]["method"] == "epoch_start_full_replay"
        assert created[0]["rev"] == rewind["session"]["rev"]
        result = {
            "route": args.route,
            "first_seek_head": ahead["session"]["head"],
            "rewind_head": rewind["session"]["head"],
            "checkpoint_count_before_rewind": len(initial),
            "checkpoint_count_after_rewind": len(published),
            "immediately_listed_scripted_row": created[0]["position"]["next_row"],
            "seek_response_and_both_GET_inventories_equal": True,
            "manual_saves": 0,
        }
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
