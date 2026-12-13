"""PR #25: how many historical CLI judgement cases does the branch actually hold?

The handover reports that 35 existing cases keep their judgement. This probe counts the
case inventory in the suite itself, at both checkouts, and records the identifiers, so the
figure can be traced rather than taken on trust.

    python probe_case_inventory.py BASE_REPO HEAD_REPO OUT.json
"""
import json
import re
import sys
from pathlib import Path

BASE, HEAD, OUT = (str(a) for a in sys.argv[1:4])
SUITE = "audit/test_summarizer_contracts.py"
LABEL = re.compile(r'"(CLI-\d+)"')

out = {"suite": SUITE, "cli_case_ids": {}, "ids": {}}
for label, repo in (("base", BASE), ("head", HEAD)):
    text = (Path(repo) / SUITE).read_text(encoding="utf-8")
    ids = sorted(set(LABEL.findall(text)))
    out["ids"][label] = ids
    out["cli_case_ids"][label] = len(ids)

out["cli_case_ids"]["first"] = out["ids"]["head"][0] if out["ids"]["head"] else None
out["cli_case_ids"]["last"] = out["ids"]["head"][-1] if out["ids"]["head"] else None
out["verdict"] = {
    "head_count": out["cli_case_ids"]["head"],
    "base_count": out["cli_case_ids"]["base"],
    "inventory_unchanged_across_the_fix": out["ids"]["base"] == out["ids"]["head"],
    "handover_figure": 35,
    "handover_figure_matches_inventory": out["cli_case_ids"]["head"] == 35,
}
Path(OUT).write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps(out["verdict"], indent=1, sort_keys=True, ensure_ascii=False))
