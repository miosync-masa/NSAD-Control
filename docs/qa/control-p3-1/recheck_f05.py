"""Call the unmodified Carbon #27 counterexample and check route eligibility separately."""
import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path

SHA256 = "da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("probe", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("route", choices=["Standard", "Optimized"])
    args = parser.parse_args()
    os.environ["NSAD_GATE1_PATH"] = args.route
    if hashlib.sha256(args.probe.read_bytes()).hexdigest() != SHA256:
        raise ValueError("unexpected Carbon probe")
    spec = importlib.util.spec_from_file_location("carbon", args.probe)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    args.work.mkdir(parents=True)
    catalog = probe.prepare_closure_catalog(args.work)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(catalog)
    with probe.make_client(args.work / "route-control") as api:
        api.post("/api/session/start", json={"scenario": "replay-closure"}).raise_for_status()
        meta = api.get("/api/session/meta").raise_for_status().json()
    paths = {k: meta["integrity"][k]["execution_path"] for k in ("core", "phase2")}
    if set(paths.values()) != {args.route}:
        raise RuntimeError(f"unexpected fallback: {paths}")
    result = asyncio.run(probe._run_f04_expanded_async(args.work, catalog))
    print(json.dumps({"probe_sha256": SHA256, "routes": paths, "result": result}, allow_nan=False, indent=2))
    return 0 if result["pass"] is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
