"""Measure a single installed tagged replay through the public HTTP API.

Use a dedicated local server. Leave the exported records on local disk for the
direct-wheel oracle. Use a second process/boot for the cold restore measurement.
"""

import argparse
import json
import time
from collections import Counter
from pathlib import Path

import httpx
import numpy as np


def resync_bytes(url, expected_rows, control, timeout):
    from websockets.sync.client import connect

    cursor = count = log_rows = log_bytes = 0
    deadline = time.monotonic() + timeout
    with connect(
        url.replace("http://", "ws://", 1) + "/ws", proxy=None, max_size=None
    ) as ws:
        while cursor < expected_rows or log_rows < len(control):
            payload = ws.recv(timeout=max(0.01, deadline - time.monotonic()))
            count += len(payload.encode())
            message = json.loads(payload)
            if message["type"] == "records":
                if message["start"] != cursor or any(
                    r["row"] != cursor + i for i, r in enumerate(message["records"])
                ):
                    raise ValueError("WebSocket resync cursor mismatch")
                cursor += len(message["records"])
            if message["type"] == "control":
                if (
                    message["entries"]
                    != control[log_rows : log_rows + len(message["entries"])]
                ):
                    raise ValueError("WebSocket control log differs from REST")
                log_rows += len(message["entries"])
                log_bytes += len(payload.encode())
    return {
        "received_rows": cursor,
        "complete_resync_utf8_bytes": count,
        "control_rows": log_rows,
        "control_bytes": log_bytes,
    }


def replay_after_restart(client, output, checkpoint_id, timeout):
    old_boot = client.get("/api/health").raise_for_status().json()["boot_id"]
    client.post("/api/system/restart").raise_for_status()
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        try:
            boot = client.get("/api/health").raise_for_status().json()["boot_id"]
            if boot != old_boot:
                break
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    else:
        raise TimeoutError("new backend boot")
    tick = time.monotonic()
    client.post(f"/api/checkpoints/{checkpoint_id}/restore").raise_for_status()
    restore_seconds = time.monotonic() - tick
    client.post("/api/session/play", json={"speed": 0}).raise_for_status()
    while (
        not client.get("/api/session").raise_for_status().json()["session"]["finished"]
    ):
        if time.monotonic() >= deadline:
            raise TimeoutError("continuation")
        time.sleep(0.08)

    def stable(line):
        record = json.loads(line)
        record.pop("returned_wall_utc", None)
        record.pop("latency_ms", None)
        return json.dumps(record, sort_keys=True, allow_nan=False)

    count = 0
    with (
        (output / "records.jsonl").open() as previous,
        client.stream("GET", "/api/export/records.jsonl") as response,
    ):
        response.raise_for_status()
        for a, b in zip(previous, response.iter_lines(), strict=True):
            if stable(a) != stable(b):
                raise ValueError(f"cold replay diverges at row {count}")
            count += 1
    return {
        "restore_seconds": restore_seconds,
        "old_boot": old_boot,
        "new_boot": boot,
        "compared_rows": count,
    }


def run(url, identifier, output, timeout, restart):
    with httpx.Client(base_url=url, timeout=timeout, trust_env=False) as client:

        def post(action, **body):
            return (
                client.post("/api/session/" + action, json=body)
                .raise_for_status()
                .json()
            )

        def get(path):
            return client.get("/api/" + path).raise_for_status().json()

        begin = time.monotonic()
        post("start", scenario=identifier)
        boot_seconds = time.monotonic() - begin
        meta = get("session/meta")
        rows = int(meta["scenario"]["rows"])
        # Normal-speed playback must stop on a stable head before any seek or save.
        post("play", speed=1)
        deadline = time.monotonic() + timeout
        while get("session")["session"]["head"] == 0:
            if time.monotonic() >= deadline:
                raise TimeoutError("normal-speed replay never delivered a row")
            time.sleep(0.08)
        post("pause")
        paused = get("session")["session"]["head"]
        time.sleep(0.12)
        if get("session")["session"]["head"] != paused:
            raise ValueError("input advanced while paused")
        midway = rows // 2
        tick = time.monotonic()
        post("seek", row=midway)
        seek_seconds = time.monotonic() - tick
        tick = time.monotonic()
        saved = client.post("/api/checkpoints", json={}).raise_for_status().json()
        save_seconds = time.monotonic() - tick
        # MAX on a fresh epoch ensures that every input row passes through the live pump.
        post("start", scenario=identifier)
        begin = time.monotonic()
        post("play", speed=0)
        deadline = begin + timeout
        while not (status := get("session"))["session"]["finished"]:
            if time.monotonic() >= deadline:
                raise TimeoutError(identifier)
            time.sleep(0.08)
        seconds = time.monotonic() - begin
        latencies = {"core": [], "phase2": []}
        observed = Counter()
        issues = Counter()
        exported = output / "records.jsonl"
        count = file_bytes = 0
        with (
            client.stream("GET", "/api/export/records.jsonl") as response,
            exported.open("x", encoding="utf8") as dest,
        ):
            response.raise_for_status()
            for line in response.iter_lines():
                record = json.loads(line)
                if record["row"] != count or record["seq"] != count:
                    raise ValueError("replay rows missing, duplicated or out of order")
                if record["kind"] == "frame":
                    for name, values in latencies.items():
                        values.append(record["latency_ms"][name])
                        observed[f"{name}:{record[name]['status']}"] += 1
                    for feat, reason in record["source_quality"].items():
                        issues[f"{feat}:{reason}"] += 1
                    for i, reset in enumerate(record["preprocessor"]["counter_reset"]):
                        if reset:
                            issues[
                                meta["deployment"]["feature_names"][i]
                                + ":counter_reset"
                            ] += 1
                    for event in record["events"]:
                        if (
                            event["type"] == "comm_loss"
                            and event["origin"] == "preprocessor"
                        ):
                            issues["acquisition_gap:" + event["raw"]["reason"]] += 1
                dest.write(line + "\n")
                file_bytes += len(line.encode()) + 1
                count += 1
        if count != rows + 1 or any(
            len(values) != rows for values in latencies.values()
        ):
            raise ValueError("incomplete finite replay")
        memory = status["performance"]["state_memory_bytes"]
        rss = Path("/proc") / str(status["server"]["pid"]) / "status"
        rss_kib = None
        if rss.is_file():
            rss_kib = next(
                int(line.split()[1])
                for line in rss.read_text().splitlines()
                if line.startswith("VmRSS:")
            )
        resync = resync_bytes(
            url, count, get("session/control-log")["entries"], timeout
        )
        cold = (
            replay_after_restart(client, output, saved["checkpoint_id"], timeout)
            if restart
            else None
        )
        return {
            "engine_status_counts": dict(observed),
            "acquisition_issue_counts": dict(issues),
            "paused_next_row": paused,
            "resync": resync,
            "cold_restore": cold,
            "checkpoint_member_bytes": sum(
                member["bytes"] for member in saved["files"].values()
            ),
            "source": meta["scenario"],
            "stream_digest": meta["stream_digest"],
            "reference_digest": meta["reference_digest"],
            "routes": {
                name: value["execution_path"]
                for name, value in meta["integrity"].items()
            },
            "evaluation_rows": rows,
            "exported_rows_with_terminal": count,
            "record_bytes": file_bytes,
            "start_seconds": boot_seconds,
            "max_rows_per_second": rows / seconds,
            "max_seconds": seconds,
            "seek_to_middle_seconds": seek_seconds,
            "save_seconds": save_seconds,
            "checkpoint_id": saved["checkpoint_id"],
            "latency_ms": {
                name: dict(
                    zip(
                        ("p50", "p95", "p99"),
                        np.percentile(values, [50, 95, 99]),
                        strict=True,
                    )
                )
                for name, values in latencies.items()
            },
            "end_rss_kib": rss_kib,
            "engine_state_bytes": memory,
        }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("url")
    cli.add_argument("source_id")
    cli.add_argument("output", type=Path)
    cli.add_argument(
        "--restart",
        action="store_true",
        help="restart the dedicated server and compare continuation",
    )
    cli.add_argument("--timeout", type=int, default=3600)
    args = cli.parse_args()
    args.output.mkdir(exist_ok=False)
    report = run(args.url, args.source_id, args.output, args.timeout, args.restart)
    (args.output / "measurement.json").write_text(
        json.dumps(report, allow_nan=False, indent=2) + "\n"
    )
