"""PR #25 F04/F05: do the two aggregator CLIs still judge the historical evidence the same way?

The handover claims the earlier cases keep their exit code, overall verdict and approved
routes across the fix. This probe does not read the developer's expectations: it runs both
real CLIs over the unmodified historical raw trees, with the argument sets their READMEs
document, at two checkouts, and diffs the (exit code, overall, approved_routes) triple.

    python probe_cli_nonregression.py BEFORE_REPO AFTER_REPO PYTHON WORK OUT.json
"""
import json
import subprocess
import sys
from pathlib import Path

BEFORE, AFTER, PY, WORK, OUT = (str(a) for a in sys.argv[1:6])
WORK = Path(WORK).resolve()
WORK.mkdir(parents=True, exist_ok=True)

AGGREGATORS = {
    "p1_1": ("audit/control-p1-1/summarize.py",
             "docs/qa/independent-control-p1-1/raw",
             "docs/qa/independent-control-p1-1/evidence.json"),
    "p2": ("audit/control-p2/summarize.py",
           "docs/qa/independent-control-p2/raw",
           "docs/qa/independent-control-p2/evidence.json"),
}


def arg_sets(hist):
    return {
        "plain": [],
        "compare_existing": ["--compare-existing", hist],
        "require_standard": ["--require-route", "Standard"],
        "require_optimized": ["--require-route", "Optimized"],
    }


def run(repo, which, name, extra, tag):
    script, raw, hist = AGGREGATORS[which]
    repo = Path(repo).resolve()
    out = WORK / f"{tag}_{which}_{name}.json"
    extra = [a.replace("@HIST@", str(repo / hist)) for a in extra]
    proc = subprocess.run([PY, str(repo / script), str(repo / raw), str(out)] + extra,
                          cwd=str(repo), capture_output=True, text=True, check=False)
    body = json.loads(out.read_text()) if out.is_file() else {}
    v = body.get("verdict", {})
    return {
        "rc": proc.returncode,
        "overall": v.get("overall"),
        "approved_routes": v.get("approved_routes"),
        "required_passed": (v.get("gate_counts") or {}).get("required_passed"),
        "required_total": (v.get("gate_counts") or {}).get("required_total"),
    }


results = {"before": {}, "after": {}, "differences": []}
for which in AGGREGATORS:
    for name, extra in arg_sets("@HIST@").items():
        key = f"{which}.{name}"
        b = run(BEFORE, which, name, extra, "before")
        a = run(AFTER, which, name, extra, "after")
        results["before"][key] = b
        results["after"][key] = a
        triple = ("rc", "overall", "approved_routes")
        if any(b[k] != a[k] for k in triple):
            results["differences"].append({"case": key, "before": b, "after": a})

results["verdict"] = {
    "cases": len(results["before"]),
    "verdicts_preserved": results["differences"] == [],
    "every_case_decided": all(c["overall"] is not None for c in results["after"].values()),
}
Path(OUT).write_text(json.dumps(results, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps({"verdict": results["verdict"],
                  "after": results["after"],
                  "differences": results["differences"]},
                 indent=1, sort_keys=True, ensure_ascii=False))
