"""Re-check C01, no false refusals: genuine checkpoints equal a replay of their stream.

For every scenario, a session advances to many rows (every STEP rows, plus rows 3
and 110 and the end).  At each one this checks, bit for bit (``state_fingerprint``):

* the live host equals a replay of the stream from the epoch start, and the live
  timeline equals the replayed records (wall-clock fields aside);
* a checkpoint saved there passes the whole acceptance, including the
  same-stream replay check, and restores to exactly the live state.

It also covers an operator-simulated outage and a session that was restored and
then continued.  Usage: ``python scripts/qa2_replay_scan.py STEP OUT.json``.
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


def comparable(record: dict) -> str:
    return dumps({k: v for k, v in record.items() if k not in ("returned_wall_utc", "latency_ms")})


def check(session: Session) -> dict:
    row = session.next_row
    host, records = session.replay(row)
    result = {"live_equals_replay": state_fingerprint(host) == state_fingerprint(session.host),
              "timeline_equals_replay": [comparable(r) for r in session.records[:row]]
              == [comparable(r) for r in records]}
    if not session.finished:
        saved = session.save_checkpoint()
        try:
            restored = Session.restore(saved["checkpoint_id"], session.storage)
            result["restore_accepted"] = True
            result["restored_equals_live"] = state_fingerprint(restored.host) == state_fingerprint(session.host)
        except Exception as exc:  # noqa: BLE001 - recorded as a false refusal
            result["restore_accepted"] = False
            result["refusal"] = str(exc)
    return result


def main(step: int, out: Path) -> int:
    started = time.time()
    samples: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="qa2-replay-") as tmp:
        for name in SCENARIOS:
            session = Session.start(name, Path(tmp) / name)
            for row in sorted(set(range(0, session.rows + 1, step)) | {3, 110, session.rows}):
                session.advance(row - session.next_row)
                samples[f"{name}@{session.next_row}"] = check(session)
        session = Session.start("normal", Path(tmp) / "operator")
        session.advance(150)
        session.set_comm_loss(True)
        session.advance(40)
        session.set_comm_loss(False)
        session.advance(30)
        samples["normal+operator_outage@220"] = check(session)
        restored = Session.restore(session.control_log[-1]["checkpoint_id"], Path(tmp) / "operator")
        restored.advance(77)
        samples["normal+operator_outage+restored_continued@297"] = check(restored)
    failures = {key: value for key, value in samples.items()
                if not all(v for k, v in value.items() if k != "refusal")}
    summary = {"step": step, "samples": len(samples), "failures": len(failures),
               "seconds": round(time.time() - started, 1), "failed": failures, "samples_detail": samples}
    out.write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps({k: summary[k] for k in ("step", "samples", "failures", "seconds")}))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]), Path(sys.argv[2])))
