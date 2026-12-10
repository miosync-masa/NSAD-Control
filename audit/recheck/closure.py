"""Recheck save invariants using genuine synthetic demo members in disposable stores."""

import argparse
import copy
import hashlib
import hmac
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from nsad_control.app import create_app

KEY = Path("state/checkpoint-seal.key")


def local(storage):
    return TestClient(
        create_app(storage),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
    )


def get(client, path):
    return client.get(path).raise_for_status().json()


def post(client, path, **body):
    return client.post(path, json=body).raise_for_status().json()


def save_at(client, scenario, row):
    post(client, "/api/session/start", scenario=scenario)
    post(client, "/api/session/seek", row=row)
    return post(client, "/api/checkpoints")


def stable(client):
    return {
        "status": get(client, "/api/session"),
        "records": get(client, "/api/session/records")["records"],
        "control": get(client, "/api/session/control-log")["entries"],
    }


def summarise(reply):
    return {"http": reply.status_code, "detail": reply.json().get("detail")}


def restore(client, saved):
    return client.post(f"/api/checkpoints/{saved['checkpoint_id']}/restore")


def seal_fixture(manifest, storage):
    """Authenticate an auditor-controlled fixture using the documented manifest encoding."""
    key = (storage / KEY).read_bytes()
    body = {k: v for k, v in manifest.items() if k != "seal"}
    encoding = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "algorithm": "hmac-sha256",
        "key_id": hashlib.sha256(key).hexdigest()[:16],
        "mac": hmac.digest(key, encoding, "sha256").hex(),
    }


def mix(client, storage, row):
    base = save_at(client, "normal", row)
    post(client, "/api/session/seek", row=row + 32)
    expected = get(client, "/api/session/records")["records"][row : row + 32]
    foreign = save_at(client, "structural_deviation", row)
    assert foreign["stream"]["stream_digest"] != base["stream"]["stream_digest"]
    checkpoint = storage / "checkpoints" / base["checkpoint_id"]
    donor = storage / "checkpoints" / foreign["checkpoint_id"]
    file = checkpoint / "core.ckpt"
    manifest_file = checkpoint / "manifest.json"
    original_file = file.read_bytes()
    original_manifest = manifest_file.read_bytes()
    evidence = {}
    try:
        payload = (donor / file.name).read_bytes()
        manifest = copy.deepcopy(base)
        manifest["files"][file.name] = foreign["files"][file.name]
        assert (
            hashlib.sha256(payload).hexdigest()
            == manifest["files"][file.name]["sha256"]
        )
        prior = stable(client)
        file.write_bytes(payload)
        manifest_file.write_text(json.dumps(manifest))
        rejected = restore(client, base)
        evidence["without_reseal"] = summarise(rejected)
        evidence["without_reseal"]["state_unchanged"] = stable(client) == prior
        assert (
            rejected.status_code == 400 and "seal rejected" in rejected.json()["detail"]
        )
        manifest["seal"] = seal_fixture(manifest, storage)
        manifest_file.write_text(json.dumps(manifest))
        restored = restore(client, base)
        evidence["with_reseal"] = summarise(restored)
        if restored.is_success:
            post(client, "/api/session/seek", row=row + 32)
            tail = get(client, "/api/session/records")["records"][row : row + 32]
            changed = []
            for a, b in zip(expected, tail, strict=True):
                if a["core"] != b["core"]:
                    changed.append(
                        {
                            "row": a["row"],
                            "expected_core": a["core"],
                            "restored_core": b["core"],
                        }
                    )
            evidence["with_reseal"]["changed_core_frames_in_next_32"] = len(changed)
            evidence["with_reseal"]["first_difference"] = (
                changed[0] if changed else None
            )
        else:
            evidence["with_reseal"]["state_unchanged"] = stable(client) == prior
    finally:
        file.write_bytes(original_file)
        manifest_file.write_bytes(original_manifest)
    evidence["genuine_restore_after_fixture"] = restore(client, base).status_code
    return evidence, base


def metadata(client, storage, base):
    path = storage / "checkpoints" / base["checkpoint_id"] / "manifest.json"
    original = path.read_bytes()
    out = {}
    for label in (
        "resealed_payload_digest_mismatch",
        "member_entry_null",
        "member_entry_array",
    ):
        m = copy.deepcopy(base)
        if label == "resealed_payload_digest_mismatch":
            m["files"]["core.ckpt"]["nsad_payload_sha256"] = "0" * 64
        else:
            m["files"]["rates.pkl"] = None if label == "member_entry_null" else []
        m["seal"] = seal_fixture(m, storage)
        before = stable(client)
        try:
            path.write_text(json.dumps(m))
            out[label] = summarise(restore(client, base))
            out[label]["state_unchanged"] = stable(client) == before
        finally:
            path.write_bytes(original)
    return out


def stale_commands(client):
    old = post(client, "/api/session/start", scenario="normal")["session"]
    post(client, "/api/session/seek", row=30)
    new = post(client, "/api/session/seek", row=12)["session"]
    assert old["session_id"] == new["session_id"] and old["rev"] < new["rev"]
    before = stable(client)
    commands = (
        ("/api/session/play", {"speed": 2}),
        ("/api/session/pause", {}),
        ("/api/session/speed", {"speed": 32}),
        ("/api/session/seek", {"row": 10}),
        ("/api/session/comm-loss", {"active": True}),
        ("/api/checkpoints", {}),
    )
    results = {}
    for path, body in commands:
        reply = client.post(
            path, json={**body, "session_id": old["session_id"], "rev": old["rev"]}
        )
        results[path] = {
            "http": reply.status_code,
            "snapshot_unchanged": stable(client) == before,
        }
    accepted = post(
        client,
        "/api/session/speed",
        speed=32,
        rev=new["rev"],
        session_id=new["session_id"],
    )
    assert accepted["playback"]["speed"] == 32
    return {
        "old_revision": old["rev"],
        "new_revision": new["rev"],
        "rejections": results,
        "current_revision_accepted": True,
    }


def interrupted_child(storage, marker):
    """Pause at first key allocation on a fresh store so the parent can SIGKILL."""
    from nsad_control import checkpoints
    from nsad_control.session import Session

    session = Session.start("normal", storage)
    session.advance(30)
    random = checkpoints.os.urandom

    def at_first_key(size):
        key = storage / KEY
        if size == 32 and key.is_file() and key.stat().st_size == 0:
            marker.write_text("key inode created before key bytes were written")
            signal.pause()
        return random(size)

    checkpoints.os.urandom = at_first_key
    session.save_checkpoint()


def key_interruption(storage, marker):
    child = subprocess.Popen(
        [sys.executable, __file__, "--key-child", str(storage), str(marker)]
    )
    try:
        deadline = time.monotonic() + 30
        while not marker.exists():
            if child.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("first-key hook not reached")
            time.sleep(0.05)
    finally:
        child.kill()
        assert child.wait(timeout=15) == -signal.SIGKILL
    key = storage / KEY
    out = {
        "stage": marker.read_text(),
        "key_size_after_kill": key.stat().st_size,
        "key_mode": oct(stat.S_IMODE(key.stat().st_mode)),
    }
    with local(storage) as fresh:
        out["published_checkpoints_on_restart"] = get(fresh, "/api/checkpoints")[
            "checkpoints"
        ]
        post(fresh, "/api/session/start", scenario="normal")
        out["manual_save_after_restart"] = summarise(fresh.post("/api/checkpoints"))
        advanced = fresh.post("/api/session/seek", json={"row": 201})
        out["forward_seek_through_first_auto_save"] = summarise(advanced)
        out["published_status_head"] = get(fresh, "/api/session")["session"]["head"]
        out["records_head"] = get(fresh, "/api/session/records")["head"]
    return out


def recheck(root, route):
    storage = root / "sessions"
    with local(storage) as client:
        post(client, "/api/session/start", scenario="normal")
        integrity = get(client, "/api/session/meta")["integrity"]
        actual_routes = {
            name: entry["execution_path"] for name, entry in integrity.items()
        }
        assert actual_routes == {"core": route, "phase2": route}
        previous, base = mix(client, storage, 110)
        title = {
            "route": actual_routes,
            "previous_row110": previous,
            "metadata": metadata(client, storage, base),
            "mutators": stale_commands(client),
        }
        title["fresh_key_mode"] = oct(stat.S_IMODE((storage / KEY).stat().st_mode))
        title["initial_prefix_row3"], _ = mix(client, storage, 3)
    title["interrupted_first_key"] = key_interruption(
        root / "interruption", root / "marker"
    )
    return title


if __name__ == "__main__":
    if sys.argv[1] == "--key-child":
        interrupted_child(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("route", choices=["Standard", "Optimized"])
        parser.add_argument("output", type=Path)
        args = parser.parse_args()
        assert os.environ.get("NSAD_GATE1_PATH") == args.route
        with tempfile.TemporaryDirectory(prefix="control-recheck-") as tmp:
            evidence = recheck(Path(tmp), args.route)
        args.output.write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n"
        )
        print(json.dumps(evidence, indent=2, ensure_ascii=False))
