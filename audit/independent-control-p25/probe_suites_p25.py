"""PR #25: re-run every suite the handover reports a figure for, and record the counts.

The handover states 134/134 on both an Optimized-selecting host and a Standard-fallback
host, Stage 2 non-regression 251/251, and no change to the product. This probe runs each
suite itself and records pytest's own tallies, so the report quotes measured numbers rather
than the handover's.

    python probe_suites_p25.py PYTHON OUT.json BASE_REPO HEAD_REPO MERGE_REPO
"""
import json
import re
import subprocess
import sys
from pathlib import Path

PY, OUT, BASE, HEAD, MERGE = (str(a) for a in sys.argv[1:6])

TALLY = re.compile(r"(\d+) (passed|failed|error|errors|skipped|xfailed|xpassed)")

RUNS = [
    ("contract_suite_head_1thread", HEAD, ["audit/test_summarizer_contracts.py"], "1"),
    ("contract_suite_head_2threads", HEAD, ["audit/test_summarizer_contracts.py"], "2"),
    ("contract_suite_base_1thread", BASE, ["audit/test_summarizer_contracts.py"], "1"),
    ("contract_suite_integration_1thread", MERGE, ["audit/test_summarizer_contracts.py"], "1"),
    ("stage2_suites_integration_1thread", MERGE, [
        "audit/control-p3-1-stage2/test_stage2_summarizer.py",
        "audit/control-p3-1-stage2-closure/test_closure_summarizer.py",
        "audit/control-p3-1-stage2-f05-f06/test_f05_f06_summarizer.py",
        "audit/control-p3-1-stage2-f07/test_f07_summarizer.py",
    ], "1"),
    ("backend_suite_head_1thread", HEAD, ["backend/tests"], "1"),
]

out = {"runs": {}}
for name, repo, targets, threads in RUNS:
    repo = Path(repo).resolve()
    env = {"OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
           "OPENBLAS_NUM_THREADS": threads, "PYTHONPATH": str(repo / "backend"),
           "PATH": "/usr/bin:/bin", "HOME": str(Path.home())}
    # No -q here: backend/pyproject.toml already sets addopts = "-q", and a second -q
    # suppresses pytest's final tally, which would leave the count unmeasured.
    proc = subprocess.run([PY, "-m", "pytest", "-p", "no:cacheprovider", *targets],
                          cwd=str(repo), capture_output=True, text=True, env=env, check=False)
    tail = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    counts = {kind: int(n) for n, kind in TALLY.findall(proc.stdout)}
    if not counts:
        counts = {"tally_not_printed": 1}
    out["runs"][name] = {
        "repo": str(repo),
        "targets": targets,
        "OPENBLAS_NUM_THREADS": threads,
        "rc": proc.returncode,
        "summary_line": tail,
        "counts": counts,
        "passed": counts.get("passed", 0),
        "failed": counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0),
    }

r = out["runs"]
out["verdict"] = {
    "head_contract_suite_passes_at_both_thread_counts": all(
        r[k]["rc"] == 0 and r[k]["failed"] == 0
        for k in ("contract_suite_head_1thread", "contract_suite_head_2threads")),
    "head_contract_suite_count": r["contract_suite_head_1thread"]["passed"],
    "base_contract_suite_count": r["contract_suite_base_1thread"]["passed"],
    "base_contract_suite_rc": r["contract_suite_base_1thread"]["rc"],
    "integration_contract_suite_count": r["contract_suite_integration_1thread"]["passed"],
    "stage2_count": r["stage2_suites_integration_1thread"]["passed"],
    "stage2_green": r["stage2_suites_integration_1thread"]["rc"] == 0
    and r["stage2_suites_integration_1thread"]["failed"] == 0,
    "backend_count": r["backend_suite_head_1thread"]["passed"],
    "backend_green": r["backend_suite_head_1thread"]["rc"] == 0
    and r["backend_suite_head_1thread"]["failed"] == 0,
}
Path(OUT).write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps(out["verdict"], indent=1, sort_keys=True, ensure_ascii=False))
