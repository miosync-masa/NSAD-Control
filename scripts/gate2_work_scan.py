"""Count how Gate 2 work and the current-frame Stage 2 reading relate, per scenario.

The allocator work of one processing call (``stage2_evaluations``, which includes
causal look-back) and the engine's zero-horizon ``realtime_stage2_ratio`` of the
current frame are different quantities.  This scan runs every synthetic scenario
through the real engine and counts the cases the UI must keep apart, including
the two the independent QA did not observe: work without a positive current-frame
value, a positive value without work in the same call, and exact zeros.

Usage: python scripts/gate2_work_scan.py [output.json]
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from nsad_control.observer import ENGINES  # noqa: E402
from nsad_control.scenarios import SCENARIOS  # noqa: E402
from nsad_control.session import Session  # noqa: E402


def scan(scenario: str) -> dict:
    with tempfile.TemporaryDirectory() as storage:
        session = Session.start(scenario, Path(storage))
        session.advance(session.rows + 1)
        route = session.host.integrity()[ENGINES[0]]["execution_path"]
        result: dict = {"rows": session.rows, "route": route}
        for name in ENGINES:
            counts = dict(observable=0, ratio_positive=0, ratio_exact_zero=0, ratio_negative=0,
                          work_positive=0, work_positive_ratio_zero=0, work_zero_ratio_positive=0,
                          work_zero_ratio_zero=0, work_underivable=0, retrospective_span_rows=0,
                          audit_work_positive=0, audit_flagged=0)
            examples: dict[str, list[int]] = {"work_positive_ratio_zero": [], "work_zero_ratio_positive": []}
            for record in session.records:
                if record["kind"] != "frame":
                    continue
                view = record[name]
                if any(e["type"] == "retrospective_span" and e.get("engine") == name for e in record["events"]):
                    counts["retrospective_span_rows"] += 1
                if not view["observable"]:
                    continue
                counts["observable"] += 1
                ratio = view["gate2"]["stage2_ratio"]
                work = view["gate2"]["stage2_evaluations"]
                audit = view["gate2"]["audit_evaluations"]
                counts["audit_work_positive"] += int(bool(audit))
                counts["audit_flagged"] += int(bool(view["gate2"]["audit_flagged"]))
                if ratio is not None:
                    counts["ratio_positive"] += int(ratio > 0)
                    counts["ratio_exact_zero"] += int(ratio == 0)
                    counts["ratio_negative"] += int(ratio < 0)
                if work is None:
                    counts["work_underivable"] += 1
                    continue
                counts["work_positive"] += int(work > 0)
                if work > 0 and ratio == 0:
                    counts["work_positive_ratio_zero"] += 1
                    examples["work_positive_ratio_zero"].append(record["row"])
                elif work == 0 and ratio is not None and ratio > 0:
                    counts["work_zero_ratio_positive"] += 1
                    examples["work_zero_ratio_positive"].append(record["row"])
                elif work == 0 and ratio == 0:
                    counts["work_zero_ratio_zero"] += 1
            result[name] = {"counts": counts, "first_rows": {k: v[:8] for k, v in examples.items()}}
        return result


def main() -> None:
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "qa" / "gate2_work_scan.json"
    report = {"scenarios": {scenario: scan(scenario) for scenario in SCENARIOS}}
    output.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({s: {e: r[e]["counts"] for e in ENGINES} for s, r in report["scenarios"].items()}, indent=1))


if __name__ == "__main__":
    main()
