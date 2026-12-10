"""Re-check of 0fa389f: checkpoints saved after backward seeks restore and resume exactly.

For every scenario a session goes forward and back several times (backward
seeks with and without an auto-checkpoint base, a backward seek to row 0, a
repeated backward seek, a forward seek past the earlier head, an operator
outage across a backward seek).  After every move it saves a checkpoint and
restores it in a new session object.  Each restore must be accepted, give the
live head, timeline, state and control log, and -- resumed for 37 rows next to
the live session -- produce the same rows and state (wall-clock fields aside).

Usage: ``python scripts/qa2_rewind_scan.py OUT.json``.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

from nsad_control.checkpoints import state_fingerprint
from nsad_control.jsonsafe import dumps
from nsad_control.scenarios import SCENARIOS
from nsad_control.session import Session

RESUME = 37


def comparable(record: dict) -> str:
    return dumps({k: v for k, v in record.items() if k not in ("returned_wall_utc", "latency_ms")})


def moves(rows: int) -> list[tuple[str, int]]:
    head = min(310, rows - 60)
    return [("seek", head), ("seek", head - 60), ("seek", head - 90), ("seek", 0), ("seek", 45),
            ("comm_loss_on", 0), ("seek", 80), ("seek", 50), ("comm_loss_off", 0),
            ("seek", head + 1), ("seek", head - 60)]


def probe(session: Session, storage: Path) -> dict:
    saved = session.save_checkpoint()
    outcome = {"row": session.next_row, "rev": session.rev,
               "max_logged_row": max(e["row"] for e in session.control_log)}
    try:
        restored = Session.restore(saved["checkpoint_id"], storage)
    except Exception as exc:  # noqa: BLE001 - recorded, the scan reports it as a failure
        return {**outcome, "accepted": False, "reason": f"{type(exc).__name__}: {exc}"}
    outcome["accepted"] = True
    outcome["same_head_timeline_state"] = (
        restored.next_row == session.next_row
        and [comparable(r) for r in restored.records] == [comparable(r) for r in session.records]
        and state_fingerprint(restored.host) == state_fingerprint(session.host))
    live_log = [e for e in session.control_log if e["type"] != "checkpoint_saved" or e["checkpoint_id"]
                != saved["checkpoint_id"]]
    outcome["same_control_history"] = restored.control_log[:len(live_log)] == live_log
    # resume the live session and the restored one side by side (the next move starts from there)
    steps = min(RESUME, session.rows - session.next_row)
    session.advance(steps)
    restored.advance(steps)
    outcome["resumed_rows_equal"] = (
        [comparable(r) for r in restored.records] == [comparable(r) for r in session.records]
        and state_fingerprint(restored.host) == state_fingerprint(session.host))
    return outcome


def main(out: Path) -> int:
    report: dict = {"scenarios": {}, "failures": []}
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="nsad-rewind-scan-") as tmp:
        storage = Path(tmp)
        for scenario in SCENARIOS:
            session = Session.start(scenario, storage)
            results = []
            for move, row in moves(session.rows):
                if move == "seek":
                    session.seek(row)
                else:
                    session.set_comm_loss(move == "comm_loss_on")
                result = {"move": move, "target": row, **probe(session, storage)}
                results.append(result)
                ok = result["accepted"] and all(result[key] for key in (
                    "same_head_timeline_state", "same_control_history", "resumed_rows_equal"))
                if not ok:
                    report["failures"].append({"scenario": scenario, **result})
            report["scenarios"][scenario] = results
    report["probes"] = sum(len(v) for v in report["scenarios"].values())
    report["after_backward_seek"] = sum(1 for v in report["scenarios"].values() for r in v
                                        if r["max_logged_row"] > r["row"])
    report["seconds"] = round(time.monotonic() - started, 1)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{report['probes']} probes ({report['after_backward_seek']} behind an earlier head), "
          f"{len(report['failures'])} failures, {report['seconds']} s")
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
