"""PR #25: does the branch integrate with main, and are the frozen artifacts intact?

Checks three declarations at once, each against its own authority: a three-way merge with
main is conflict-free (git merge-tree), the Stage 2 evidence manifest still verifies
(sha256sum --check), and the static checker reports the same findings before and after the
fix (ruff, compared line by line).

    python probe_integration.py GIT_DIR MAIN_SHA HEAD_SHA MERGE_REPO RUFF BASE FIX HEAD OUT.json
"""
import json
import subprocess
import sys
from pathlib import Path

GIT_DIR, MAIN, HEAD, MERGE_REPO, RUFF, BASE_W, FIX_W, HEAD_W, OUT = (str(a) for a in sys.argv[1:10])

out = {}

mt = subprocess.run(["git", "-C", GIT_DIR, "merge-tree", "--write-tree", MAIN, HEAD],
                    capture_output=True, text=True, check=False)
lines = mt.stdout.strip().splitlines()
out["integration"] = {
    "main": MAIN,
    "head": HEAD,
    "rc": mt.returncode,
    "merged_tree": lines[0] if lines else None,
    "conflict_report_lines": lines[1:],
    "conflict_free": mt.returncode == 0 and len(lines) == 1,
}

manifest = Path(MERGE_REPO) / "docs/qa/control-p3-1/stage2-audit.sha256"
check = subprocess.run(["sha256sum", "--check", str(manifest)],
                       cwd=MERGE_REPO, capture_output=True, text=True, check=False)
rows = [l for l in check.stdout.splitlines() if l.strip()]
out["stage2_manifest"] = {
    "path": "docs/qa/control-p3-1/stage2-audit.sha256",
    "listed": sum(1 for l in manifest.read_text().splitlines() if l.strip()),
    "ok": sum(1 for l in rows if l.endswith(": OK")),
    "not_ok": [l for l in rows if not l.endswith(": OK")],
    "rc": check.returncode,
}

ruff = {}
for label, wt in (("base", BASE_W), ("fix", FIX_W), ("head", HEAD_W)):
    proc = subprocess.run([RUFF, "check", ".", "--output-format=concise"],
                          cwd=wt, capture_output=True, text=True, check=False)
    findings = sorted(l for l in proc.stdout.splitlines() if ": " in l and l[0] not in " [")
    ruff[label] = {"count": len(findings), "findings": findings}
changed_py = ["audit/control-p1-1/summarize.py", "audit/control-p2/summarize.py",
              "audit/test_summarizer_contracts.py", "audit/verdict_gate.py"]
out["static_checks"] = {
    "ruff": {k: {"count": v["count"]} for k, v in ruff.items()},
    "identical_base_fix": ruff["base"]["findings"] == ruff["fix"]["findings"],
    "identical_base_head": ruff["base"]["findings"] == ruff["head"]["findings"],
    "on_changed_python_files": sorted(
        f for f in ruff["head"]["findings"] if any(f.startswith(p + ":") for p in changed_py)),
}
out["static_checks"]["on_changed_python_files_count"] = len(out["static_checks"]["on_changed_python_files"])

out["verdict"] = {
    "integration_conflict_free": out["integration"]["conflict_free"],
    "stage2_manifest_all_ok": (out["stage2_manifest"]["rc"] == 0
                               and out["stage2_manifest"]["not_ok"] == []
                               and out["stage2_manifest"]["ok"] == out["stage2_manifest"]["listed"]),
    "stage2_manifest_files": out["stage2_manifest"]["ok"],
    "ruff_unchanged_across_the_fix": (out["static_checks"]["identical_base_fix"]
                                      and out["static_checks"]["identical_base_head"]),
    "ruff_findings_on_changed_files": out["static_checks"]["on_changed_python_files_count"],
}
Path(OUT).write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps(out["verdict"], indent=1, sort_keys=True, ensure_ascii=False))
