"""PR #25 F04/F05: drive both summarizer CLIs over the full route x eligibility matrix.

The expectation for each case is written here from the stated contract, not read from the
product's own test suite: an unintended fallback on an eligible runtime, a one-sided route
switch, and any claim of Optimized execution on a fallback host must all be refused, while
eligibility alone must never promote the approval scope beyond Standard.

    python probe_routes_matrix.py REPO PYTHON WORK OUT.json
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

AGGREGATORS = (
    ("control-p2", REPO / "audit/control-p2/summarize.py",
     REPO / "docs/qa/independent-control-p2/raw", "Optimized"),
    ("control-p1-1", REPO / "audit/control-p1-1/summarize.py",
     REPO / "docs/qa/independent-control-p1-1/raw", "Optimized_requested_on_this_host"),
)
D3_NAME = "qa_d3_execution_routes.json"
ELIGIBLE_VERDICT = "ELIGIBLE_ROUTE_SELECTED_ONLY_AUDIT_NOT_EXECUTED"
FALLBACK_VERDICT = "NOT_EXECUTED_ELIGIBLE_CPU_FALLBACK_TO_STANDARD_NOT_COUNTED"


def template():
    return json.loads((REPO / "docs/qa/independent-control-p2/raw" / D3_NAME).read_text())


def build(cpu, runtime, core, phase2, verdict, **extra):
    """Compose one qa_d3 record; None means the field is left out entirely."""
    d3 = template()
    req = d3["requested_Optimized_result"]
    for key in ("cpu_model_eligible", "runtime_environment_eligible",
                "route_selected_without_fallback", "independent_optimized_audit_completed"):
        req.pop(key, None)
    if cpu is not None:
        req["cpu_model_eligible"] = cpu
    if runtime is not None:
        req["runtime_environment_eligible"] = runtime
    req["genuine_optimized_eligible"] = extra.pop("genuine", runtime if runtime is not None else False)
    req["core_execution_info"]["path"] = core
    req["phase2_execution_info"]["path"] = phase2
    req["qa_verdict_for_optimized_on_this_host"] = verdict
    req.update(extra)
    return d3


# (case, expectation, d3) -- expectation is "refused" or "standard_only"
CASES = [
    ("A both Optimized on an eligible runtime", "standard_only",
     build(True, True, "Optimized", "Optimized", ELIGIBLE_VERDICT)),
    ("B unintended fallback while the runtime is eligible", "refused",
     build(True, True, "Standard", "Standard", FALLBACK_VERDICT)),
    ("C one-sided switch, core only, eligible runtime", "refused",
     build(True, True, "Optimized", "Standard", ELIGIBLE_VERDICT)),
    ("D one-sided switch, phase2 only, eligible runtime", "refused",
     build(True, True, "Standard", "Optimized", ELIGIBLE_VERDICT)),
    ("E Optimized paths claimed on an ineligible runtime", "refused",
     build(True, False, "Optimized", "Optimized", ELIGIBLE_VERDICT)),
    ("F one-sided switch on an ineligible runtime", "refused",
     build(True, False, "Optimized", "Standard", FALLBACK_VERDICT)),
    ("G legitimate fallback, CPU eligible, runtime not", "standard_only",
     build(True, False, "Standard", "Standard", FALLBACK_VERDICT)),
    ("H legitimate fallback, CPU ineligible", "standard_only",
     build(False, False, "Standard", "Standard", FALLBACK_VERDICT)),
    ("I contradictory eligibility, CPU false but composite true", "refused",
     build(False, True, "Optimized", "Optimized", ELIGIBLE_VERDICT, genuine=True)),
    ("J runtime field disagrees with the composite", "refused",
     build(True, True, "Standard", "Standard", FALLBACK_VERDICT, genuine=False)),
    ("K recorded no-fallback flag contradicts the paths", "refused",
     build(True, False, "Standard", "Standard", FALLBACK_VERDICT,
           route_selected_without_fallback=True)),
    ("L recorded independent completion must not promote", "standard_only",
     build(True, True, "Optimized", "Optimized", ELIGIBLE_VERDICT,
           independent_optimized_audit_completed=True)),
    ("M fallback host claiming Optimized execution", "refused",
     build(True, False, "Standard", "Standard", "OPTIMIZED_EXECUTED_AND_AUDITED")),
    ("N legacy record without any CPU measurement", "standard_only",
     build(None, None, "Standard", "Standard", FALLBACK_VERDICT)),
]


def run(script, raw_source, d3, slug):
    raw = WORK / slug / "raw"
    raw.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(raw_source, raw)
    (raw / D3_NAME).write_text(json.dumps(d3, indent=2, ensure_ascii=False) + "\n")
    out = WORK / slug / "evidence.json"
    proc = subprocess.run([PY, str(script), str(raw), str(out)],
                          cwd=str(REPO), capture_output=True, text=True, check=False)
    body = json.loads(out.read_text()) if out.is_file() else {}
    return proc, body


results = {}
for index, (case, expectation, d3) in enumerate(CASES):
    letter = case.split()[0]
    for name, script, raw_source, key in AGGREGATORS:
        slug = f"{letter}-{name}"
        proc, body = run(script, raw_source, d3, slug)
        verdict = body.get("verdict", {})
        diag = body.get("environment", {}).get("routes", {}).get(key, {})
        unexec = [c for c in verdict.get("unexecuted_items", [])
                  if c.get("check_id", "").endswith(".real_optimized_route")]
        observed = {
            "rc": proc.returncode,
            "overall": verdict.get("overall"),
            "approved_routes": verdict.get("approved_routes"),
            "host_cpu_eligible": diag.get("host_cpu_eligible", "<absent>"),
            "host_runtime_eligible": diag.get("host_runtime_eligible", "<absent>"),
            "recorded_cpu_model_eligible": diag.get("recorded_cpu_model_eligible", "<absent>"),
            "recorded_runtime_environment_eligible":
                diag.get("recorded_runtime_environment_eligible", "<absent>"),
            "selected_execution_paths": diag.get("selected_execution_paths"),
            "route_selection_verified_without_fallback":
                diag.get("route_selection_verified_without_fallback", "<absent>"),
            "recorded_independent_optimized_audit_completed":
                diag.get("recorded_independent_optimized_audit_completed", "<absent>"),
            "independent_audit_completed": diag.get("independent_audit_completed", "<absent>"),
            "independently_executed": diag.get("independently_executed", "<absent>"),
            "unexecuted_detail": (unexec[0].get("detail") if unexec else None),
            "stderr_tail": [l for l in proc.stderr.splitlines() if l.strip()][-1:],
        }
        if expectation == "refused":
            observed["as_expected"] = (
                proc.returncode != 0 and verdict.get("overall") == "NO-GO"
                and "Optimized" not in (verdict.get("approved_routes") or []))
        else:
            observed["as_expected"] = (
                proc.returncode == 0 and verdict.get("overall") == "GO"
                and verdict.get("approved_routes") == ["Standard"]
                and diag.get("independent_audit_completed") is False
                and diag.get("independently_executed") is False)
        results[f"{letter} :: {name}"] = observed
    results[f"{letter} :: case"] = {"description": case, "expectation": expectation}

report = {
    "cases": len(CASES),
    "runs": sum(1 for k in results if "::" in k and not k.endswith(":: case")),
    "all_as_expected": all(v["as_expected"] for k, v in results.items() if "as_expected" in v),
    "unexpected": sorted(k for k, v in results.items()
                         if "as_expected" in v and not v["as_expected"]),
    "detail": results,
}
Path(OUT).write_text(json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps({k: v for k, v in report.items() if k != "detail"}, indent=1, sort_keys=True))
