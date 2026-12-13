"""Prepare and open immutable, local, single-equipment replay deployments.

The operator owns the catalogue (including its fitted pickles). HTTP callers
can select an installed directory ID, never supply a model or a filesystem path.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from lambda3_detector.model_builder import (
    ReferenceFitConfig,
    fit_context_reference,
    fit_frozen_reference,
    load_reference,
    save_reference,
)

from .blocks import InputBlocks
from .observer import Deployment, References, sha256_file
from .persistence import fsync_dir_strict, fsync_file_strict
from .provenance import require_verified_provenance
from .synthetic import PlantTrace

ID = re.compile(r"replay-[A-Za-z0-9_-]{1,48}")
SCHEMA = "local-replay-v1"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encoded(value) -> bytes:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def required_string(value, key):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a nonempty string")
    return value


def finite(value, key):
    if isinstance(value, bool):
        raise ValueError(f"invalid {key}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"nonfinite {key}")
    return result


def deployment_for(spec, supported=()):
    for key in ("dataset", "version", "origin", "equipment_id", "stream_id", "time_origin"):
        required_string(spec.get(key), key)
    if spec["schema"] != SCHEMA or not ID.fullmatch(spec["id"]):
        raise ValueError("invalid replay schema or catalogue ID")
    features = spec["features"]
    names = tuple(required_string(f["name"], "name") for f in features)
    reserved = {"timestamp", "source_id", "tag", "tag_available_at"}
    if not names or len(names) != len(set(names)) or reserved.intersection(names):
        raise ValueError("invalid or duplicate feature names")
    kinds = {f["name"]: f["kind"] for f in features}
    if set(kinds.values()) - {"instantaneous", "counter"}:
        raise ValueError("unsupported feature kind")
    intervals = [finite(v, "interval") for key in ("reference", "evaluation") for v in spec[key]]
    if len(spec["reference"]) != 2 or len(spec["evaluation"]) != 2:
        raise ValueError("expected two half-open intervals")
    a, b, c, d = intervals
    if not a < b <= c < d:
        raise ValueError("overlapping or empty reference and evaluation")
    period = finite(spec["sampling_interval"], "sampling_interval")
    rate = finite(spec["rate_time_unit"], "rate_time_unit")
    if min(period, rate) <= 0:
        raise ValueError("expected positive time units")
    tag = spec["tag_source"]
    if tag is not None:
        required_string(tag, "tag_source")
    if spec.get("data_origin", "real") not in ("real", "synthetic"):
        raise ValueError("invalid data_origin")
    return Deployment(
        names,
        kinds,
        {f["name"]: required_string(f["unit"], "unit") for f in features},
        {f["name"]: required_string(f["engine_unit"], "engine_unit") for f in features},
        period,
        rate,
        tuple(supported),
        core_fit={},
        phase2_fit={},
    )


@dataclass
class Samples:
    trace: PlantTrace
    identifiers: list[str]
    available_at: list[float]
    quality: list[dict]
    envelope: dict | None = None


def samples(data, spec, deployment, window):
    tagged = spec["tag_source"] is not None
    blocks = None if isinstance(data, bytes) else InputBlocks()
    rows = csv.reader(data if blocks else io.StringIO(data.decode("utf-8"), newline=""), strict=True)
    expected = ["source_id", "timestamp", *deployment.feature_names]
    quality_column = spec.get("quality_column", False)
    if quality_column:
        expected.append("quality")
    if tagged:
        expected.extend(["tag", "tag_available_at"])
    if next(rows, None) != expected:
        raise ValueError("CSV columns differ from the ordered manifest")
    ids, stamps, values, tags, available = [], [], [], [], []
    quality_rows = []
    seen = set()
    previous = -math.inf
    for line, fields in enumerate(rows, 2):
        if len(fields) != len(expected):
            raise ValueError(f"CSV width at line {line}")
        identifier, raw_time, *tail = fields
        stamp = finite(raw_time, "timestamp")
        duplicate = not blocks.identify(identifier) if blocks else identifier in seen
        if not identifier or duplicate or stamp <= previous:
            raise ValueError(f"duplicate source ID or unordered timestamp at line {line}")
        if not blocks:
            seen.add(identifier)
        tag = when = None
        previous = stamp
        if tagged:
            when = finite(tail.pop(), "tag_available_at")
            tag = required_string(tail.pop(), "tag")
            if blocks:
                blocks.tag(tag)
            if when > stamp:
                raise ValueError(f"tag unavailable at acquisition on line {line}")
        flags = json.loads(tail.pop()) if quality_column else {}
        if not isinstance(flags, dict) or set(flags) - set(deployment.feature_names):
            raise ValueError(f"invalid quality map on line {line}")
        for name, reason in flags.items():
            if reason not in ("out_of_range", "source_missing") or tail[deployment.feature_names.index(name)]:
                raise ValueError(f"quality flag without a missing value on line {line}")
        row = [finite(v, "feature") if v else math.nan for v in tail]
        if window[0] <= stamp < window[1]:
            quality = {name: flags.get(name, "source_missing")
                       for name, value in zip(deployment.feature_names, row, strict=True) if math.isnan(value)}
            if blocks:
                blocks.append(row, tag, stamp, identifier, when, quality)
                continue
            stamps.append(stamp)
            ids.append(identifier)
            values.append(row)
            quality_rows.append(quality)
            if tagged:
                tags.append(tag)
                available.append(when)
    if blocks and blocks.length:
        window_spec = spec.get("r3_window")
        if window_spec and window_spec.get("replacement"):
            blocks.tag(window_spec["replacement"])
        blocks.db.commit()
        col = blocks.column
        return Samples(PlantTrace(col(0), col(1, tagged), col(2), col(3)),
                       col(4), col(5, tagged), col(6), blocks.envelope())
    if not ids:
        raise ValueError("no samples in requested interval")
    trace = PlantTrace(np.asarray(values), tags, np.arange(len(ids), dtype=np.int64), np.asarray(stamps))
    return Samples(trace, ids, available, quality_rows)


def select_reference_run(valid, policy):
    """Choose within the reference mask, in chronological order."""
    runs = np.flatnonzero(np.diff(np.r_[False, valid, False])).reshape(-1, 2)
    if not len(runs):
        raise ValueError("no observable reference run")
    if policy == "FIRST_CONTIGUOUS":
        return runs[0]
    if policy == "LONGEST_CONTIGUOUS":
        return runs[np.argmax(runs[:, 1] - runs[:, 0])]
    raise ValueError(f"unknown reference policy: {policy!r}")


def prepare(spec_path: Path, source: Path, catalogue: Path):
    """Install only after all input, static references and metadata have been synced."""
    runtime = require_verified_provenance()
    spec = json.loads(spec_path.read_bytes())
    dep = deployment_for(spec)
    # Freeze the bytes we validate and install. Only offline fitting materialises
    # the reference interval. The evaluation input can be much larger.
    with tempfile.TemporaryDirectory(dir=catalogue, prefix=".prepare-source-") as work:
        copy = Path(work) / "source.csv"
        shutil.copyfile(source, copy)
        if sha256_file(copy) != spec["csv_sha256"]:
            raise ValueError("CSV SHA-256 mismatch")
        return _fit_install(runtime, spec, dep, copy, catalogue)


def _fit_install(runtime, spec, dep, source, catalogue):
    with source.open(encoding="utf-8", newline="") as data:
        ref = samples(data, spec, dep, spec["reference"])
        data.seek(0)
        evaluation = samples(data, spec, dep, spec["evaluation"])
    trace = ref.trace
    rates = dep.new_rates().process_chunk(
        trace.values[:], feature_names=dep.feature_names, timestamps=trace.timestamps[:], frame_ids=trace.frame_ids[:]
    )
    valid = np.asarray(rates.observable_mask) & np.isfinite(rates.values).all(axis=1)
    first, end = select_reference_run(valid, spec.get("reference_policy", "FIRST_CONTIGUOUS"))
    matrix = rates.values[first:end]
    core = fit_frozen_reference(matrix, feature_names=dep.feature_names, config=ReferenceFitConfig())
    tags = trace.tags[first:end]
    context = (
        fit_context_reference(matrix, tags, feature_names=dep.feature_names, config=ReferenceFitConfig())
        if tags
        else None
    )
    supported = sorted(context.supported_contexts) if context is not None else []
    # The catalogue itself is a pre-existing operator-owned directory.
    with tempfile.TemporaryDirectory(dir=catalogue, prefix=".prepare-") as temp:
        dest = Path(temp) / "ready"
        dest.mkdir(mode=0o700)
        shutil.copyfile(source, dest / "samples.csv")
        if sha256_file(dest / "samples.csv") != spec["csv_sha256"]:
            raise ValueError("CSV SHA-256 mismatch")
        save_reference(core, dest / "core.ref")
        if context is not None:
            save_reference(context, dest / "phase2.ref")
        info = {
            "reference_rows": len(matrix),
            "reference_tag_rows": dict(Counter(tags)),
            "reference_first_timestamp": float(trace.timestamps[first]),
            "reference_last_timestamp": float(trace.timestamps[end - 1]),
            "first_source_id": ref.identifiers[first],
            "last_source_id": ref.identifiers[end - 1],
            "reference_input_rows": len(trace),
        }
        bundle = {
            "spec": spec,
            "supported_tags": supported,
            "reference": info,
            "deployment": deployment_for(spec, supported).describe(),
            "evaluation_rows": len(evaluation.trace),
            "wheel_sha256": runtime["installed_wheel_sha256"],
            "nsad_source": runtime["source_commit"],
            "models": {p.name: sha256_file(p) for p in dest.glob("*.ref")},
        }
        (dest / "manifest.json").write_bytes(encoded(bundle))
        for member in dest.iterdir():
            fsync_file_strict(member)
        fsync_dir_strict(dest)
        marker = Path(temp) / "receipt"
        marker.write_text(digest(encoded(bundle)))
        fsync_file_strict(marker)
        fd = os.open(catalogue, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            target = catalogue / spec["id"]
            if os.path.lexists(target):
                if target.is_symlink() or not target.is_dir() or (target / "READY").exists():
                    raise ValueError("catalogue ID already installed")
                # An earlier process may have died after the complete package rename,
                # before its receipt. Never reconstruct a model from unchecked bytes.
                prior_data = (target / "manifest.json").read_bytes()
                prior = json.loads(prior_data)
                if (
                    prior["spec"] != spec
                    or prior["wheel_sha256"] != runtime["installed_wheel_sha256"]
                    or prior["nsad_source"] != runtime["source_commit"]
                    or prior["deployment"] != bundle["deployment"]
                    or prior["reference"] != bundle["reference"]
                    or set(prior["models"]) != set(bundle["models"])
                    or sha256_file(target / "samples.csv") != spec["csv_sha256"]
                ):
                    raise ValueError("incomplete installation conflicts with requested deployment")
                for name, value in prior["models"].items():
                    if sha256_file(target / name) != value:
                        raise ValueError("incomplete installation has damaged models")
                for name in ("samples.csv", "manifest.json", *prior["models"]):
                    fsync_file_strict(target / name)
                fsync_dir_strict(target)
                marker.write_text(digest(prior_data))
                fsync_file_strict(marker)
                bundle = prior
            else:
                dest.rename(target)
            os.fsync(fd)
            os.link(marker, target / "READY")
            fsync_dir_strict(target)
        finally:
            os.close(fd)
    return bundle


def catalogue_root():
    value = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
    return Path(value).resolve() if value else None


def source_stamp(directory):
    """Detect edits, unlink and replacement between bounded playback batches."""
    result = {}
    for name in ("manifest.json", "samples.csv", "core.ref", "phase2.ref", "READY"):
        path = directory / name
        try:
            member = path.lstat()
        except FileNotFoundError:
            if name == "phase2.ref":
                continue
            raise ValueError(f"replay member missing: {name}") from None
        if not stat.S_ISREG(member.st_mode):
            raise ValueError(f"replay member is not a regular file: {name}")
        result[name] = (member.st_dev, member.st_ino, member.st_size, member.st_ctime_ns)
    return result


@dataclass
class ReplayScenario:
    directory: Path
    bundle: dict
    evaluation: Samples
    references: References
    deployment: Deployment
    stamp: dict

    def require_available(self):
        if source_stamp(self.directory) != self.stamp:
            raise ValueError("replay source changed; reopen the verified deployment")

    @property
    def origin(self):
        return self.bundle["spec"].get("data_origin", "real")

    outages = ()
    checkpoint_rows = ()

    @property
    def id(self):
        return self.bundle["spec"]["id"]

    def trace(self):
        trace = self.evaluation.trace
        window = self.bundle["spec"].get("r3_window")
        if window is None:
            return trace
        warmup = window["warmup"]
        if (
            warmup != 256
            or window["rows"] != 60
            or len(trace) != 316
            or trace.timestamps[warmup] != window["start"]
            or any(tag != window["observed"] for tag in trace.tags[warmup:])
        ):
            raise ValueError("R3 window does not match the deployment")
        tags = list(trace.tags)
        if window["replacement"] is not None:
            tags[warmup:] = [required_string(window["replacement"], "replacement")] * window["rows"]
        return PlantTrace(trace.values, tags, trace.frame_ids, trace.timestamps)

    def describe(self):
        return descriptor(self.bundle)


def descriptor(bundle):
    spec = bundle["spec"]
    return {
        "id": spec["id"],
        "origin": spec.get("data_origin", "real"),
        "seed": None,
        "rows": bundle["evaluation_rows"],
        "title": f"{spec['dataset']} · {spec['equipment_id']}",
        "title_en": "SYNTHETIC FILE REPLAY" if spec.get("data_origin") == "synthetic" else "REAL DATA REPLAY",
        "summary": f"Reference {spec['reference']} / Evaluation {spec['evaluation']} · {spec['time_origin']}",
        "sampling_interval": spec["sampling_interval"],
        "operator_steps": [],
        "annotations": [],
        "source": spec,
        "wheel_sha256": bundle["wheel_sha256"],
        "reference": bundle["reference"],
    }


def catalogue_entries():
    root = catalogue_root()
    if root is None or not root.is_dir():
        return []
    result = []
    for folder in sorted(root.iterdir()):
        if ID.fullmatch(folder.name) and folder.is_dir() and not folder.is_symlink():
            try:
                bundle = read_installed_manifest(folder)
                if bundle["spec"]["id"] == folder.name and bundle["spec"]["tag_source"] is not None:
                    result.append(descriptor(bundle))
            except (OSError, ValueError, TypeError, KeyError):
                # An incomplete or unavailable installation cannot be selected.
                continue
    return result


def read_installed_manifest(path):
    data = (path / "manifest.json").read_bytes()
    if (path / "READY").read_text() != digest(data):
        raise ValueError("the replay deployment has changed since installation")
    return json.loads(data)


def load_replay(identifier, root=None):
    root = root or catalogue_root()
    if root is None or not ID.fullmatch(identifier):
        raise ValueError("unknown replay source")
    path = root / identifier
    if path.is_symlink() or not path.is_dir():
        raise ValueError("replay deployment unavailable")
    stamp = source_stamp(path)
    bundle = read_installed_manifest(path)
    spec = bundle["spec"]
    dep = deployment_for(spec, bundle["supported_tags"])
    runtime = require_verified_provenance()
    if (
        spec["id"] != identifier
        or dep.describe() != bundle["deployment"]
        or runtime["installed_wheel_sha256"] != bundle["wheel_sha256"]
        or runtime["source_commit"] != bundle["nsad_source"]
    ):
        raise ValueError("replay deployment identity mismatch")
    if sha256_file(path / "samples.csv") != spec["csv_sha256"]:
        raise ValueError("deployed CSV hash mismatch")
    expected = ("core.ref",) if spec["tag_source"] is None else ("core.ref", "phase2.ref")
    if set(expected) != set(bundle["models"]):
        raise ValueError("incomplete reference set")
    for name in expected:
        if sha256_file(path / name) != bundle["models"][name]:
            raise ValueError("static model hash mismatch")
    fitted = [load_reference(path / name, expected_feature_names=dep.feature_names) for name in expected]
    refs = References(fitted[0], fitted[1] if len(fitted) == 2 else None, bundle["reference"])
    with (path / "samples.csv").open(encoding="utf-8", newline="") as data:
        evaluation = samples(data, spec, dep, spec["evaluation"])
    scenario = ReplayScenario(path, bundle, evaluation, refs, dep, stamp)
    scenario.require_available()
    return scenario


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    install = sub.add_parser("prepare")
    for key in ("spec", "csv", "catalogue"):
        install.add_argument(key, type=Path)
    run = sub.add_parser("core")
    run.add_argument("id")
    args = cli.parse_args()
    if args.command == "prepare":
        print(json.dumps(prepare(args.spec, args.csv, args.catalogue), allow_nan=False))
        return
    from .jsonsafe import clean

    replay = load_replay(args.id)
    dep = replay.deployment
    engine = replay.references.core.create_engine(**dep.engine_config())
    rates = dep.new_rates()
    trace = replay.trace()
    for i, stamp in enumerate(trace.timestamps):
        replay.require_available()
        row = rates.process_chunk(
            trace.values[i : i + 1], feature_names=dep.feature_names, timestamps=[stamp], frame_ids=[i]
        )
        out = engine.process_chunk(row.values, timestamps=[stamp], frame_ids=[i])
        print(
            json.dumps(
                clean(
                    {
                        "kind": "frame",
                        "source_id": replay.evaluation.identifiers[i],
                        "raw": trace.values[i],
                        "source_quality": replay.evaluation.quality[i],
                        "counter_reset": row.counter_reset_mask[0],
                        "timestamp": stamp,
                        "frame_id": i,
                        "input": row.values[0],
                        "comm_loss": row.comm_loss_events,
                        "observation": vars(out),
                    }
                ),
                allow_nan=False,
            )
        )

    terminal = {
        "kind": "end",
        "records": engine.flush(),
        "execution_path": engine.execution_info["path"],
        "operational_summary": engine.operational_summary(),
    }
    print(json.dumps(clean(terminal), allow_nan=False))


if __name__ == "__main__":
    main()
