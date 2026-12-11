"""STORAGE_LOCKED stop screen in real Chromium, using PR #11's unchanged stop.cjs.

Usage: python probe_locked_ui.py STOP_CJS WORK OUT_JSON  (QA_CHROMIUM / QA_PUPPETEER set)
"""
import json, os, shutil, subprocess, sys
from pathlib import Path
from harness import Server, tree, tree_diff

stop_cjs, work, out_path = Path(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(sys.argv[3])
shutil.rmtree(work, ignore_errors=True); work.mkdir(parents=True)
storage = work / "var"
owner = Server(storage, work / "ctl-owner")
out = {}
try:
    assert owner.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
    ids = []
    for row in (150, 250):
        assert owner.post("/api/session/seek", {"row": row})[0] == 200
        s, b = owner.post("/api/checkpoints", {})
        assert s == 200, b
        ids.append(b["checkpoint_id"])
    contender = Server(storage, work / "ctl-contender")
    try:
        state = contender.get("/api/system")[1]["revision_state"]
        out["contender_revision_state"] = state
        out["contender_lists"] = contender.lists()
        before = tree(storage)
        proc = subprocess.run(["node", str(stop_cjs), f"http://127.0.0.1:{contender.port}", "STORAGE_LOCKED",
                               state["reason"], str(work / "storage-locked.png")],
                              capture_output=True, text=True, timeout=300)
        out["stop_cjs_exit"] = proc.returncode
        out["stop_cjs_stdout"] = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else proc.stdout[-2000:]
        out["stop_cjs_stderr"] = proc.stderr[-2000:]
        out["storage_diff_after_browser"] = tree_diff(before, tree(storage))
        out["owner_still_lists"] = owner.lists()
    finally:
        contender.stop()
finally:
    owner.stop()
out["pass"] = (out.get("stop_cjs_exit") == 0 and out["storage_diff_after_browser"] == []
               and out["contender_lists"]["storage_state"] == "STORAGE_LOCKED")
out_path.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
print(json.dumps({k: out[k] for k in ("pass", "stop_cjs_exit", "storage_diff_after_browser")}, ensure_ascii=False))
print(json.dumps(out["stop_cjs_stdout"], ensure_ascii=False)[:800])
sys.exit(0 if out["pass"] else 1)
