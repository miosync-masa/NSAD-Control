"""PR #25: has the branch touched anything it declared out of bounds?

The handover states the product code, the official tag and the existing audit evidence are
unchanged. This probe asks git directly: it diffs the merge base against the PR head and
classifies every changed path, instead of trusting the declaration.

    python probe_protected_paths.py GIT_DIR MERGE_BASE HEAD_SHA MAIN_SHA TAG OUT.json
"""
import json
import subprocess
import sys
from pathlib import Path

GIT_DIR, MERGE_BASE, HEAD, MAIN, TAG, OUT = (str(a) for a in sys.argv[1:7])


def git(*args):
    return subprocess.run(["git", "-C", GIT_DIR, *args],
                          capture_output=True, text=True, check=True).stdout


PROTECTED = {
    "product_backend": "backend/",
    "product_frontend": "frontend/",
    "product_scripts": "scripts/",
    "pinned_wheel_pin": "deploy/",
    "existing_evidence_p1_1": "docs/qa/independent-control-p1-1/",
    "existing_evidence_p2": "docs/qa/independent-control-p2/",
    "stage2_evidence": "docs/qa/control-p3-1/",
    "ci": ".github/",
}

changed = [p for p in git("diff", "--name-only", f"{MERGE_BASE}..{HEAD}").splitlines() if p]
out = {
    "merge_base": MERGE_BASE.strip(),
    "head": HEAD.strip(),
    "main": MAIN.strip(),
    "changed_paths": sorted(changed),
    "changed_count": len(changed),
    "touched_protected": {},
}
for label, prefix in PROTECTED.items():
    hits = sorted(p for p in changed if p.startswith(prefix))
    out["touched_protected"][label] = hits

out["tag"] = {
    "name": TAG,
    "commit": git("rev-list", "-n", "1", TAG).strip(),
    "reachable_from_main": subprocess.run(
        ["git", "-C", GIT_DIR, "merge-base", "--is-ancestor", TAG, MAIN],
        check=False).returncode == 0,
    "touched_by_branch": False,  # a branch cannot move a tag; recorded for completeness
}
out["verdict"] = {
    "no_protected_path_touched": all(v == [] for v in out["touched_protected"].values()),
    "every_change_under_audit_or_docs_qa_hardening": all(
        p.startswith(("audit/", "docs/qa/audit-tooling-hardening/")) for p in changed),
    "changed_count": len(changed),
}
Path(OUT).write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps({"verdict": out["verdict"],
                  "touched_protected": out["touched_protected"],
                  "tag": out["tag"],
                  "changed_paths": out["changed_paths"]},
                 indent=1, sort_keys=True, ensure_ascii=False))
