"""Mutation testing of this audit's own aggregator.

A negative-test suite that passes against an aggregator and against a broken aggregator
measures nothing. Each mutant below weakens one gate or one piece of the verdict logic in a
way that should make the audit accept something it must refuse, or report a verdict it did
not reach. A mutant that survives the suite marks a gate this audit is not actually
checking.

    python mutate_p25.py PYTHON AGGREGATOR TESTS RAW_DIR WORK OUT.json
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

PY, AGG, TESTS, RAW, WORK, OUT = (str(a) for a in sys.argv[1:7])
AGG, TESTS, RAW, WORK = Path(AGG).resolve(), Path(TESTS).resolve(), Path(RAW).resolve(), Path(WORK).resolve()

# (id, what it weakens, anchor, replacement)
MUTANTS = [
    ("M01", "strict boolean check accepts truthy substitutes",
     "    return value is True", "    return bool(value)"),
    ("M02", "an accepted case needs only one of its conditions",
     '    if (rc == 0 and overall == "GO" and routes == ["Standard"]',
     '    if (rc == 0 or overall == "GO" or routes == ["Standard"]'),
    ("M03", "an accepted case no longer has to disclaim the Optimized audit",
     ('            and row.get("independent_audit_completed") is False\n'
      '            and row.get("independently_executed") is False):'),
     "            ):"),
    ("M04", "a refusal needs only a non-zero exit",
     '    if rc != 0 and overall != "GO" and not routes:',
     "    if rc != 0:"),
    ("M05", "the gate expectation no longer has to match the probe's",
     '        if declared != expect:', "        if False:"),
    ("M06", "a case classified differently from the specification passes",
     '        bad = {a: v for a, v in got.items() if v != expect}',
     "        bad = {}"),
    ("M07", "a case that was never run passes",
     '        if any(v is None for v in got.values()):', "        if False:"),
    ("M08", "the recorded fallback reason no longer has to carry the attribution",
     '        if missing:\n            return False, f"case {cid}: {needle!r} absent from the recorded reason in {missing}"',
     "        if False:\n            pass"),
    ("M09", "the matrix may disagree with its own specification",
     '    if not is_true(doc.get("all_as_expected")) or unexpected not in ([], None):',
     "    if False:"),
    ("M10", "a partial matrix counts as complete",
     "    if not isinstance(runs, int) or runs < 28 or not isinstance(cases, int) or cases < 14:",
     "    if False:"),
    ("M11b", "the scope gate sees only the runs already classified as Standard-only",
     '                 if isinstance(v, dict) and v.get("rc") == 0 and v.get("overall") == "GO"}',
     '                 if isinstance(v, dict) and classify(v) == "standard_only"}'),
    ("M11", "a widened approval scope passes",
     '    if wrong:\n        return False, f"approval scope widened in {wrong}"',
     "    if False:\n        pass"),
    ("M12", "the case claiming a completed Optimized audit need not be exercised",
     '    if not isinstance(claimed, dict) or claimed.get("recorded_independent_optimized_audit_completed") is not True:',
     "    if False:"),
    ("M13", "a coerced container that exits zero counts as refused",
     '    if rc == 0 or overall == "GO" or routes:', "    if False:"),
    ("M14", "an accepted coerced container passes",
     '    if accepted:\n        return False, f"a coerced container was accepted: {accepted}"',
     "    if False:\n        pass"),
    ("M15", "a refusal that names nothing passes",
     '    if silent:\n        return False, f"the refusal does not name the offending field in {silent}"',
     "    if False:\n        pass"),
    ("M16", "an explicitly wrong boolean may be refused as anything",
     '    if row.get("overall") != "NO-GO":', "    if False:"),
    ("M17", "the probe need not leave the unmodified tree at GO",
     '    if row.get("rc") != 0 or row.get("overall") != "GO":', "    if False:"),
    ("M18", "a suite that exited non-zero passes",
     '        if run.get("rc") != 0:', "        if False:"),
    ("M19", "a suite with failing tests passes",
     '        if run.get("failed"):', "        if False:"),
    ("M20", "a suite count short of the reported figure passes",
     "        if expected is not None and passed != expected:", "        if False:"),
    ("M20b", "a suite that collected nothing counts as green",
     '        if not isinstance(passed, int) or passed <= 0:', "        if False:"),
    ("M21", "the two thread counts may disagree",
     '    if one.get("passed") != two.get("passed"):', "    if False:"),
    ("M22", "a changed historical verdict passes",
     '    if not is_true(v.get("verdicts_preserved")) or diffs not in ([], None):',
     "    if False:"),
    ("M23", "the required gate counts may drift",
     '    if bad:\n        return False, "; ".join(bad)', "    if False:\n        pass"),
    ("M24", "a wheel that is not the pinned one passes",
     '    if doc.get("wheel_sha256") != pin or doc.get("installed_wheel_sha256") != pin:',
     "    if False:"),
    ("M25", "a short installed-file count passes",
     '    if doc.get("installed_wheel_files_verified") != 84:', "    if False:"),
    ("M26", "a short manifest passes",
     '    if v.get("stage2_manifest_files") != 86:', "    if False:"),
    ("M27", "a touched protected path passes",
     '    if hits:\n        return False, f"protected paths changed: {hits}"',
     "    if False:\n        pass"),
    ("M27b", "a change outside the declared scope passes",
     '    if outside:\n        return False, f"changes outside the declared scope: {outside}"',
     "    if False:\n        pass"),
    ("M28", "a moved official tag passes",
     '    if tag.get("commit") != main:', "    if False:"),
    ("M29", "a conflicting merge passes",
     '    if not is_true(ev.at("integration.json", "verdict", "integration_conflict_free")):',
     "    if False:"),
    ("M30", "a failing check run passes",
     '    if bad:\n        return False, f"check runs not green: {bad}"',
     "    if False:\n        pass"),
    ("M31", "new static findings pass",
     '    if v.get("ruff_findings_on_changed_files") != 6:', "    if False:"),
    ("M32", "the case-inventory gate is satisfied by the inventory this audit found",
     "    if head != 35:", "    if head != 25:"),
    ("M33", "an ineligible host counts as having reproduced the Optimized figures",
     '    if req.get("genuine_optimized_eligible") is not True:', "    if False:"),
    ("M34", "a non-draft pull request counts as a draft",
     '    if doc.get("draft") is not True:', "    if False:"),
    ("M35", "unresolved review threads count as resolved",
     "    if unresolved != 0:", "    if False:"),
    ("M36", "a gate may fail with no declared finding",
     "    if undeclared:", "    if False:"),
    ("M37", "a Major finding no longer forces a NO-GO",
     '    elif worst >= SEV["Major"]:', "    elif False:"),
    ("M38", "a finding whose gates all pass is accepted",
     '            return _bail(out_path, f"finding {f[\'id\']} is declared but every gate it names passed")',
     "            pass"),
    ("M39", "duplicate gate ids are accepted",
     '            return _bail(out_path, f"duplicate gate id {gid}")', "            pass"),
    ("M40", "a gate that raises stops the audit instead of failing",
     "        except Exception as exc:  # noqa: BLE001 -- a gate that cannot decide has not passed",
     "        except KeyError as exc:"),
    ("M41", "a missing evidence file is not recorded as missing",
     '            self.load_errors[name] = "missing"', "            pass"),
    ("M42", "a conditional verdict reports a clean exit",
     "GO, NO_GO, CONDITIONAL = 0, 1, 3", "GO, NO_GO, CONDITIONAL = 0, 1, 0"),
]

source = AGG.read_text(encoding="utf-8")
if WORK.exists():
    shutil.rmtree(WORK)
WORK.mkdir(parents=True)

results = {"mutants": {}, "anchor_errors": [], "survivors": []}
for mid, what, anchor, replacement in MUTANTS:
    if source.count(anchor) != 1:
        results["anchor_errors"].append({"id": mid, "occurrences": source.count(anchor),
                                         "anchor": anchor})
        continue
    cell = WORK / mid
    cell.mkdir()
    (cell / AGG.name).write_text(source.replace(anchor, replacement), encoding="utf-8")
    shutil.copyfile(TESTS, cell / TESTS.name)
    shutil.copytree(RAW, cell / "raw")
    proc = subprocess.run([PY, "-m", "pytest", "-p", "no:cacheprovider", "-x", "-q",
                           str(cell / TESTS.name)],
                          cwd=str(cell), capture_output=True, text=True, check=False)
    killed = proc.returncode != 0
    results["mutants"][mid] = {
        "weakens": what,
        "killed": killed,
        "pytest_rc": proc.returncode,
        "summary": (proc.stdout.strip().splitlines() or [""])[-1][:200],
    }
    if not killed:
        results["survivors"].append(mid)

results["verdict"] = {
    "mutants": len(MUTANTS),
    "applied": len(results["mutants"]),
    "killed": sum(1 for m in results["mutants"].values() if m["killed"]),
    "survivors": results["survivors"],
    "anchor_errors": [a["id"] for a in results["anchor_errors"]],
    "all_killed": (results["survivors"] == [] and results["anchor_errors"] == []
                   and len(results["mutants"]) == len(MUTANTS)),
}
Path(OUT).write_text(json.dumps(results, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
print(json.dumps(results["verdict"], indent=1, sort_keys=True, ensure_ascii=False))
