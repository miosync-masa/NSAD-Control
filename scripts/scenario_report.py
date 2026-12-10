#!/usr/bin/env python3
"""Run every demo scenario end to end (no UI) and print what the engines reported.

    .venv/bin/python scripts/scenario_report.py [--json out.json]

The output is the engines' own results on the deterministic synthetic plant; it is
what docs/demo_scenarios.md describes and what the UI shows for the same scenario.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from nsad_control.jsonsafe import dumps  # noqa: E402
from nsad_control.scenarios import SCENARIOS  # noqa: E402
from nsad_control.session import Session  # noqa: E402


def report(scenario_id: str, storage: Path) -> dict:
    session = Session.start(scenario_id, storage)
    records = session.advance(10**9)
    mechanisms: dict[str, collections.Counter] = {"core": collections.Counter(), "phase2": collections.Counter()}
    notifications: dict[str, list[dict]] = {"core": [], "phase2": []}
    for record in records:
        for event in record["events"]:
            if event["type"] == "decision" and event["channel"] == "realtime":
                mechanisms[event["engine"]][event["record"]["primary_mechanism"]] += 1
                if event["emits_notification"]:
                    notifications[event["engine"]].append({
                        "returned_row": record["row"], "start_row": event["start"]["row"],
                        "mechanism": event["record"]["primary_mechanism"], "action": event["record"]["action"]})
    described = session.describe()
    return {
        "scenario": scenario_id,
        "rows": session.rows,
        "stream_digest": session.stream_digest,
        "tallies": described["tallies"],
        "incidents": described["incidents"],
        "realtime_mechanisms": {k: dict(v) for k, v in mechanisms.items()},
        "notifications": notifications,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        results = [report(sid, Path(tmp)) for sid in SCENARIOS]
    for r in results:
        t = r["tallies"]
        print(f"== {r['scenario']}  rows={r['rows']}  lost={t['rows_lost']}  digest={r['stream_digest'][:12]}")
        for engine in ("core", "phase2"):
            e = t[engine]
            print(f"   {engine:6s} status={e['status']} notifications={e['notifications']} "
                  f"mechanisms={r['realtime_mechanisms'][engine]}")
            for n in r["notifications"][engine][:6]:
                print(f"          notify start_row={n['start_row']} returned_row={n['returned_row']} "
                      f"{n['mechanism']} / {n['action']}")
        print(f"   incidents={ {k: v['incident_count'] for k, v in r['incidents'].items()} }")
    if args.json:
        args.json.write_text(dumps(results) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
