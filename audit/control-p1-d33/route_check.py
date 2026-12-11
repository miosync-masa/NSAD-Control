import json, sys, tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from nsad_control.app import create_app
with tempfile.TemporaryDirectory() as d, TestClient(create_app(Path(d)), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
    c.post("/api/session/start", json={"scenario": "normal"})
    meta = c.get("/api/session/meta").json()
    print(json.dumps({k: {kk: v.get(kk) for kk in ("execution_path", "requested_path", "selected_path", "fallback", "reason") if kk in v} for k, v in meta["integrity"].items()}, ensure_ascii=False))
    print(json.dumps({k: v for k, v in meta["integrity"]["core"].items() if "path" in k or "cpu" in k.lower() or "fallback" in k.lower()}, ensure_ascii=False)[:1500])
