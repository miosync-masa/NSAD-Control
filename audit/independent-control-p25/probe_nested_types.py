"""PR #25: are strict types enforced inside nested evidence containers?

The reported weakness was that a required gate compared whole containers with Python's
coercive equality, so {"core": 1, "phase2": 1} satisfied an expectation of
{"core": true, "phase2": true}. This probe injects exactly that substitution, plus the
mirror cases, into a throwaway copy of the P2 raw evidence and records what each checkout does.

    python probe_nested_types.py REPO PYTHON WORK OUT.json
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO, PY, WORK, OUT = (str(a) for a in sys.argv[1:5])
REPO, WORK = Path(REPO).resolve(), Path(WORK).resolve()
if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)

RAW = REPO / "docs/qa/independent-control-p2/raw"
SUMMARIZE = REPO / "audit/control-p2/summarize.py"
TARGET = "qa_f3_h_http_and_perf.json"


def put(doc, path, value):
    node = doc
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


CASES = {
    "baseline": None,
    "nested_bool_as_int": (["checkpoint_midpoint_17166", "restored_from", "identity_match"],
                           {"core": 1, "phase2": 1}),
    "nested_bool_as_float": (["checkpoint_midpoint_17166", "restored_from", "identity_match"],
                             {"core": 1.0, "phase2": 1.0}),
    "nested_bool_as_string": (["checkpoint_midpoint_17166", "restored_from", "identity_match"],
                              {"core": "true", "phase2": "true"}),
    "nested_bool_mixed": (["checkpoint_midpoint_17166", "restored_from", "identity_match"],
                          {"core": True, "phase2": 1}),
    "nested_bool_false": (["checkpoint_midpoint_17166", "restored_from", "identity_match"],
                          {"core": False, "phase2": False}),
}

original = json.loads((RAW / TARGET).read_text())
probe_path = CASES["nested_bool_as_int"][0]
node = original
for key in probe_path[:-1]:
    node = node.get(key, {})
results = {"field_exists": probe_path[-1] in node,
           "original_value": node.get(probe_path[-1]), "cases": {}}

for name, edit in CASES.items():
    work = WORK / name
    raw = work / "raw"
    work.mkdir(parents=True, exist_ok=True)
    shutil.copytree(RAW, raw)
    if edit is not None:
        doc = json.loads((raw / TARGET).read_text())
        put(doc, *edit)
        (raw / TARGET).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    out = work / "evidence.json"
    proc = subprocess.run([PY, str(SUMMARIZE), str(raw), str(out)],
                          cwd=str(REPO), capture_output=True, text=True, check=False)
    body = json.loads(out.read_text()) if out.is_file() else {}
    verdict = body.get("verdict", {})
    results["cases"][name] = {
        "rc": proc.returncode,
        "overall": verdict.get("overall"),
        "approved_routes": verdict.get("approved_routes"),
        "failed_checks": [c.get("check_id") for c in verdict.get("failed_checks", [])],
        "failed_detail": [c.get("detail", "")[:200] for c in verdict.get("failed_checks", [])][:2],
        "indeterminate_checks": [c.get("check_id") for c in verdict.get("indeterminate_checks", [])],
        "indeterminate_detail": [c.get("detail", "")[:200]
                                 for c in verdict.get("indeterminate_checks", [])][:2],
    }

COERCED = ("nested_bool_as_int", "nested_bool_as_float",
           "nested_bool_as_string", "nested_bool_mixed")


def refused(case):
    """A refusal is any fail-closed outcome: non-zero exit and no GO, with no
    route approved. The Codex P2 finding was that a coerced container PASSED and
    produced GO; NO-GO (semantic failure) and INDETERMINATE (type violation) are
    both refusals of that pass, and the distinction between them is recorded
    rather than treated as a failure of this probe."""
    return (case["rc"] != 0
            and case["overall"] != "GO"
            and not (case.get("approved_routes") or []))


ok = results["cases"]["baseline"]
results["verdict"] = {
    "baseline_is_go": ok["rc"] == 0 and ok["overall"] == "GO",
    "every_coerced_substitution_refused": all(refused(results["cases"][n]) for n in COERCED),
    "every_coerced_substitution_names_the_field": all(
        any("identity_match" in d for d in (results["cases"][n]["failed_detail"]
                                            + results["cases"][n]["indeterminate_detail"]))
        for n in COERCED),
    "an_explicit_false_is_refused": refused(results["cases"]["nested_bool_false"]),
    "refusal_classes": {n: results["cases"][n]["overall"] for n in COERCED},
}
Path(OUT).write_text(json.dumps(results, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps({"field_exists": results["field_exists"],
                  "original_value": results["original_value"],
                  "verdict": results["verdict"],
                  "cases": {k: {"rc": v["rc"], "overall": v["overall"],
                                "failed": v["failed_checks"],
                                "indeterminate": v["indeterminate_checks"]}
                            for k, v in results["cases"].items()}},
                 indent=1, sort_keys=True, ensure_ascii=False))
