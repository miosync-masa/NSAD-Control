"""Re-audit C01, second layer: the audit's member mixes, re-sealed with the storage key.

The independent re-audit copies a genuine member (and its manifest entry) from
another save into the row-110 checkpoint.  The seal refuses those copies.  This
script models the stronger case of someone who also holds the storage's seal key:
after each copy it re-hashes the member and *re-seals* the manifest, so only the
decoded state can refuse it.  It runs the same mixes as the re-audit harness
(earlier position: row 100; other stream: ``structural_deviation`` at row 110)
through the HTTP API and records the status, the reason and whether the running
session was left unchanged.

Usage:  python scripts/qa2_resealed_mix.py OUT.json   (from the repository root,
with the project venv; storage is a fresh temporary directory).
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from nsad_control import checkpoints as ck
from nsad_control.app import create_app
from nsad_control.observer import sha256_file

MEMBERS = ("rates.pkl", "core.ckpt", "phase2.ckpt", "timeline.jsonl")


def _save(client: TestClient, scenario: str, rows: list[int]) -> list[dict]:
    client.post("/api/session/start", json={"scenario": scenario}).raise_for_status()
    saved = []
    for row in rows:
        client.post("/api/session/seek", json={"row": row}).raise_for_status()
        saved.append(client.post("/api/checkpoints", json={}).raise_for_status().json())
    return saved


def main(out: Path) -> int:
    storage = Path(tempfile.mkdtemp(prefix="qa2-resealed-"))
    result: dict = {"storage_is_fresh_temporary": True, "mixes": {}}
    try:
        with TestClient(create_app(storage), base_url="http://127.0.0.1:8765",
                        client=("127.0.0.1", 50000)) as client:
            before, base = _save(client, "normal", [100, 110])
            (foreign,) = _save(client, "structural_deviation", [110])
            root = storage / "checkpoints"
            target = root / base["checkpoint_id"]
            original = {name: (target / name).read_bytes() for name in (*MEMBERS, "manifest.json")}
            client.post("/api/session/start", json={"scenario": "load_switch"}).raise_for_status()
            client.post("/api/session/seek", json={"row": 57}).raise_for_status()
            running = client.get("/api/session").json()["session"]
            for label, donor in (("earlier", before), ("other_stream", foreign)):
                for member in MEMBERS:
                    for name, data in original.items():
                        (target / name).write_bytes(data)
                    shutil.copyfile(root / donor["checkpoint_id"] / member, target / member)
                    manifest = json.loads((target / "manifest.json").read_text())
                    manifest["files"][member] = dict(donor["files"][member], sha256=sha256_file(target / member),
                                                     bytes=(target / member).stat().st_size)
                    manifest["seal"] = ck.seal_manifest(manifest, ck.seal_key(storage))
                    (target / "manifest.json").write_text(json.dumps(manifest))
                    response = client.post(f"/api/checkpoints/{base['checkpoint_id']}/restore")
                    detail = response.json().get("detail") if response.status_code != 200 else None
                    result["mixes"][f"{label}_{member.split('.')[0]}"] = {
                        "resealed": True, "http": response.status_code, "detail": detail,
                        "running_state_unchanged": client.get("/api/session").json()["session"] == running,
                    }
            for name, data in original.items():
                (target / name).write_bytes(data)
            genuine = client.post(f"/api/checkpoints/{base['checkpoint_id']}/restore")
            result["genuine_restore_http"] = genuine.status_code
    finally:
        shutil.rmtree(storage, ignore_errors=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    refused = all(m["http"] == 400 and m["running_state_unchanged"] for m in result["mixes"].values())
    print(json.dumps({"all_mixes_refused": refused, "genuine_restore_http": result["genuine_restore_http"]}))
    return 0 if refused and result["genuine_restore_http"] == 200 else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
