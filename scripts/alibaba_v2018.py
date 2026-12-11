"""Fetch, validate and extract selected Alibaba v2018 archives for local research replay."""

import argparse
import csv
import gzip
import hashlib
import heapq
import io
import json
import math
import os
import tarfile
import tempfile
import urllib.request
from pathlib import Path

BASE = "https://aliopentrace.oss-cn-beijing.aliyuncs.com/v2018Traces/"
ARCHIVES = {
    "machine_meta": (
        92432,
        "b5b1b786b22cd413a3674b8f2ebfb2f02fac991c95df537f363ef2797c8f6d55",
    ),
    "container_meta": (
        2491220,
        "febd75e693d1f208a8941395e7faa7e466e50d21c256eff12a815b7e2fa2053f",
    ),
    "batch_task": (
        130310549,
        "7c4b32361bd1ec2083647a8f52a6854a03bc125ca5c202652316c499fbf978c6",
    ),
    "machine_usage": (
        1774523160,
        "3e6ee87fd204bb85b9e234c5c75a5096580fdabc8f085b224033080090753a7a",
    ),
    "batch_instance": (
        21204654955,
        "e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6",
    ),
}
FEATURES = (
    "cpu_util_percent",
    "mem_util_percent",
    "net_in",
    "net_out",
    "disk_io_percent",
)


def verify(path, table):
    size, digest = ARCHIVES[table]
    with path.open("rb") as stream:
        if (
            os.fstat(stream.fileno()).st_size != size
            or hashlib.file_digest(stream, "sha256").hexdigest() != digest
        ):
            raise ValueError(f"{path}: archive size or SHA-256 differs from v2018")


def fetch(directory, table):
    destination = directory / f"{table}.tar.gz"
    if destination.exists():
        verify(destination, table)
        return
    with (
        tempfile.NamedTemporaryFile(dir=directory) as tmp,
        urllib.request.urlopen(BASE + destination.name, timeout=60) as response,
    ):
        while block := response.read(1024 * 1024):
            tmp.write(block)
            if tmp.tell() > ARCHIVES[table][0]:
                raise ValueError("download exceeds expected size")
        tmp.flush()
        verify(Path(tmp.name), table)
        os.fsync(tmp.fileno())
        os.link(tmp.name, destination)


def records(directory, table):
    path = directory / f"{table}.tar.gz"
    verify(path, table)
    found = False
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if member.isfile() and Path(member.name).name == f"{table}.csv":
                if found:
                    raise ValueError(f"duplicate {table} member")
                found = True
                with archive.extractfile(member) as stream:
                    yield from csv.reader(line.decode("ascii") for line in stream)
    if not found:
        raise ValueError(f"missing {table}.csv")


def cut_instances(file, machine):
    """Validate the operator's gzip cut: original line number + 14 source columns."""
    previous = 0
    with gzip.GzipFile(fileobj=file) as zipped, io.TextIOWrapper(zipped, encoding="ascii", newline="") as stream:
        for row in csv.reader(stream, strict=True):
            if len(row) != 15 or row[8] != machine:
                raise ValueError("unexpected equipment or width in batch instance cut")
            line = int(row[0])
            if line <= previous:
                raise ValueError("non-increasing original line number in batch instance cut")
            previous = line
            yield row[1:]
    if previous == 0:
        raise ValueError("empty batch instance cut")


def machine_intervals(directory, machine, instance_rows=None):
    instances = []
    for row in records(directory, "batch_instance") if instance_rows is None else instance_rows:
        if len(row) != 14:
            raise ValueError("invalid batch_instance width")
        if row[7] == machine:
            start, end = int(row[5] or -1), int(row[6] or -1)
            if start > 0 and not 0 < end < start:
                instances.append((start, end, (row[2], row[1])))
    wanted = {key for _, _, key in instances}
    plans = {}
    for row in records(directory, "batch_task"):
        if len(row) != 9:
            raise ValueError("invalid batch_task width")
        key = (row[2], row[0])
        if key in wanted:
            plans[key] = float(row[7] or 0)
    return [(start, end, plans.get(key, 0.0)) for start, end, key in instances]


def c5(stamps, intervals):
    """Release start/completion edges only as acquisition time reaches them."""
    durations = sorted(b - a for a, b, _ in intervals if 0 < a <= b < 259200)
    lease = (
        max(900, min(7200, durations[int(0.999 * (len(durations) - 1))]))
        if durations
        else 1800
    )
    pending = sorted(intervals, key=lambda item: item[0])
    active = []
    cursor = 0
    total = 0.0
    last_start = last_end = -math.inf
    levels, prefix = [], []
    for stamp in stamps:
        while active and active[0][0] <= stamp:
            at, _, cpu, completed = heapq.heappop(active)
            total = max(0.0, total - cpu)
            if completed:
                last_end = max(last_end, at)
        while cursor < len(pending) and pending[cursor][0] <= stamp:
            start, end, cpu = pending[cursor]
            cursor += 1
            last_start = start
            completed = start <= end <= start + lease
            at = end if completed else start + lease
            if at <= stamp:
                if completed:
                    last_end = max(last_end, at)
            else:
                heapq.heappush(active, (at, cursor, cpu, completed))
                total += cpu
        if active:
            phase = "onset_0_30s" if stamp - last_start <= 30 else "steady_active"
            if 0 <= stamp < 259200:
                prefix.append(total)
        else:
            phase = "settling_0_60s" if stamp - last_end <= 60 else "settled_idle"
        levels.append((bool(active), total, phase))
    prefix.sort()
    p50 = prefix[len(prefix) // 2] if prefix else 150.0
    p85 = max(p50 + 50, prefix[int(0.85 * (len(prefix) - 1))] if prefix else 400.0)
    tags = []
    for active_now, total, phase in levels:
        tier = (
            ("tier1_std_batch" if total <= p50 else "tier2_high_batch")
            if active_now
            else "tier0_idle"
        )
        tags.append(f"{tier}|{phase}")
    return (
        tags,
        [total for _, total, _ in levels],
        {"lease_seconds": lease, "p50": p50, "p85": p85},
    )


def write_window_specs(target, spec, rows, tags, totals):
    """Apply the P1b selection mask before running any observer."""
    import numpy as np
    from nsad_control.replay import deployment_for

    dep = deployment_for(spec)
    stamps = np.asarray([row[0] for row in rows])
    raw = np.asarray(
        [[float(v) if v != "" else np.nan for v in row[2]] for row in rows]
    )
    rates = dep.new_rates().process_chunk(
        raw,
        feature_names=dep.feature_names,
        frame_ids=np.arange(len(rows)),
        timestamps=stamps,
    )
    valid = np.isfinite(raw).all(axis=1) & np.isfinite(rates.values).all(axis=1)
    indices = np.flatnonzero(
        (stamps >= spec["evaluation"][0]) & (stamps < spec["evaluation"][1])
    )
    high = "tier2_high_batch|onset_0_30s"
    low = "tier1_std_batch|onset_0_30s"
    windows = []
    target.mkdir(exist_ok=False)
    for observed, alternate, side in ((high, low, "high"), (low, high, "low")):
        start = 256
        count = 0
        while start + 60 <= len(indices) and count < 3:
            warm, first, last = (
                int(indices[k]) for k in (start - 256, start, start + 59)
            )
            level = spec["tag_calibration"]
            distinct = all(
                totals[i] >= level["p85"]
                if side == "high"
                else totals[i] <= 0.6 * level["p50"]
                for i in range(first, last + 1)
            )
            if (
                distinct
                and valid[warm : last + 1].all()
                and all(tag == observed for tag in tags[first : last + 1])
            ):
                limit = min(spec["evaluation"][1], int(stamps[last]) + 1)
                for label, replacement in (
                    ("observed", None),
                    ("counterfactual", alternate),
                ):
                    identifier = f"{spec['id']}-r3-{side}-{count}-{label}"
                    variant = dict(
                        spec,
                        id=identifier,
                        evaluation=[int(stamps[warm]), limit],
                        r3_window={
                            "start": int(stamps[first]),
                            "observed": observed,
                            "replacement": replacement,
                            "warmup": 256,
                            "rows": 60,
                        },
                    )
                    (target / (identifier + ".json")).write_text(json.dumps(variant))
                windows.append({"first_timestamp": int(stamps[first]), "side": side})
                count += 1
                start += 60
            else:
                start += 1
    (target / "selection.json").write_text(json.dumps(windows))


def extract(directory, machine, output, tagged=False, window_specs=None, instance_cut=None):
    if instance_cut is not None and not tagged:
        raise ValueError("--instance-cut requires --c5")
    if window_specs and not tagged:
        raise ValueError("P1b window selection requires --c5")
    rows = []
    for original_id, fields in enumerate(records(directory, "machine_usage"), 1):
        if fields[0] != machine:
            continue
        if len(fields) != 9:
            raise ValueError(f"invalid machine_usage record {original_id}")
        values, quality = [], {}
        for name, index in zip(FEATURES, (2, 3, 6, 7, 8), strict=True):
            value = float(fields[index]) if fields[index] else math.nan
            if not 0 <= value <= 100:
                quality[name] = "out_of_range" if fields[index] else "source_missing"
            values.append(value if 0 <= value <= 100 else "")
        rows.append((int(fields[1]), original_id, values, quality))
    if not rows:
        raise ValueError(f"no records for {machine}")
    rows.sort()
    stamps = [r[0] for r in rows]
    cut_info = None
    if instance_cut is not None:
        with instance_cut.open("rb") as file:
            cut_info = {
                "sha256": hashlib.file_digest(file, "sha256").hexdigest(),
                "bytes": os.fstat(file.fileno()).st_size,
                "machine_id": machine,
                "expected_parent_archive_sha256": ARCHIVES["batch_instance"][1],
                "parent_verification": "operator-side, not independently measured here",
            }
            file.seek(0)
            intervals = machine_intervals(directory, machine, cut_instances(file, machine))
        tags, totals, thresholds = c5(stamps, intervals)
    elif tagged:
        tags, totals, thresholds = c5(stamps, machine_intervals(directory, machine))
    else:
        tags, totals, thresholds = [], [], {}
    with tempfile.NamedTemporaryFile(mode="w", dir=output.parent, newline="") as tmp:
        writer = csv.writer(tmp)
        writer.writerow(
            ["source_id", "timestamp", *FEATURES, "quality"]
            + (["tag", "tag_available_at"] if tagged else [])
        )
        previous = None
        for i, (timestamp, identifier, values, quality) in enumerate(rows):
            if previous == timestamp:
                raise ValueError(f"duplicate acquisition time {timestamp}")
            writer.writerow(
                [identifier, timestamp, *values, json.dumps(quality)]
                + ([tags[i], timestamp] if tagged else [])
            )
            previous = timestamp
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, output)
    with output.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    features = []
    for name in FEATURES:
        counter = name in ("net_in", "net_out")
        features.append(
            {
                "name": name,
                "kind": "counter" if counter else "instantaneous",
                "unit": "normalized" if counter else "%",
                "engine_unit": "normalized/10s" if counter else "%",
            }
        )
    tables = (
        ["machine_usage", "batch_instance", "batch_task"]
        if tagged
        else ["machine_usage"]
    )
    spec = {
        "schema": "local-replay-v1",
        "id": "replay-" + machine + ("" if tagged else "-core") + "-longest",
        "reference_policy": "LONGEST_CONTIGUOUS",
        "dataset": "Alibaba Cluster Trace",
        "version": "v2018",
        "origin": BASE,
        "time_origin": "seconds from trace origin",
        "equipment_id": machine,
        "stream_id": "alibaba/v2018/" + machine,
        "reference": [0, 259200],
        "evaluation": [345600, 691200],
        "tag_source": "C5_phase_x_batch_tier" if tagged else None,
        "sampling_interval": 10,
        "rate_time_unit": 10,
        "csv_sha256": sha,
        "quality_column": True,
        "features": features,
        "archives": {t: ARCHIVES[t][1] for t in tables},
        "tag_calibration": thresholds,
    }
    if cut_info is not None:
        del spec["archives"]["batch_instance"]
        spec["batch_instance_cut"] = cut_info
    if window_specs:
        write_window_specs(window_specs, spec, rows, tags, totals)
    print(json.dumps(spec, allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "verify"):
        sub.add_parser(name).add_argument("tables", nargs="+", choices=ARCHIVES)
    cut = sub.add_parser("extract")
    cut.add_argument(
        "--window-specs", type=Path, help="new directory for paired R3 deployment specs"
    )
    cut.add_argument(
        "--c5", action="store_true", help="join causal batch plan metadata"
    )
    cut.add_argument("--instance-cut", type=Path, help="gzip of original line number + batch_instance columns")
    cut.add_argument("machine")
    cut.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "extract":
        extract(args.directory, args.machine, args.output, args.c5, args.window_specs, args.instance_cut)
    else:
        args.directory.mkdir(exist_ok=True, parents=True)
        for table in args.tables:
            if args.command == "fetch":
                fetch(args.directory, table)
            else:
                verify(args.directory / f"{table}.tar.gz", table)


if __name__ == "__main__":
    main()
