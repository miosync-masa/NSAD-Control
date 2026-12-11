"""Aggregate the complete finite Control export by recorded tag and engine status."""

import argparse
import json
from collections import Counter
from pathlib import Path


def summarize(records, manifest):
    tags = {}
    joint = Counter()
    same_rows = Counter()
    pre = Counter()
    events = Counter()
    last_tag = None
    switches = 0
    supported = set(manifest["supported_tags"])
    n = 0
    terminal = False
    for line in records:
        r = json.loads(line)
        if terminal or r["row"] != n:
            raise ValueError("invalid sequence or extra terminal")
        for e in r["events"]:
            events[
                (e.get("engine") or e.get("origin") or "control") + "/" + e["type"]
            ] += 1
        if r["kind"] == "end":
            terminal = True
            continue
        if (
            r["kind"] != "frame"
            or r["tag"] != r["recorded_tag"]
            or r["counterfactual_tag"]
        ):
            raise ValueError("expected a recorded measurement")
        tag = r["tag"]
        if r["tag_supported"] != (tag in supported):
            raise ValueError("tag support disagrees with fitted model")
        switches += int(last_tag is not None and last_tag != tag)
        last_tag = tag
        entry = tags.setdefault(tag, {"core": Counter(), "phase2": Counter()})
        cs, ps = r["core"]["status"], r["phase2"]["status"]
        entry["core"][cs] += 1
        entry["phase2"][ps] += 1
        joint[cs + "/" + ps] += 1
        if r["core"]["observable"] and r["phase2"]["observable"]:
            same_rows["both_observable"] += 1
            same_rows["core_alarm"] += int(cs == "OBSERVED_ALARM")
            same_rows["phase2_alarm"] += int(ps == "OBSERVED_ALARM")
        if tag in supported:
            pre["supported_tag_rows"] += 1
        pre["observable_rate_inputs"] += int(r["preprocessor"]["observable"])
        n += 1
    if not terminal or n != manifest["evaluation_rows"]:
        raise ValueError("incomplete export")
    return {
        "rows": n,
        "tag_switches": switches,
        "support": pre,
        "by_tag": tags,
        "status_pairs": joint,
        "jointly_observable": same_rows,
        "events": events,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("records", type=Path)
    cli.add_argument("manifest", type=Path)
    args = cli.parse_args()
    with args.records.open() as data:
        print(
            json.dumps(
                summarize(data, json.loads(args.manifest.read_bytes())), allow_nan=False
            )
        )
