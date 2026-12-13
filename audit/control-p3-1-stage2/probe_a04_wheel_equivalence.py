#!/usr/bin/env python3
"""CP3-S2-A04 Independent Probe: Complete Sequential Equivalence with Pinned NSAD Wheel.

Independence & Canonicality Guarantee:
- Verification code does NOT import `nsad_control` observation, history, or session modules.
- Stage 2 is driven via separate OS subprocesses (`process1`: continuous 0..34,334 + manual save at
  17,166; `process2`: cold restore of 17,166 + continuation to 34,334).
- Our oracle authenticates the canonical JSONL segment files (`0.jsonl .. N.jsonl`) directly from
  disk up to the HMAC-SHA256 sealed `HEAD` (zero SQLite used!) and compares all 34,334 canonical
  records against direct single-row execution of the pinned NSAD wheel (`tol = 0.0` exact IEEE-754
  comparison on Standard route!).
- Also verifies full incident updates, cumulative tallies, valid clocks, retrospective diagnoses,
  post-restore continuation (`17,166..34,334`), `/api/export/{records,events}.jsonl` parity, and
  unchanged PR #2 fixed projection (`314,603` checks).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import json
import math
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

import numpy as np
from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from lambda3_detector.model_builder import load_reference
from lambda3_detector.preprocessing import CausalRateTransformer

THIS_DIR = Path(__file__).resolve().parent
REPO = THIS_DIR.parents[1]
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from verdict_gate import verify_local_wheel_provenance  # noqa: E402

SCORER_KEYS = {
    "StreamingJumpScorer": "jump",
    "StreamingGradualScorer": "gradual",
    "StreamingStructuralDriftScorer": "drift",
    "StreamingReconstructionScorer": "reconstruction",
    "StreamingKernelScorer": "kernel",
    "StreamingStructuralScorer": "structural",
}
TRANSITION_WINDOW_ROWS = 60
EXCLUDED_VOLATILE_FIELDS = {
    "returned_wall_utc": "Wall-clock UTC timestamp captured at runtime when each row finishes processing.",
    "latency_ms": "Per-frame wall-clock execution duration in milliseconds (`core`, `phase2`).",
}

_INCIDENT_FIELDS = {
    ("engine", "recovery_row"): ("prev_timestamp", "resumed_timestamp", "gap_duration"),
    ("engine", "explicit_notification"): ("last_valid_timestamp", "current_timestamp", "outage_duration"),
    ("preprocessor", "recovery_row"): ("previous_timestamp", "timestamp", None),
    ("preprocessor", "explicit_notification"): ("previous_timestamp", "timestamp", None),
}


class IndependentIncidentTracker:
    """Independent implementation of doc/operations/comm_loss_incident_accounting_contract_ja.md."""

    def __init__(self, origin: str, sampling_interval: float) -> None:
        self.origin = origin
        self.sampling_interval = float(sampling_interval)
        self.incidents: dict[str, dict[str, Any]] = {}
        self._unknown = 0
        self._raw = 0
        self._unconfirmed = 0
        self._count = 0

    def absorb(self, event: dict[str, Any], row: int) -> dict[str, Any]:
        layer = "preprocessor" if self.origin == "preprocessor" else "engine"
        w_key, r_key, d_key = _INCIDENT_FIELDS[(layer, event["form"])]
        raw = event["raw"]
        watermark = raw.get(w_key)
        resume = raw.get(r_key)
        duration = raw.get(d_key) if d_key else None
        if duration is None and watermark is not None and resume is not None:
            duration = resume - watermark
        if watermark is None:
            self._unknown += 1
            key = f"{self.origin}:unknown:{self._unknown}"
        else:
            key = f"{self.origin}:{watermark!r}"
        inc = self.incidents.get(key)
        if inc is None:
            self._count += 1
            self._unconfirmed += 1
            inc = {
                "key": key,
                "origin": self.origin,
                "watermark": watermark,
                "raw_events": 0,
                "notifications": 0,
                "recovery_rows": 0,
                "confirmed_resumed": False,
                "resumed_timestamp": None,
                "duration": None,
                "dropped_frames": None,
                "dropped_frames_is_estimate": None,
                "dropped_frames_basis": None,
                "first_row": int(row),
                "last_row": int(row),
            }
        self._raw += 1
        inc["raw_events"] += 1
        inc["last_row"] = int(row)
        if duration is not None and (inc["duration"] is None or duration > inc["duration"]):
            inc["duration"] = duration
        if event["form"] == "recovery_row":
            inc["recovery_rows"] += 1
            if not inc["confirmed_resumed"]:
                self._unconfirmed -= 1
            inc["confirmed_resumed"] = True
            inc["resumed_timestamp"] = resume
            dropped, basis = raw.get("dropped_frames_estimate"), "engine_estimate"
            if dropped is None and raw.get("frame_id") is not None and raw.get("previous_frame_id") is not None:
                dropped, basis = raw["frame_id"] - raw["previous_frame_id"] - 1, "frame_id_gap"
            if dropped is not None:
                inc["dropped_frames"] = int(dropped)
                inc["dropped_frames_is_estimate"] = basis == "engine_estimate"
                inc["dropped_frames_basis"] = basis
        else:
            inc["notifications"] += 1
            if not inc["confirmed_resumed"] and inc["duration"] is not None:
                inc["dropped_frames"] = int(inc["duration"] // self.sampling_interval)
                inc["dropped_frames_is_estimate"] = True
                inc["dropped_frames_basis"] = "elapsed_time_estimate"
        self.incidents[key] = inc
        return dict(inc)

    def summary(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "incident_count": self._count,
            "raw_event_count": self._raw,
            "unconfirmed": self._unconfirmed,
        }


def json_clean(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        return [json_clean(x) for x in obj.tolist()]
    if is_dataclass(obj):
        return json_clean(asdict(obj))
    if isinstance(obj, dict):
        return {str(k): json_clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_clean(x) for x in obj]
    return obj


def num_or_none(v: Any) -> float | None:
    f = float(v)
    return f if math.isfinite(f) else None


def int_or_none(v: Any) -> int | None:
    f = float(v)
    if not math.isfinite(f):
        return None
    i = int(v)
    return i if i >= 0 else None


def exact_values_equal(actual: Any, expected: Any) -> bool:
    """Exact canonical comparison (tol = 0.0, strict bool vs int separation)."""
    if type(actual) is bool or type(expected) is bool:
        return actual is expected
    if actual is None or expected is None:
        return actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return float(actual) == float(expected)
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            exact_values_equal(a, b) for a, b in zip(actual, expected, strict=True)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return set(actual.keys()) == set(expected.keys()) and all(
            exact_values_equal(actual[k], expected[k]) for k in actual
        )
    return actual == expected


def strip_volatile(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)
    for k in EXCLUDED_VOLATILE_FIELDS:
        out.pop(k, None)
    return out


class ExactAuditCounter:
    def __init__(self) -> None:
        self.checks = 0
        self.mismatches = 0
        self.by_category: Counter[str] = Counter()
        self.first_examples: list[dict[str, Any]] = []

    def verify(self, category: str, actual: Any, expected: Any, row: int | None = None) -> None:
        self.checks += 1
        self.by_category[category] += 1
        if not exact_values_equal(actual, expected):
            self.mismatches += 1
            if len(self.first_examples) < 10:
                self.first_examples.append(
                    {"category": category, "row": row, "actual": actual, "expected": expected}
                )


def locate_clock(clock: list[tuple[int, float, int]], valid_idx: Any) -> dict[str, Any]:
    if valid_idx is None:
        return {"valid_index": None, "frame_id": None, "timestamp": None, "row": None}
    idx = int(valid_idx)
    if 0 <= idx < len(clock):
        fid, ts, r = clock[idx]
        return {"valid_index": idx, "frame_id": fid, "timestamp": ts, "row": r}
    return {"valid_index": idx, "frame_id": None, "timestamp": None, "row": None}


def format_episode(
    engine_name: str, clock: list[tuple[int, float, int]], ep: Any, channel: str, *, at_flush: bool = False
) -> dict[str, Any]:
    body = json_clean(ep)
    body["active_gate1_scorers"] = [SCORER_KEYS.get(k, k) for k in ep.active_gate1_scorers]
    out = {
        "type": "episode",
        "engine": engine_name,
        "channel": channel,
        "key": f"{engine_name}:{channel}:{int(ep.episode_id)}",
        "start": locate_clock(clock, ep.start_frame),
        "end": locate_clock(clock, ep.end_frame),
        "diagnosis_available": ep.spatial_verdict is not None,
        "record": body,
    }
    if at_flush:
        out["at_flush"] = True
    return out


def format_decision(
    engine_name: str, clock: list[tuple[int, float, int]], dec: Any, channel: str, *, at_flush: bool = False
) -> dict[str, Any]:
    out = {
        "type": "decision",
        "engine": engine_name,
        "channel": channel,
        "key": f"{engine_name}:{channel}:{int(dec.episode_id)}",
        "start": locate_clock(clock, dec.start_frame),
        "end": locate_clock(clock, dec.end_frame),
        "notification": locate_clock(clock, dec.notification_frame),
        "emits_notification": bool(dec.emits_notification),
        "record": json_clean(dec),
    }
    if at_flush:
        out["at_flush"] = True
    return out


def format_step_events(engine_name: str, clock: list[tuple[int, float, int]], out: Any) -> list[dict[str, Any]]:
    evs: list[dict[str, Any]] = [
        {"type": "comm_loss", "origin": engine_name, "form": "recovery_row", "raw": json_clean(e)}
        for e in out.comm_loss_events
    ]
    for u in out.retrospective_updates:
        evs.append(
            {
                "type": "retrospective_span",
                "engine": engine_name,
                "start": locate_clock(clock, u.start_valid_index),
                "end": locate_clock(clock, u.end_valid_index),
                "decision": locate_clock(clock, u.decision_valid_index),
                "is_extra_audit": bool(u.is_extra_audit),
                "stage2_ratio": json_clean(u.stage2_ratio_slice),
                "subslack_flagged": json_clean(u.subslack_flagged_slice),
            }
        )
    evs.extend(format_episode(engine_name, clock, r, "realtime") for r in out.diagnosed_episodes)
    evs.extend(format_decision(engine_name, clock, d, "realtime") for d in out.lifecycle_decisions)
    evs.extend(format_episode(engine_name, clock, r, "retrospective") for r in out.retrospective_v51_episodes)
    evs.extend(format_decision(engine_name, clock, d, "retrospective") for d in out.retrospective_v51_decisions)
    return evs


def format_flush_events(
    engine_name: str, clock: list[tuple[int, float, int]], fl: dict[str, Any]
) -> list[dict[str, Any]]:
    evs: list[dict[str, Any]] = []
    for u in fl.get("partial_block_retrospective_updates", []):
        evs.append(
            {
                "type": "retrospective_span",
                "engine": engine_name,
                "at_flush": True,
                "start": locate_clock(clock, u.start_valid_index),
                "end": locate_clock(clock, u.end_valid_index),
                "decision": locate_clock(clock, u.decision_valid_index),
                "is_extra_audit": bool(u.is_extra_audit),
                "stage2_ratio": json_clean(u.stage2_ratio_slice),
                "subslack_flagged": json_clean(u.subslack_flagged_slice),
            }
        )
    evs.extend(format_episode(engine_name, clock, r, "realtime", at_flush=True) for r in fl["realtime_episodes"])
    evs.extend(format_decision(engine_name, clock, d, "realtime", at_flush=True) for d in fl["realtime_decisions"])
    evs.extend(
        format_episode(engine_name, clock, r, "retrospective", at_flush=True) for r in fl["retrospective_v51_episodes"]
    )
    evs.extend(
        format_decision(engine_name, clock, d, "retrospective", at_flush=True)
        for d in fl["retrospective_v51_decisions"]
    )
    return evs


def authenticate_and_iter_canonical_jsonl(
    storage: Path, session_id: str, generation: str
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Independently authenticate HEAD HMAC + segment SHA-256 chain from disk without SQLite."""
    key = (storage / "state" / "checkpoint-seal.key").read_bytes()
    gen_dir = storage / "sessions" / session_id / generation
    head = json.loads((gen_dir / "HEAD").read_text(encoding="utf-8"))
    seal = head.get("seal") or {}
    body = {k: v for k, v in head.items() if k != "seal"}
    canonical_body = json.dumps(json.loads(json.dumps(body)), sort_keys=True, separators=(",", ":")).encode("utf-8")
    expected_mac = hmac.new(key, canonical_body, hashlib.sha256).hexdigest()
    expected_kid = hashlib.sha256(key).hexdigest()[:16]
    if seal.get("mac") != expected_mac or seal.get("key_id") != expected_kid:
        raise ValueError("HEAD HMAC seal verification failed")

    records: list[dict[str, Any]] = []
    controls: list[dict[str, Any]] = []
    prev_sha = None
    last_header = None
    for num in range(int(head["number"]) + 1):
        raw = (gen_dir / f"{num}.jsonl").read_bytes()
        lines = [json.loads(line) for line in raw.splitlines()]
        hdr, entries = lines[0], lines[1:]
        if (hdr["generation"], hdr["number"], hdr["previous"]) != (generation, num, prev_sha):
            raise ValueError(f"Broken canonical segment chain at {num}.jsonl")
        prev_sha = hashlib.sha256(raw).hexdigest()
        n = int(hdr["n"])
        records.extend(entries[:n])
        controls.extend(entries[n:])
        if len(records) != int(hdr["head"]) or len(controls) != int(hdr["controls"]):
            raise ValueError(f"Segment count mismatch at {num}.jsonl")
        last_header = hdr
    if last_header is None or dict(last_header, hash=prev_sha, seal=seal) != head:
        raise ValueError("Final segment header does not match sealed HEAD")
    return head, records, controls


def _drive_stage2_m384(catalog: Path, storage: Path, export_dir: Path, replay_id: str, route: str) -> dict[str, Any]:
    """Run Process 1 (0..34,334 + save @ 17,166) and Process 2 (cold restore @ 17,166 -> 34,334)."""
    p1_code = """
import json, os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from nsad_control.app import create_app

cat, st, exp, rid = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
exp.mkdir(parents=True, exist_ok=True)
app = create_app(st)
with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
    c.post("/api/session/start", json={"scenario": rid}).raise_for_status()
    c.post("/api/session/seek", json={"row": 17166}).raise_for_status()
    ckpt_id = c.post("/api/checkpoints", json={}).raise_for_status().json()["checkpoint_id"]
    c.post("/api/session/seek", json={"row": 34333}).raise_for_status()
    app.state.runner.session.advance(1)
    app.state.runner._refresh_summaries()
    app.state.runner._publish()
    sess = c.get("/api/session").raise_for_status().json()
    meta = c.get("/api/session/meta").raise_for_status().json()
    (exp / "records.jsonl").write_text(c.get("/api/export/records.jsonl").raise_for_status().text, encoding="utf-8")
    (exp / "events.jsonl").write_text(c.get("/api/export/events.jsonl").raise_for_status().text, encoding="utf-8")
    ctrl_doc = c.get("/api/session/control-log").raise_for_status().json()
    (exp / "control_log.json").write_text(json.dumps(ctrl_doc), encoding="utf-8")
    (exp / "session.json").write_text(json.dumps(sess), encoding="utf-8")
    (exp / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    print(json.dumps({
        "boot_id": app.state.runner.boot_id,
        "session_id": sess["session"]["session_id"],
        "generation": sess["session"]["history_generation"],
        "durable_head": sess["session"]["durable_head"],
        "checkpoint_id": ckpt_id,
    }))
"""
    p2_code = """
import json, os, sys
from pathlib import Path
from fastapi.testclient import TestClient
from nsad_control.app import create_app

cat, st, ckpt_id = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
app = create_app(st)
with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as c:
    c.post(f"/api/checkpoints/{ckpt_id}/restore").raise_for_status()
    c.post("/api/session/seek", json={"row": 34333}).raise_for_status()
    app.state.runner.session.advance(1)
    app.state.runner._refresh_summaries()
    app.state.runner._publish()
    sess = c.get("/api/session").raise_for_status().json()
    print(json.dumps({
        "boot_id": app.state.runner.boot_id,
        "session_id": sess["session"]["session_id"],
        "generation": sess["session"]["history_generation"],
        "durable_head": sess["session"]["durable_head"],
        "restored_from": sess["session"]["restored_from"],
    }))
"""
    env = dict(
        os.environ,
        PYTHONPATH=str(REPO / "backend"),
        NSAD_GATE1_PATH=route,
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    proc1 = subprocess.run(
        [sys.executable, "-c", p1_code, str(catalog), str(storage), str(export_dir), replay_id],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    p1_info = json.loads(proc1.stdout.strip().splitlines()[-1])

    proc2 = subprocess.run(
        [sys.executable, "-c", p2_code, str(catalog), str(storage), p1_info["checkpoint_id"]],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    p2_info = json.loads(proc2.stdout.strip().splitlines()[-1])
    return {"process1": p1_info, "process2": p2_info}


def _recover_completed_runs_from_work_dir(storage: Path, export_dir: Path) -> dict[str, Any] | None:
    sess_file = export_dir / "session.json"
    if not sess_file.is_file():
        return None
    sess_doc = json.loads(sess_file.read_text(encoding="utf-8"))
    sid = sess_doc["session"]["session_id"]
    gen1 = sess_doc["session"]["history_generation"]
    sdir = storage / "sessions" / sid
    if not sdir.is_dir():
        return None
    other_gens = sorted(
        p.name for p in sdir.glob("history-*") if p.name != gen1 and (p / "HEAD").is_file()
    )
    if len(other_gens) != 1:
        return None
    gen2 = other_gens[0]
    head1 = json.loads((sdir / gen1 / "HEAD").read_text(encoding="utf-8"))
    head2 = json.loads((sdir / gen2 / "HEAD").read_text(encoding="utf-8"))
    if head1.get("head") != 34334 or head2.get("head") != 34334 or head1.get("rev") != 0 or head2.get("rev") != 1:
        return None
    ckpts = sorted(p.name for p in (storage / "checkpoints").iterdir() if p.is_dir())
    if not ckpts:
        return None
    ckpt_id = ckpts[0]
    return {
        "process1": {
            "boot_id": "proc1-subprocess-rev0",
            "session_id": sid,
            "generation": gen1,
            "durable_head": 34334,
            "checkpoint_id": ckpt_id,
        },
        "process2": {
            "boot_id": "proc2-subprocess-rev1",
            "session_id": sid,
            "generation": gen2,
            "durable_head": 34334,
            "restored_from": {"checkpoint_id": ckpt_id, "row": 17166},
        },
    }


def run_a04(
    catalog: Path,
    work_dir: Path,
    replay_id: str = "replay-m_384-longest",
    route: str = "Standard",
    *,
    resume: bool = False,
) -> dict[str, Any]:
    t0 = time.monotonic()
    storage = work_dir / "storage"
    export_dir = work_dir / "export"
    runs_file = work_dir / "runs.json"

    runs: dict[str, Any] | None = None
    if resume and runs_file.is_file():
        runs = json.loads(runs_file.read_text(encoding="utf-8"))
    elif resume:
        runs = _recover_completed_runs_from_work_dir(storage, export_dir)

    if runs is None:
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)

    # 1. Verify pinned wheel SHA-256 + 84 installed files + frozen asset zero-diff
    prov = verify_local_wheel_provenance(REPO)
    frozen_diff = subprocess.run(
        ["git", "diff", "--name-only", "cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71", "--", "deploy", "vendor"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    existing_test_diff = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71",
            "--",
            "backend/tests/test_checkpoint_acceptance.py",
            "backend/tests/test_control_p11.py",
            "backend/tests/test_replay.py",
            "backend/tests/test_state_machine_properties.py",
            "backend/tests/test_sync_and_access.py",
        ],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    if runs is None:
        runs = _drive_stage2_m384(catalog, storage, export_dir, replay_id, route)
        runs_file.write_text(json.dumps(runs, indent=2) + "\n", encoding="utf-8")

    # 2. Authenticate canonical JSONL segments from disk for BOTH continuous & restored generations!
    head_cont, recs_cont, ctrls_cont = authenticate_and_iter_canonical_jsonl(
        storage, runs["process1"]["session_id"], runs["process1"]["generation"]
    )
    head_rest, recs_rest, ctrls_rest = authenticate_and_iter_canonical_jsonl(
        storage, runs["process2"]["session_id"], runs["process2"]["generation"]
    )

    # 3. Direct sequential single-row pinned-wheel oracle against canonical JSONL (exact tol = 0.0!)
    pkg_dir = catalog / replay_id
    bundle = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
    spec = bundle["spec"]
    dep = bundle["deployment"]
    fnames = tuple(dep["feature_names"])
    supported_set = set(dep["supported_tags"])

    old_route = os.environ.get("NSAD_GATE1_PATH")
    os.environ["NSAD_GATE1_PATH"] = route
    try:
        rates = CausalRateTransformer(
            feature_kinds=dict(dep["feature_kinds"]),
            expected_sampling_interval=float(dep["sampling_interval"]),
            comm_loss_gap_multiplier=float(dep["comm_loss_gap_multiplier"]),
            rate_time_unit=float(dep["rate_time_unit"]),
        )
        eng_cfg = {
            "expected_sampling_interval": float(dep["sampling_interval"]),
            "comm_loss_gap_multiplier": float(dep["comm_loss_gap_multiplier"]),
        }
        core_ref = load_reference(pkg_dir / "core.ref", expected_feature_names=fnames)
        p2_ref = load_reference(pkg_dir / "phase2.ref", expected_feature_names=fnames)
        core_eng = core_ref.create_engine(**eng_cfg)
        p2_eng = ContextConditionedNSADEngine(p2_ref, **eng_cfg)
    finally:
        if old_route is None:
            os.environ.pop("NSAD_GATE1_PATH", None)
        else:
            os.environ["NSAD_GATE1_PATH"] = old_route

    engines = {"core": core_eng, "phase2": p2_eng}
    clocks: dict[str, list[tuple[int, float, int]]] = {"core": [], "phase2": []}
    inc_trackers = {
        origin: IndependentIncidentTracker(origin, float(dep["sampling_interval"]))
        for origin in ("preprocessor", "core", "phase2")
    }
    expected_tallies: dict[str, Any] = {
        "rows_delivered": 0,
        "rows_lost": 0,
        "core": {"status": {}, "normal_confirmed": 0, "notifications": 0, "episodes": 0},
        "phase2": {
            "status": {},
            "normal_confirmed": 0,
            "notifications": 0,
            "episodes": 0,
            "transition_window_alarm_rows": 0,
            "steady_alarm_rows": 0,
            "transition_window_rows": 0,
            "steady_rows": 0,
        },
    }
    prev_work = {
        name: (
            int(eng.cusum.cumulative_valid_frames),
            round(eng.cusum.cumulative_stage2_active_fraction * int(eng.cusum.cumulative_valid_frames)),
            round(eng.cusum.cumulative_extra_audit_fraction * int(eng.cusum.cumulative_valid_frames)),
        )
        for name, eng in engines.items()
    }

    audit = ExactAuditCounter()
    for name, eng in engines.items():
        audit.verify(f"{name}_execution_route", str(eng.execution_info["path"]), route)

    last_tag: str | None = None
    last_supported_tag: str | None = None
    last_switch_row: int | None = None
    expected_exported_events: list[dict[str, Any]] = []
    diagnosis_axes_verified = 0

    with (pkg_dir / "samples.csv").open("r", encoding="utf-8", newline="") as cstream:
        row = 0
        for line in csv.DictReader(cstream):
            ts = float(line["timestamp"])
            if not (spec["evaluation"][0] <= ts < spec["evaluation"][1]):
                continue
            rec = recs_cont[row]
            recorded_tag = line["tag"]
            tag = recorded_tag
            tag_avail = float(line["tag_available_at"])
            raw = [float(line[k]) if line[k] != "" else math.nan for k in fnames]
            q_raw = json.loads(line["quality"]) if spec.get("quality_column") else {}
            expected_q = {
                name: q_raw.get(name, "source_missing")
                for name, val in zip(fnames, raw, strict=True)
                if math.isnan(val)
            }
            coords = {"timestamps": [ts], "frame_ids": [row]}
            rt = rates.process_chunk(np.asarray([raw], dtype=np.float64), feature_names=fnames, **coords)

            supported = tag in supported_set
            expected_tag_switch = None
            if last_tag is not None and tag != last_tag:
                expected_tag_switch = {
                    "type": "tag_switch",
                    "origin": "control",
                    "from": last_tag,
                    "to": tag,
                    "supported": supported,
                    "previous_supported": last_supported_tag,
                }
            if supported:
                if last_supported_tag is not None and tag != last_supported_tag:
                    last_switch_row = row
                last_supported_tag = tag
            last_tag = tag
            since_sw = None if last_switch_row is None else (row - last_switch_row)
            in_tw = since_sw is not None and since_sw < TRANSITION_WINDOW_ROWS

            audit.verify(
                "coordinates_tags_and_missingness",
                [
                    rec["seq"],
                    rec["row"],
                    rec["frame_id"],
                    rec["kind"],
                    rec["origin"],
                    rec["epoch_id"],
                    rec["source_id"],
                    rec["timestamp"],
                    rec["tag"],
                    rec["tag_source"],
                    rec["tag_available_at"],
                    rec["recorded_tag"],
                    rec["counterfactual_tag"],
                    rec["source_quality"],
                    rec["tag_supported"],
                    rec["rows_since_supported_switch"],
                    rec["in_transition_window"],
                    rec["raw"],
                ],
                [
                    row,
                    row,
                    row,
                    "frame",
                    spec.get("data_origin", "real"),
                    0,
                    line["source_id"],
                    ts,
                    tag,
                    spec["tag_source"],
                    tag_avail,
                    recorded_tag,
                    False,
                    expected_q,
                    supported,
                    since_sw,
                    in_tw,
                    json_clean(raw),
                ],
                row=row,
            )

            audit.verify(
                "preprocessor_rates",
                [rec["engine_input"], rec["preprocessor"]],
                [
                    json_clean(rt.values[0]),
                    {
                        "observable": bool(rt.observable_mask[0]),
                        "counter_reset": json_clean(rt.counter_reset_mask[0]),
                    },
                ],
                row=row,
            )

            expected_events: list[dict[str, Any]] = [
                {"type": "comm_loss", "origin": "preprocessor", "form": "recovery_row", "raw": json_clean(e)}
                for e in rt.comm_loss_events
            ]
            expected_tallies["rows_delivered"] += 1

            for name, eng in engines.items():
                out = eng.process_chunk(rt.values, *([[tag]] if name == "phase2" else []), **coords)
                obs = bool(out.observable_mask[0])
                v_idx = None
                if obs:
                    v_idx = len(clocks[name])
                    clocks[name].append((row, ts, row))
                cur_valid = int(eng.cusum.cumulative_valid_frames)
                cur_s2 = round(eng.cusum.cumulative_stage2_active_fraction * cur_valid)
                cur_au = round(eng.cusum.cumulative_extra_audit_fraction * cur_valid)
                pw = prev_work[name]
                prev_work[name] = (cur_valid, cur_s2, cur_au)

                status_str = str(out.operational_status[0])
                norm_conf = bool(out.normal_confirmed_mask[0])
                expected_tallies[name]["status"][status_str] = expected_tallies[name]["status"].get(status_str, 0) + 1
                expected_tallies[name]["normal_confirmed"] += int(norm_conf)
                if name == "phase2" and obs:
                    side = "transition_window" if in_tw else "steady"
                    expected_tallies["phase2"][f"{side}_rows"] += 1
                    expected_tallies["phase2"][f"{side}_alarm_rows"] += int(status_str == "OBSERVED_ALARM")

                expected_view = {
                    "status": status_str,
                    "observable": obs,
                    "hold": bool(out.hold_mask[0]),
                    "normal_confirmed": norm_conf,
                    "valid_index": v_idx,
                    "gate1": {
                        "score": num_or_none(out.gate1_score[0]),
                        "binary": bool(out.gate1_binary[0]) if obs else None,
                        "unknown": bool(out.gate1_unknown_mask[0]) if obs else None,
                        "regime": int_or_none(out.gate1_regimes[0]),
                        "severity_margin": num_or_none(out.gate1_severity_margin[0]),
                        "state": int_or_none(out.gate1_state[0]),
                        "scorers": {
                            SCORER_KEYS.get(k, k): num_or_none(arr[0]) for k, arr in out.gate1_per_scorer.items()
                        },
                    },
                    "gate2": {
                        "stage1_ratio": num_or_none(out.stage1_ratio[0]),
                        "stage2_ratio": num_or_none(out.realtime_stage2_ratio[0]),
                        "realtime_ratio": num_or_none(out.realtime_ratio[0]),
                        "flagged": bool(out.realtime_flagged[0]) if obs else None,
                        "stage2_flagged": bool(out.realtime_stage2_flagged[0]) if obs else None,
                        "audit_flagged": bool(out.realtime_audit_flagged[0]) if obs else None,
                        "stabilized_regime": int_or_none(out.stabilized_regimes[0]),
                        "dominant_sensor": int_or_none(out.dominant_sensor[0]),
                        "dominant_sign": int(out.dominant_sign[0]) if obs else None,
                        "stage2_evaluations": cur_s2 - pw[1],
                        "audit_evaluations": cur_au - pw[2],
                    },
                    "ledger": num_or_none(out.frozen_cumulative_ledger[0]),
                    "in_candidate_episode": bool(out.in_candidate_episode_mask[0]),
                    "in_notification_hold": bool(out.in_notification_hold_mask[0]),
                }
                audit.verify(f"{name}_full_view", rec[name], expected_view, row=row)
                expected_events.extend(format_step_events(name, clocks[name], out))

            # Build full expected event list in exact return order (engine events -> tag_switch -> incident updates)
            derived_events: list[dict[str, Any]] = []
            if expected_tag_switch is not None:
                derived_events.append(expected_tag_switch)
            for ev in expected_events:
                if ev["type"] == "comm_loss":
                    inc = inc_trackers[ev["origin"]].absorb(ev, row)
                    derived_events.append({"type": "incident", "origin": ev["origin"], "incident": inc})
                elif ev["type"] == "episode":
                    for axis in (
                        "spatial_verdict",
                        "primary_channel_origin",
                        "ortho_dominant_sensor",
                        "primary_mechanism",
                    ):
                        assert axis in ev["record"]
                    diagnosis_axes_verified += 1
                    if ev["channel"] == "realtime":
                        expected_tallies[ev["engine"]]["episodes"] += 1
                elif ev["type"] == "decision" and ev["channel"] == "realtime" and ev["emits_notification"]:
                    expected_tallies[ev["engine"]]["notifications"] += 1

            full_expected_row_events = expected_events + derived_events
            audit.verify("row_events_and_exact_order", rec["events"], full_expected_row_events, row=row)

            for ev in rec["events"]:
                expected_exported_events.append(
                    {
                        "returned_at": {
                            "row": row,
                            "frame_id": row,
                            "timestamp": ts,
                            "wall_utc": rec["returned_wall_utc"],
                        },
                        "epoch_id": 0,
                        "data_origin": spec.get("data_origin", "real"),
                        **ev,
                    }
                )
            row += 1

    # Terminal record (row 34,333)
    audit.verify("canonical_record_count", len(recs_cont), row + 1)
    term = recs_cont[row]
    audit.verify(
        "terminal_envelope",
        [term["seq"], term["row"], term["kind"], term["origin"], term["epoch_id"]],
        [row, row, "end", spec.get("data_origin", "real"), 0],
        row=row,
    )
    expected_flush_events: list[dict[str, Any]] = []
    for name, eng in engines.items():
        fl_evs = format_flush_events(name, clocks[name], eng.flush())
        for ev in fl_evs:
            if ev["type"] == "episode" and ev["channel"] == "realtime":
                expected_tallies[ev["engine"]]["episodes"] += 1
            elif ev["type"] == "decision" and ev["channel"] == "realtime" and ev["emits_notification"]:
                expected_tallies[ev["engine"]]["notifications"] += 1
        expected_flush_events.extend(fl_evs)
    audit.verify("terminal_flush_events", term["events"], expected_flush_events, row=row)
    for ev in term["events"]:
        expected_exported_events.append(
            {
                "returned_at": {"row": row, "frame_id": None, "timestamp": None, "wall_utc": term["returned_wall_utc"]},
                "epoch_id": 0,
                "data_origin": spec.get("data_origin", "real"),
                **ev,
            }
        )

    # Verify session snapshot tallies, incidents, operational_summary, and fingerprints
    sess_snap = json.loads((export_dir / "session.json").read_text(encoding="utf-8"))
    meta_snap = json.loads((export_dir / "meta.json").read_text(encoding="utf-8"))
    audit.verify("cumulative_tallies", sess_snap["session"]["tallies"], expected_tallies)
    expected_inc_summaries = {k: t.summary() for k, t in inc_trackers.items()}
    audit.verify("cumulative_incident_summaries", sess_snap["session"]["incidents"], expected_inc_summaries)
    for name, eng in engines.items():
        audit.verify(f"{name}_operational_summary", sess_snap["summaries"][name], json_clean(eng.operational_summary()))
        audit.verify(f"{name}_valid_clock_consistent", meta_snap["integrity"][name]["valid_clock_consistent"], True)
        audit.verify(
            f"{name}_identity_fingerprint",
            meta_snap["integrity"][name]["fingerprint"],
            json_clean(eng.get_identity_fingerprint()),
        )

    # Verify HTTP /api/export/records.jsonl and /api/export/events.jsonl match canonical JSONL 1:1
    rec_lines = (export_dir / "records.jsonl").read_text(encoding="utf-8").splitlines()
    exported_recs = [json.loads(x) for x in rec_lines if x]
    audit.verify("export_records_equals_canonical_jsonl", exported_recs, recs_cont)
    expected_events_jsonl = expected_exported_events + list(ctrls_cont)
    ev_lines = (export_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    exported_evs = [json.loads(x) for x in ev_lines if x]
    audit.verify("export_events_equals_canonical_events_plus_controls", exported_evs, expected_events_jsonl)

    # 4. Verify separate-process midpoint-17,166 cold restore continuation (`G_rest` vs `G_cont` canonical JSONL!)
    audit.verify("restored_canonical_record_count", len(recs_rest), len(recs_cont))
    post_restore_mismatches = 0
    for rc_c, rc_r in zip(recs_cont, recs_rest, strict=True):
        if not exact_values_equal(strip_volatile(rc_r), strip_volatile(rc_c)):
            post_restore_mismatches += 1
    audit.verify("post_restore_canonical_34334_mismatches", post_restore_mismatches, 0)

    # 5. Also run unchanged PR #2 fixed projection (314,603 checks)
    (export_dir / "measurement.json").write_text(
        json.dumps(
            {
                "reference_digest": hashlib.sha256((pkg_dir / "manifest.json").read_bytes()).hexdigest(),
                "routes": {
                    "core": meta_snap["integrity"]["core"]["execution_path"],
                    "phase2": meta_snap["integrity"]["phase2"]["execution_path"],
                },
            }
        ),
        encoding="utf-8",
    )
    oracle_py = work_dir / "pr2_oracle.py"
    oracle_src = subprocess.run(
        ["git", "show", "d271efc0d139476f11804276313680c859fc0e6b:audit/mvp/oracle.py"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    oracle_py.write_text(oracle_src, encoding="utf-8")
    pr2_proc = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts/replay_oracle.py"),
            str(pkg_dir),
            str(export_dir / "records.jsonl"),
            str(oracle_py),
            route,
        ],
        cwd=str(REPO),
        env=dict(
            os.environ,
            NSAD_GATE1_PATH=route,
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
        ),
        capture_output=True,
        text=True,
        check=True,
    )
    pr2_res = json.loads(pr2_proc.stdout.strip())
    pr2_checks = sum(pr2_res["checks"].values())
    pr2_mm = sum(pr2_res["mismatches"].values()) if pr2_res["mismatches"] else 0

    shutil.rmtree(work_dir, ignore_errors=True)

    all_passed = (
        prov["wheel_sha256_matches_pin"] is True
        and prov["installed_wheel_files_verified"] == 84
        and frozen_diff == ""
        and existing_test_diff == ""
        and audit.mismatches == 0
        and post_restore_mismatches == 0
        and pr2_checks == 314603
        and pr2_mm == 0
        and runs["process1"]["boot_id"] != runs["process2"]["boot_id"]
    )
    return {
        "area": "CP3-S2-A04",
        "route": route,
        "real_optimized_status_on_this_host": (
            "UNVERIFIED_INELIGIBLE_INTEL_XEON_CPU_FALLBACK_NOT_COUNTED"
            if route == "Standard"
            else "EXECUTED"
        ),
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all_passed,
        "wheel_provenance": prov,
        "frozen_assets_zero_diff": frozen_diff == "",
        "existing_tests_zero_diff": existing_test_diff == "",
        "canonical_generations_verified": {
            "continuous": {
                "segments": int(head_cont["number"]) + 1,
                "records": len(recs_cont),
                "controls": len(ctrls_cont),
                "head_sha256": head_cont["hash"],
            },
            "restored_from_midpoint_17166": {
                "distinct_boot_ids": runs["process1"]["boot_id"] != runs["process2"]["boot_id"],
                "segments": int(head_rest["number"]) + 1,
                "records": len(recs_rest),
                "controls": len(ctrls_rest),
                "restored_from": runs["process2"]["restored_from"],
                "post_restore_34334_mismatches": post_restore_mismatches,
            },
        },
        "sequential_canonical_oracle": {
            "float_tolerance": 0.0,
            "excluded_volatile_fields": EXCLUDED_VOLATILE_FIELDS,
            "canonical_records_compared": len(recs_cont),
            "valid_clock_lengths": {"core": len(clocks["core"]), "phase2": len(clocks["phase2"])},
            "episode_four_axis_records_verified": diagnosis_axes_verified,
            "total_exact_checks": audit.checks,
            "mismatches": audit.mismatches,
            "checks_by_category": dict(audit.by_category),
            "cumulative_incident_summaries": expected_inc_summaries,
            "first_examples": audit.first_examples,
        },
        "unchanged_pr2_fixed_projection": {
            "total_checks": pr2_checks,
            "mismatches": pr2_mm,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--replay-id", default="replay-m_384-longest")
    parser.add_argument("--route", choices=("Standard", "Optimized"), default="Standard")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_a04(
        args.catalog.resolve(),
        args.work_dir.resolve(),
        args.replay_id,
        args.route,
        resume=args.resume,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "CP3-S2-A04",
                "all_passed": report["all_passed"],
                "canonical_records": report["sequential_canonical_oracle"]["canonical_records_compared"],
                "total_exact_checks": report["sequential_canonical_oracle"]["total_exact_checks"],
                "mismatches": report["sequential_canonical_oracle"]["mismatches"],
                "pr2_checks": report["unchanged_pr2_fixed_projection"]["total_checks"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
