"""Independent differential closure audit of NSAD-Control PR #25 (F04/F05).

Reads only the evidence this audit produced itself and decides the verdict from it. Every
gate is fail-closed: a missing file, a missing key or a value of the wrong type fails the
gate with that reason rather than raising, so an absent measurement can never read as a
pass. Findings are declared up front and cross-checked in both directions -- a failing gate
with no finding, or a finding whose gates all pass, is itself a NO-GO.

    python summarize_p25.py RAW_DIR OUT.json

Exit code: 0 GO, 1 NO-GO, 3 CONDITIONAL GO.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

CRIT = "Critical"
SEV = {"Observation": 0, "Minor": 1, "Major": 2, CRIT: 3}

GO, NO_GO, CONDITIONAL = 0, 1, 3


class Evidence:
    """The audit's own raw records, read once and served fail-closed."""

    def __init__(self, raw: Path) -> None:
        self.raw = raw
        self._cache: dict[str, Any] = {}
        self.load_errors: dict[str, str] = {}

    def doc(self, name: str) -> Any:
        if name in self._cache:
            return self._cache[name]
        path = self.raw / name
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.load_errors[name] = "missing"
            value = None
        except (OSError, ValueError) as exc:
            self.load_errors[name] = f"unreadable: {exc}"
            value = None
        self._cache[name] = value
        return value

    def at(self, name: str, *keys: Any) -> Any:
        """Walk into a document. Any missing step yields None, never an exception."""
        node = self.doc(name)
        for key in keys:
            if isinstance(node, dict):
                if key not in node:
                    return None
                node = node[key]
            elif isinstance(node, list) and isinstance(key, int):
                if key >= len(node) or key < -len(node):
                    return None
                node = node[key]
            else:
                return None
        return node


def is_true(value: Any) -> bool:
    """Strictly True. 1, "true" and truthy objects are not a pass."""
    return value is True


# --------------------------------------------------------------------------- gates


AGGREGATORS = ("control-p1-1", "control-p2")


def matrix_rows(ev: Evidence, cid: str) -> dict[str, Any]:
    """Both aggregators' records for one matrix case, keyed by aggregator."""
    return {a: ev.at("routes_matrix.json", "detail", f"{cid} :: {a}") for a in AGGREGATORS}


def classify(row: Any) -> str | None:
    """Re-derive the outcome class from the CLI's own output, not from a stored label.

    accepted: exit 0, GO, Standard approved alone, and the independent Optimized audit
    still recorded as not completed and not executed.
    refused: a non-zero exit with no GO and no route approved -- fail-closed either as
    NO-GO (a semantic contradiction) or INDETERMINATE (a type or evidence violation).
    """
    if not isinstance(row, dict):
        return None
    rc, overall, routes = row.get("rc"), row.get("overall"), row.get("approved_routes")
    if (rc == 0 and overall == "GO" and routes == ["Standard"]
            and row.get("independent_audit_completed") is False
            and row.get("independently_executed") is False):
        return "standard_only"
    if rc != 0 and overall != "GO" and not routes:
        return "refused"
    return "unclassified"


def gate_matrix_case(cid: str, expect: str) -> Callable[[Evidence], tuple[bool, str]]:
    """Both aggregators classified one matrix case as this audit specified beforehand."""

    def check(ev: Evidence) -> tuple[bool, str]:
        declared = ev.at("routes_matrix.json", "detail", f"{cid} :: case", "expectation")
        if declared != expect:
            return False, (f"case {cid}: the probe recorded the expectation {declared!r}, this gate "
                           f"asserts {expect!r}: the two must agree")
        rows = matrix_rows(ev, cid)
        got = {a: classify(r) for a, r in rows.items()}
        if any(v is None for v in got.values()):
            return False, f"case {cid}: not run in {[a for a, v in got.items() if v is None]}"
        bad = {a: v for a, v in got.items() if v != expect}
        if bad:
            return False, f"case {cid}: expected {expect} in both aggregators, got {bad}"
        return True, f"case {cid} ({ev.at('routes_matrix.json', 'detail', f'{cid} :: case', 'description')}): {expect} in both aggregators"

    return check


def gate_matrix_detail(cid: str, needle: str) -> Callable[[Evidence], tuple[bool, str]]:
    """The fallback reason recorded for a case carries the attribution this audit expected."""

    def check(ev: Evidence) -> tuple[bool, str]:
        rows = matrix_rows(ev, cid)
        if any(not isinstance(r, dict) for r in rows.values()):
            return False, f"case {cid}: not run in every aggregator"
        missing = [a for a, r in rows.items() if needle not in str(r.get("unexecuted_detail") or "")]
        if missing:
            return False, f"case {cid}: {needle!r} absent from the recorded reason in {missing}"
        return True, f"case {cid}: both aggregators attribute the fallback with {needle!r}"

    return check


def g_matrix_complete(ev: Evidence) -> tuple[bool, str]:
    doc = ev.doc("routes_matrix.json")
    if not isinstance(doc, dict):
        return False, "routes_matrix.json: missing"
    unexpected = doc.get("unexpected")
    if not is_true(doc.get("all_as_expected")) or unexpected not in ([], None):
        return False, f"the matrix disagreed with its own specification: {unexpected}"
    runs, cases = doc.get("runs"), doc.get("cases")
    if not isinstance(runs, int) or runs < 28 or not isinstance(cases, int) or cases < 14:
        return False, f"only {cases} cases / {runs} runs recorded"
    return True, f"{cases} cases x {len(AGGREGATORS)} aggregators = {runs} runs, all as specified"


def g_scope_never_promoted(ev: Evidence) -> tuple[bool, str]:
    detail = ev.at("routes_matrix.json", "detail")
    if not isinstance(detail, dict):
        return False, "routes_matrix.json: detail missing"
    # Every run the aggregator did not refuse, not only the ones already classified as
    # Standard-only: a widened scope must not be able to drop out of this gate's view.
    accepting = {k: v for k, v in detail.items()
                 if isinstance(v, dict) and v.get("rc") == 0 and v.get("overall") == "GO"}
    if not accepting:
        return False, "no accepting case in the matrix: nothing to check"
    wrong = [k for k, v in accepting.items()
             if v.get("approved_routes") != ["Standard"]
             or v.get("independent_audit_completed") is not False
             or v.get("independently_executed") is not False]
    if wrong:
        return False, f"approval scope widened in {wrong}"
    claimed = detail.get("L :: control-p2")
    if not isinstance(claimed, dict) or claimed.get("recorded_independent_optimized_audit_completed") is not True:
        return False, "the case that claims a completed Optimized audit was not exercised"
    return True, (f"all {len(accepting)} accepting runs approve Standard only with "
                  "independent_audit_completed false, including the record that claims otherwise")


COERCED = ("nested_bool_as_int", "nested_bool_as_float",
           "nested_bool_as_string", "nested_bool_mixed")


def nested_case(ev: Evidence, cid: str) -> dict[str, Any] | None:
    row = ev.at("nested_types.json", "cases", cid)
    return row if isinstance(row, dict) else None


def nested_refusal(row: dict[str, Any]) -> str | None:
    """The outcome class of one substitution, re-derived from the CLI's own output.

    A refusal is any fail-closed outcome: a non-zero exit, no GO and no approved route.
    The reported weakness was that a coerced container PASSED and produced GO, so both
    NO-GO (a semantic failure) and INDETERMINATE (a type violation) refuse it; which of
    the two is recorded, not treated as a difference in strength.
    """
    rc, overall, routes = row.get("rc"), row.get("overall"), row.get("approved_routes")
    if rc == 0 or overall == "GO" or routes:
        return None
    return str(overall)


def g_nested_refused(ev: Evidence) -> tuple[bool, str]:
    if not is_true(ev.at("nested_types.json", "field_exists")):
        return False, "the reported field is not present in the evidence tree"
    if ev.at("nested_types.json", "original_value") != {"core": True, "phase2": True}:
        return False, "the field does not hold the value the finding named"
    rows = {c: nested_case(ev, c) for c in COERCED}
    absent = [c for c, r in rows.items() if r is None]
    if absent:
        return False, f"substitutions not exercised: {absent}"
    classes = {c: nested_refusal(r) for c, r in rows.items()}
    accepted = {c: rows[c].get("overall") for c, v in classes.items() if v is None}
    if accepted:
        return False, f"a coerced container was accepted: {accepted}"
    return True, f"all four coerced substitutions refused: {classes}"


def g_nested_names_field(ev: Evidence) -> tuple[bool, str]:
    rows = {c: nested_case(ev, c) for c in COERCED}
    if any(r is None for r in rows.values()):
        return False, "a substitution was not exercised"
    silent = [c for c, r in rows.items()
              if not any("identity_match" in str(d)
                         for d in (list(r.get("failed_detail") or [])
                                   + list(r.get("indeterminate_detail") or [])))]
    if silent:
        return False, f"the refusal does not name the offending field in {silent}"
    return True, "every refusal names checkpoint_midpoint_17166.restored_from.identity_match"


def g_nested_false_is_no_go(ev: Evidence) -> tuple[bool, str]:
    row = nested_case(ev, "nested_bool_false")
    if row is None:
        return False, "the explicitly wrong boolean was not exercised"
    if nested_refusal(row) is None:
        return False, f"an explicitly wrong boolean was accepted: {row.get('overall')}"
    if row.get("overall") != "NO-GO":
        return False, f"an explicitly wrong boolean is refused as {row.get('overall')}, not NO-GO"
    return True, "an explicitly wrong boolean is refused as NO-GO"


def g_nested_baseline(ev: Evidence) -> tuple[bool, str]:
    row = nested_case(ev, "baseline")
    if row is None:
        return False, "the unmodified tree was not exercised"
    if row.get("rc") != 0 or row.get("overall") != "GO":
        return False, ("the unmodified evidence tree does not reach GO: the probe is not sound, "
                       f"got exit {row.get('rc')} / {row.get('overall')}")
    return True, "the unmodified evidence tree still reaches GO under the same probe"


def suite(ev: Evidence, name: str) -> dict[str, Any]:
    value = ev.at("suites.json", "runs", name)
    return value if isinstance(value, dict) else {}


def gate_suite(name: str, expected: int | None) -> Callable[[Evidence], tuple[bool, str]]:
    """A named suite ran green here.

    With `expected`, the pass count must equal the figure the handover reports, so a suite
    that silently collects fewer tests cannot stand in for the reported one. With None the
    handover reports no figure, and the gate only requires a green run that collected
    something; the count is recorded for the report.
    """

    def check(ev: Evidence) -> tuple[bool, str]:
        run = suite(ev, name)
        if not run:
            return False, f"suites.json: {name} not recorded"
        if run.get("rc") != 0:
            return False, f"{name}: exit {run.get('rc')} ({run.get('summary_line')})"
        if run.get("failed"):
            return False, f"{name}: {run.get('failed')} failing ({run.get('summary_line')})"
        passed = run.get("passed")
        if not isinstance(passed, int) or passed <= 0:
            return False, f"{name}: no passing tests were counted ({run.get('summary_line')})"
        if expected is not None and passed != expected:
            return False, f"{name}: {passed} passed, the handover reports {expected}"
        return True, f"{name}: {passed} passed, exit 0"

    return check


def g_contract_both_thread_counts(ev: Evidence) -> tuple[bool, str]:
    one = suite(ev, "contract_suite_head_1thread")
    two = suite(ev, "contract_suite_head_2threads")
    if not one or not two:
        return False, "suites.json: a thread-count run is missing"
    if one.get("rc") != 0 or two.get("rc") != 0:
        return False, f"exit codes {one.get('rc')} and {two.get('rc')}"
    if one.get("passed") != two.get("passed"):
        return False, f"{one.get('passed')} vs {two.get('passed')} passing between thread counts"
    return True, f"{one.get('passed')} passing at both 1 and 2 OpenBLAS threads"


def g_historical_verdicts(ev: Evidence) -> tuple[bool, str]:
    v = ev.at("cli_nonregression.json", "verdict")
    if not isinstance(v, dict):
        return False, "cli_nonregression.json: verdict missing"
    diffs = ev.at("cli_nonregression.json", "differences")
    if not is_true(v.get("verdicts_preserved")) or diffs not in ([], None):
        return False, f"a historical verdict changed across the fix: {diffs}"
    if not is_true(v.get("every_case_decided")):
        return False, "a case produced no verdict at all"
    return True, (f"{v.get('cases')} CLI argument sets keep their exit code, verdict and "
                  "approved routes across the fix")


def g_required_gate_counts(ev: Evidence) -> tuple[bool, str]:
    after = ev.at("cli_nonregression.json", "after")
    if not isinstance(after, dict):
        return False, "cli_nonregression.json: after missing"
    want = {"p1_1.plain": (26, 26), "p2.plain": (21, 21)}
    bad = []
    for key, (passed, total) in want.items():
        row = after.get(key)
        if not isinstance(row, dict):
            bad.append(f"{key}: not recorded")
        elif (row.get("required_passed"), row.get("required_total")) != (passed, total):
            bad.append(f"{key}: {row.get('required_passed')}/{row.get('required_total')}"
                       f" (expected {passed}/{total})")
    if bad:
        return False, "; ".join(bad)
    return True, "P1.1 26/26 and P2 21/21 required gates at the audited head"


def g_wheel(ev: Evidence) -> tuple[bool, str]:
    doc = ev.doc("wheel_84.json")
    if not isinstance(doc, dict):
        return False, "wheel_84.json: missing"
    pin = "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0"
    if doc.get("wheel_sha256") != pin or doc.get("installed_wheel_sha256") != pin:
        return False, f"wheel SHA-256 is not the pinned one: {doc.get('wheel_sha256')}"
    if not is_true(doc.get("wheel_sha256_matches_pin")):
        return False, "the wheel does not match deploy/nsad_pin.json"
    if doc.get("installed_wheel_files_verified") != 84:
        return False, f"{doc.get('installed_wheel_files_verified')} installed files verified, not 84"
    return True, "pinned wheel SHA-256 matches and 84 installed files verify"


def g_stage2_manifest(ev: Evidence) -> tuple[bool, str]:
    v = ev.at("integration.json", "verdict")
    if not isinstance(v, dict):
        return False, "integration.json: verdict missing"
    if not is_true(v.get("stage2_manifest_all_ok")):
        return False, f"manifest entries not OK: {ev.at('integration.json', 'stage2_manifest', 'not_ok')}"
    if v.get("stage2_manifest_files") != 86:
        return False, f"{v.get('stage2_manifest_files')} manifest files OK, not 86"
    return True, "Stage 2 evidence manifest verifies 86/86"


ALLOWED_PREFIXES = ("audit/", "docs/qa/audit-tooling-hardening/")


def g_protected_paths(ev: Evidence) -> tuple[bool, str]:
    """Re-derived from the changed-path list itself, not from the probe's own summary."""
    touched = ev.at("protected_paths.json", "touched_protected")
    changed = ev.at("protected_paths.json", "changed_paths")
    if not isinstance(touched, dict) or not isinstance(changed, list) or not changed:
        return False, "protected_paths.json: the changed-path record is missing or empty"
    hits = {label: paths for label, paths in touched.items() if paths}
    if hits:
        return False, f"protected paths changed: {hits}"
    outside = [p for p in changed if not str(p).startswith(ALLOWED_PREFIXES)]
    if outside:
        return False, f"changes outside the declared scope: {outside}"
    return True, (f"{len(changed)} changed paths, all under audit/ or "
                  "docs/qa/audit-tooling-hardening/")


def g_official_tag(ev: Evidence) -> tuple[bool, str]:
    tag = ev.at("protected_paths.json", "tag")
    if not isinstance(tag, dict):
        return False, "protected_paths.json: tag missing"
    main = ev.at("protected_paths.json", "main")
    if tag.get("commit") != main:
        return False, f"tag {tag.get('name')} is at {tag.get('commit')}, main at {main}"
    if not is_true(tag.get("reachable_from_main")):
        return False, "the official tag is not reachable from main"
    return True, f"{tag.get('name')} still points at main ({str(main)[:7]})"


def g_integration(ev: Evidence) -> tuple[bool, str]:
    if not is_true(ev.at("integration.json", "verdict", "integration_conflict_free")):
        return False, f"merge with main reports conflicts: {ev.at('integration.json', 'integration', 'conflict_report_lines')}"
    return True, "three-way merge with main is conflict-free"


def g_ci(ev: Evidence) -> tuple[bool, str]:
    runs = ev.at("ci_state.json", "runs")
    if not isinstance(runs, list) or not runs:
        return False, "ci_state.json: no check runs recorded"
    bad = [r for r in runs if not isinstance(r, dict)
           or r.get("status") != "completed" or r.get("conclusion") != "success"]
    if bad:
        return False, f"check runs not green: {bad}"
    return True, f"{len(runs)}/{len(runs)} check runs succeeded on the audited head"


def g_static_parity(ev: Evidence) -> tuple[bool, str]:
    v = ev.at("integration.json", "verdict")
    if not isinstance(v, dict):
        return False, "integration.json: verdict missing"
    if not is_true(v.get("ruff_unchanged_across_the_fix")):
        return False, f"static findings changed: {ev.at('integration.json', 'static_checks', 'ruff')}"
    if v.get("ruff_findings_on_changed_files") != 6:
        return False, (f"{v.get('ruff_findings_on_changed_files')} static findings on the changed "
                       "Python files, the handover reports 6")
    return True, "static findings identical at base, fix and head; 6 on the changed Python files"


def g_host_is_fallback(ev: Evidence) -> tuple[bool, str]:
    """This audit ran on a Standard-fallback host: state it, so the scope of the run is explicit."""
    for name in ("route-1.json", "route-2.json"):
        doc = ev.doc(name)
        if not isinstance(doc, dict):
            return False, f"{name}: missing"
        req = doc.get("requested_Optimized_result")
        if not isinstance(req, dict):
            return False, f"{name}: requested_Optimized_result missing"
        core = (req.get("core_execution_info") or {}).get("path")
        phase2 = (req.get("phase2_execution_info") or {}).get("path")
        if core != "Standard" or phase2 != "Standard":
            return False, f"{name}: unexpected live paths {core}/{phase2}"
    return True, "both live probes on this host select Standard for Core and Phase 2"


# ----------------------------------------------------- gates that must fail by design


def g_case_inventory_is_35(ev: Evidence) -> tuple[bool, str]:
    """The handover's figure of 35 historical cases is traceable to a case inventory of 35."""
    counts = ev.at("case_inventory.json", "cli_case_ids")
    if not isinstance(counts, dict):
        return False, "case_inventory.json: cli_case_ids missing"
    head = counts.get("head")
    if head != 35:
        return False, (f"the case list holds {head} CLI cases ({counts.get('first')}..{counts.get('last')}), "
                       "the handover reports 35")
    return True, "the case inventory holds 35 cases"


def g_optimized_host_reproduced(ev: Evidence) -> tuple[bool, str]:
    """The Optimized-selecting-host figures were reproduced by this audit, not just reported."""
    doc = ev.doc("route-1.json")
    if not isinstance(doc, dict):
        return False, "route-1.json: missing"
    req = doc.get("requested_Optimized_result") or {}
    if req.get("genuine_optimized_eligible") is not True:
        return False, (f"this audit host ({doc.get('host_cpu_model')}) is not eligible for the "
                       "Optimized route, so the 134/134 on an Optimized-selecting host and the "
                       "129/130 before-state remain developer-reported only")
    return True, "the Optimized route was selected and audited on this host"


def g_pr_is_draft(ev: Evidence) -> tuple[bool, str]:
    """A pull request awaiting an independent audit, with merge prohibited, is a draft."""
    doc = ev.doc("pr_state.json")
    if not isinstance(doc, dict):
        return False, "pr_state.json: missing"
    if doc.get("draft") is not True:
        return False, (f"PR #{doc.get('number')} is open and not a draft "
                       f"(mergeable_state {doc.get('mergeable_state')}) while merge is prohibited")
    return True, "the pull request is a draft"


def g_review_threads_resolved(ev: Evidence) -> tuple[bool, str]:
    """The review threads whose findings this audit closed are resolved on GitHub."""
    v = ev.at("review_threads.json", "verdict")
    if not isinstance(v, dict):
        return False, "review_threads.json: verdict missing"
    unresolved = v.get("unresolved_count")
    if unresolved != 0:
        paths = [t.get("path") for t in (ev.at("review_threads.json", "unresolved") or [])]
        return False, f"{unresolved} review threads are still unresolved: {paths}"
    return True, "every review thread is resolved"


GATES: list[tuple[str, str, Callable[[Evidence], tuple[bool, str]]]] = [
    ("D01", "F04: an eligible host selecting Optimized on both engines is accepted, Standard only",
     gate_matrix_case("A", "standard_only")),
    ("D02", "F04: eligible but both engines fell back is refused",
     gate_matrix_case("B", "refused")),
    ("D03", "F04: a Core-only route switch while eligible is refused",
     gate_matrix_case("C", "refused")),
    ("D04", "F04: a Phase 2-only route switch while eligible is refused",
     gate_matrix_case("D", "refused")),
    ("D05", "F04: Optimized paths claimed on an ineligible runtime are refused",
     gate_matrix_case("E", "refused")),
    ("D06", "F04: a one-sided switch on an ineligible runtime is refused",
     gate_matrix_case("F", "refused")),
    ("D07", "F04: a recorded no-fallback flag contradicting the actual paths is refused",
     gate_matrix_case("K", "refused")),
    ("D08", "F04: a record claiming the independent Optimized audit is complete is still Standard only",
     gate_matrix_case("L", "standard_only")),
    ("D09", "F04: a fallback host carrying an executed-and-audited verdict string is refused",
     gate_matrix_case("M", "refused")),
    ("D10", "F04: every matrix case behaved as this audit specified, in both aggregators",
     g_matrix_complete),
    ("D11", "F05: CPU eligible with an ineligible runtime is accepted and attributed to the runtime",
     gate_matrix_case("G", "standard_only")),
    ("D12", "F05: an ineligible CPU is accepted and attributed to the CPU",
     gate_matrix_case("H", "standard_only")),
    ("D13", "F05: a legacy record without a CPU measurement is accepted and attributed to neither",
     gate_matrix_case("N", "standard_only")),
    ("D14", "F05: an ineligible CPU with an eligible composite verdict is refused as contradictory",
     gate_matrix_case("I", "refused")),
    ("D15", "F05: a runtime field disagreeing with the composite verdict is refused",
     gate_matrix_case("J", "refused")),
    ("D16", "F05: the runtime attribution is worded as such",
     gate_matrix_detail("G", "CPU は適格、実行環境は非適格")),
    ("D17", "F05: the CPU attribution is worded as such",
     gate_matrix_detail("H", "CPU は非適格")),
    ("D18", "F05: an unrecorded CPU measurement is worded as unrecorded, not as ineligible",
     gate_matrix_detail("N", "CPU 単独の適格性は未記録")),
    ("D19", "No accepting case ever widens the approval beyond Standard", g_scope_never_promoted),
    ("D20", "Codex P2: every coerced nested container is refused", g_nested_refused),
    ("D21", "Codex P2: every refusal names the offending field", g_nested_names_field),
    ("D22", "Codex P2: an explicitly wrong boolean is refused", g_nested_false_is_no_go),
    ("D23", "Codex P2: the unmodified evidence tree still reaches GO under the same probe",
     g_nested_baseline),
    ("D24", "The contract suite passes here on a Standard-fallback host",
     gate_suite("contract_suite_head_1thread", 134)),
    ("D25", "The contract suite passes at both OpenBLAS thread counts",
     g_contract_both_thread_counts),
    ("D26", "The contract suite passes on a temporary integration with main",
     gate_suite("contract_suite_integration_1thread", 134)),
    ("D27", "Stage 2 non-regression holds on that integration",
     gate_suite("stage2_suites_integration_1thread", 251)),
    ("D28", "The product's own backend suite still passes at the audited head",
     gate_suite("backend_suite_head_1thread", None)),
    ("D29", "The historical CLI verdicts are preserved across the fix", g_historical_verdicts),
    ("D30", "The required gate counts of the saved evidence are unchanged", g_required_gate_counts),
    ("D31", "The pinned wheel matches its pin and verifies file by file", g_wheel),
    ("D32", "The Stage 2 evidence manifest still verifies", g_stage2_manifest),
    ("D33", "No protected path was touched", g_protected_paths),
    ("D34", "The official Stage 2 tag is untouched", g_official_tag),
    ("D35", "The branch integrates with main without conflict", g_integration),
    ("D36", "Continuous integration is green on the audited head", g_ci),
    ("D37", "Static findings are unchanged across the fix", g_static_parity),
    ("D38", "This audit ran on a Standard-fallback host, and says so", g_host_is_fallback),
    ("D39", "The handover's figure of 35 historical cases is traceable", g_case_inventory_is_35),
    ("D40", "The Optimized-selecting-host figures were reproduced by this audit",
     g_optimized_host_reproduced),
    ("D41", "The pull request is a draft while merge is prohibited", g_pr_is_draft),
    ("D42", "The review threads this audit closed are resolved on GitHub", g_review_threads_resolved),
]

FINDINGS: list[dict[str, Any]] = [
    {
        "id": "P25-01",
        "severity": "Minor",
        "gates": ["D39"],
        "title": "引き継ぎの「既存35ケース」が台帳の件数と一致しない",
        "detail": "受入証拠の件数は追跡できることが条件だが、CLI 判定ケースの台帳は CLI-01〜CLI-25 の 25 件で、"
                  "base と head で同一。判定が維持されていること自体は本監査が独立に確認したが、35 という数の"
                  "出所は特定できない。",
    },
    {
        "id": "P25-02",
        "severity": "Observation",
        "gates": ["D40"],
        "hold": True,
        "title": "実 Optimized 選択環境の数値は開発側報告のままで、独立再現していない",
        "detail": "本監査のホストは Optimized 経路に非適格のため、134/134（実 Optimized 選択環境）と修正前の "
                  "129/130 は再現できない。保留のまま維持し、承認範囲は Standard に限る。",
    },
    {
        "id": "P25-03",
        "severity": "Minor",
        "gates": ["D41"],
        "title": "独立監査待ちの PR が Draft ではない",
        "detail": "マージ禁止のまま open・非 Draft・mergeable_state=clean で、誤マージを止める仕組みがない。",
    },
    {
        "id": "P25-04",
        "severity": "Observation",
        "gates": ["D42"],
        "title": "Codex の 2 件のレビュースレッドが未解決のまま",
        "detail": "挙動としては両方とも閉じていることを本監査が独立に確認したが、GitHub 上は未解決で、"
                  "閉鎖の根拠がスレッドに残っていない。",
    },
]


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        sys.stderr.write(__doc__ or "")
        return NO_GO
    raw, out_path = Path(argv[1]).resolve(), Path(argv[2])
    ev = Evidence(raw)

    seen: set[str] = set()
    outcomes = []
    for gid, description, check in GATES:
        if gid in seen:
            return _bail(out_path, f"duplicate gate id {gid}")
        seen.add(gid)
        try:
            passed, detail = check(ev)
        except Exception as exc:  # noqa: BLE001 -- a gate that cannot decide has not passed
            passed, detail = False, f"gate raised {type(exc).__name__}: {exc}"
        outcomes.append({"id": gid, "description": description,
                         "passed": bool(passed), "detail": detail})

    by_id = {o["id"]: o for o in outcomes}
    declared: set[str] = set()
    findings = []
    for f in FINDINGS:
        gates = f["gates"]
        unknown = [g for g in gates if g not in by_id]
        if unknown:
            return _bail(out_path, f"finding {f['id']} names unknown gates {unknown}")
        if f["severity"] not in SEV:
            return _bail(out_path, f"finding {f['id']} has an unknown severity {f['severity']!r}")
        declared.update(gates)
        if all(by_id[g]["passed"] for g in gates):
            return _bail(out_path, f"finding {f['id']} is declared but every gate it names passed")
        findings.append({**f, "failing_gates": [g for g in gates if not by_id[g]["passed"]]})

    undeclared = sorted(o["id"] for o in outcomes if not o["passed"] and o["id"] not in declared)
    failed = [o["id"] for o in outcomes if not o["passed"]]
    passed_count = len(outcomes) - len(failed)
    worst = max((SEV[f["severity"]] for f in findings), default=-1)
    holds = [f["id"] for f in findings if f.get("hold")]

    if undeclared:
        overall, code = "NO-GO", NO_GO
        reason = f"gates failed with no declared finding: {undeclared}"
    elif worst >= SEV["Major"]:
        overall, code = "NO-GO", NO_GO
        reason = "a Major or Critical finding stands"
    elif findings:
        overall, code = "CONDITIONAL GO", CONDITIONAL
        reason = ("the F04/F05 closures and the reported non-regression hold; "
                  f"{len(findings)} findings and {len(holds)} hold item remain")
    else:
        overall, code = "GO", GO
        reason = "every gate passed and no finding stands"

    report = {
        "audit": "NSAD-Control PR #25 F04/F05 independent differential closure audit",
        "raw_dir": str(raw),
        "evidence_load_errors": ev.load_errors,
        "gates": outcomes,
        "gate_counts": {"total": len(outcomes), "passed": passed_count, "failed": len(failed),
                        "failed_ids": failed},
        "findings": findings,
        "holds": holds,
        "verdict": {"overall": overall, "exit_code": code, "reason": reason,
                    "undeclared_failures": undeclared},
    }
    out_path.write_text(json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(json.dumps({"overall": overall, "exit_code": code,
                      "gate_counts": report["gate_counts"],
                      "findings": [{"id": f["id"], "severity": f["severity"]} for f in findings],
                      "holds": holds, "reason": reason},
                     indent=1, sort_keys=True, ensure_ascii=False))
    return code


def _bail(out_path: Path, reason: str) -> int:
    report = {"verdict": {"overall": "NO-GO", "exit_code": NO_GO, "reason": reason}}
    out_path.write_text(json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    print(json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False))
    return NO_GO


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
