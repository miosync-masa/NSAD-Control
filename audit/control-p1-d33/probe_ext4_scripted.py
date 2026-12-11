"""ENOSPC on real ext4 while a forward seek crosses the scripted save at row 360: how is the miss surfaced?"""
import json, shutil, sys
from pathlib import Path
from harness import Server
from probe_ext4 import fill

MNT = Path(sys.argv[1]).resolve(); OUT = Path(sys.argv[2])
root = MNT / "scripted-enospc"; shutil.rmtree(root, ignore_errors=True); root.mkdir()
srv = Server(root / "var", root / "ctl")
out = {}
try:
    assert srv.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
    assert srv.post("/api/session/seek", {"row": 120})[0] == 200
    fill(MNT / "ballast-scripted", 0)
    s, b = srv.post("/api/session/seek", {"row": 380})
    out["seek_status"] = s
    out["seek_detail"] = b if s != 200 else {k: b["session"].get(k) for k in ("row", "rev")}
    log = srv.get("/api/session/control-log")[1]
    out["control_tail"] = (log.get("entries", []) if isinstance(log, dict) else [])[-8:]
    sess = srv.get("/api/session")[1]
    out["lists"] = srv.lists()
    out["session_flags"] = {k: sess.get(k) for k in sess if any(t in k for t in ("storage", "persist", "warning", "error", "notice"))}
finally:
    srv.stop()
    (MNT / "ballast-scripted").unlink(missing_ok=True)
OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
print(json.dumps(out, ensure_ascii=False)[:3000])
