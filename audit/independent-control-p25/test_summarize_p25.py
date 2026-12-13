"""Negative tests for this audit's own aggregator.

An aggregator that only ever sees sound evidence proves nothing: these tests feed it
missing files, corrupt files, forged pass labels and self-contradictory registries, and
require it to refuse. They also pin the published verdict, so a later edit that changes it
has to change a test as well.

    python -m pytest -q audit/test_summarize_p25.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
AGG = HERE / "summarize_p25.py"


def _raw_dir() -> Path:
    """Where this audit's own evidence lives, in the repository or in a mutation cell."""
    if "P25_RAW" in os.environ:
        return Path(os.environ["P25_RAW"]).resolve()
    for candidate in (HERE / "raw",
                      HERE.parent / "raw",
                      HERE.parent.parent / "docs/qa/independent-control-p25/raw"):
        if candidate.is_dir():
            return candidate.resolve()
    raise AssertionError("the audit's raw evidence directory was not found")


RAW = _raw_dir()


def _module():
    spec = importlib.util.spec_from_file_location("summarize_p25_under_test", AGG)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AGGMOD = _module()


def run(raw: Path, out: Path) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run([sys.executable, str(AGG), str(raw), str(out)],
                          capture_output=True, text=True, check=False)
    body = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}
    assert body, f"the aggregator wrote no report (stderr: {proc.stderr[-400:]})"
    return proc.returncode, body


def copy_raw(tmp_path: Path) -> Path:
    dest = tmp_path / "raw"
    shutil.copytree(RAW, dest)
    return dest


def edit(raw: Path, name: str, mutate: Callable[[Any], None]) -> None:
    path = raw / name
    doc = json.loads(path.read_text(encoding="utf-8"))
    mutate(doc)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def gate(body: dict[str, Any], gid: str) -> dict[str, Any]:
    for g in body["gates"]:
        if g["id"] == gid:
            return g
    raise AssertionError(f"gate {gid} absent from the report")


# ------------------------------------------------------------------ the published verdict


def test_the_recorded_evidence_yields_the_published_verdict(tmp_path: Path) -> None:
    rc, body = run(RAW, tmp_path / "out.json")
    assert rc == 3
    assert body["verdict"]["overall"] == "CONDITIONAL GO"
    assert body["verdict"]["undeclared_failures"] == []
    assert body["gate_counts"]["failed_ids"] == ["D39", "D40", "D41", "D42"]
    assert [f["id"] for f in body["findings"]] == ["P25-01", "P25-02", "P25-03", "P25-04"]
    assert body["holds"] == ["P25-02"]
    assert body["evidence_load_errors"] == {}


def test_the_registry_is_internally_consistent() -> None:
    ids = [gid for gid, _, _ in AGGMOD.GATES]
    assert len(ids) == len(set(ids))
    known = set(ids)
    for f in AGGMOD.FINDINGS:
        assert f["severity"] in AGGMOD.SEV
        assert f["gates"], f"finding {f['id']} names no gate"
        assert set(f["gates"]) <= known, f"finding {f['id']} names an unknown gate"
    assert len({f["id"] for f in AGGMOD.FINDINGS}) == len(AGGMOD.FINDINGS)
    assert (AGGMOD.GO, AGGMOD.NO_GO, AGGMOD.CONDITIONAL) == (0, 1, 3)


# ------------------------------------------------------------------------- fail-closed


def test_a_missing_evidence_file_fails_its_gates_instead_of_passing(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    (raw / "routes_matrix.json").unlink()
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert body["evidence_load_errors"]["routes_matrix.json"] == "missing"
    for gid in ("D01", "D02", "D10", "D19"):
        assert not gate(body, gid)["passed"]
    assert "D01" in body["verdict"]["undeclared_failures"]


def test_corrupt_evidence_fails_closed(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    (raw / "nested_types.json").write_text("{ not json", encoding="utf-8")
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert "unreadable" in body["evidence_load_errors"]["nested_types.json"]
    for gid in ("D20", "D21", "D22", "D23"):
        assert not gate(body, gid)["passed"]


def test_an_empty_evidence_directory_is_a_no_go(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    rc, body = run(empty, tmp_path / "out.json")
    assert rc == 1
    assert body["verdict"]["overall"] == "NO-GO"
    assert body["gate_counts"]["passed"] == 0


# ------------------------------------------------------- forged labels do not satisfy gates


def test_a_forged_pass_label_does_not_satisfy_the_completeness_gate(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json",
         lambda d: (d.__setitem__("all_as_expected", True),
                    d.__setitem__("unexpected", ["B :: control-p2"])))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D10")["passed"]


def test_a_case_marked_as_expected_is_still_reclassified_from_the_cli_output(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)

    def accept_b(d: Any) -> None:
        row = d["detail"]["B :: control-p2"]
        row["as_expected"] = True
        row["rc"] = 0
        row["overall"] = "GO"
        row["approved_routes"] = ["Standard"]
        row["independent_audit_completed"] = False
        row["independently_executed"] = False

    edit(raw, "routes_matrix.json", accept_b)
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D02")["passed"]
    assert "standard_only" in gate(body, "D02")["detail"]


def test_a_disagreement_between_probe_and_gate_expectation_fails(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json",
         lambda d: d["detail"]["B :: case"].__setitem__("expectation", "standard_only"))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert "must agree" in gate(body, "D02")["detail"]


def test_an_accepted_coerced_container_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)

    def accept(d: Any) -> None:
        row = d["cases"]["nested_bool_as_int"]
        row["rc"] = 0
        row["overall"] = "GO"
        d["verdict"]["every_coerced_substitution_refused"] = True

    edit(raw, "nested_types.json", accept)
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D20")["passed"]
    assert "accepted" in gate(body, "D20")["detail"]


def test_a_refusal_that_does_not_name_the_field_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "nested_types.json",
         lambda d: d["cases"]["nested_bool_as_float"].update(
             {"failed_detail": [], "indeterminate_detail": ["something went wrong"]}))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D21")["passed"]


def test_a_widened_approval_scope_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json",
         lambda d: d["detail"]["L :: control-p2"].__setitem__(
             "approved_routes", ["Standard", "Optimized"]))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D19")["passed"]


def test_a_suite_count_short_of_the_reported_figure_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "suites.json",
         lambda d: d["runs"]["stage2_suites_integration_1thread"].__setitem__("passed", 250))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D27")["passed"]
    assert "251" in gate(body, "D27")["detail"]


def test_a_green_exit_with_failures_is_still_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "suites.json",
         lambda d: d["runs"]["backend_suite_head_1thread"].__setitem__("failed", 1))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D28")["passed"]


def test_a_changed_historical_verdict_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "cli_nonregression.json",
         lambda d: (d["differences"].append({"case": "p2.plain"}),
                    d["verdict"].__setitem__("verdicts_preserved", True)))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D29")["passed"]


def test_a_wheel_that_is_not_the_pinned_one_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "wheel_84.json", lambda d: d.__setitem__("wheel_sha256", "0" * 64))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D31")["passed"]
    assert "D31" in body["verdict"]["undeclared_failures"]


def test_a_touched_protected_path_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "protected_paths.json",
         lambda d: (d["touched_protected"].__setitem__("product_backend", ["backend/app.py"]),
                    d["verdict"].__setitem__("no_protected_path_touched", True)))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D33")["passed"]


# ------------------------------------------------------------ the registry checks itself


def test_a_finding_whose_gates_all_pass_is_a_no_go(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "pr_state.json", lambda d: d.__setitem__("draft", True))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert "P25-03" in body["verdict"]["reason"]
    assert "every gate it names passed" in body["verdict"]["reason"]


def test_a_failing_gate_with_no_declared_finding_is_a_no_go(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "ci_state.json",
         lambda d: d["runs"][0].__setitem__("conclusion", "failure"))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert body["verdict"]["undeclared_failures"] == ["D36"]
    assert "no declared finding" in body["verdict"]["reason"]


def test_a_duplicate_gate_id_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out.json"
    monkeypatch.setattr(AGGMOD, "GATES", list(AGGMOD.GATES) + [AGGMOD.GATES[0]])
    assert AGGMOD.main(["summarize_p25.py", str(RAW), str(out)]) == 1
    assert "duplicate gate id" in json.loads(out.read_text())["verdict"]["reason"]


def test_a_finding_naming_an_unknown_gate_is_rejected(tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out.json"
    monkeypatch.setattr(AGGMOD, "FINDINGS", [{"id": "X", "severity": "Minor",
                                              "gates": ["D99"], "title": "", "detail": ""}])
    assert AGGMOD.main(["summarize_p25.py", str(RAW), str(out)]) == 1
    assert "unknown gates" in json.loads(out.read_text())["verdict"]["reason"]


def test_an_unknown_severity_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out.json"
    monkeypatch.setattr(AGGMOD, "FINDINGS", [{"id": "X", "severity": "Cosmetic",
                                              "gates": ["D39"], "title": "", "detail": ""}])
    assert AGGMOD.main(["summarize_p25.py", str(RAW), str(out)]) == 1
    assert "unknown severity" in json.loads(out.read_text())["verdict"]["reason"]


def test_a_major_finding_turns_the_verdict_into_a_no_go(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out.json"
    raised = [dict(f) for f in AGGMOD.FINDINGS]
    raised[0]["severity"] = "Major"
    monkeypatch.setattr(AGGMOD, "FINDINGS", raised)
    assert AGGMOD.main(["summarize_p25.py", str(RAW), str(out)]) == 1
    assert json.loads(out.read_text())["verdict"]["overall"] == "NO-GO"


def test_a_gate_that_raises_counts_as_failed(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out.json"

    def explode(_ev: Any) -> tuple[bool, str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(AGGMOD, "GATES", [("D01", "exploding gate", explode)])
    monkeypatch.setattr(AGGMOD, "FINDINGS", [])
    assert AGGMOD.main(["summarize_p25.py", str(RAW), str(out)]) == 1
    body = json.loads(out.read_text())
    assert body["gates"][0]["passed"] is False
    assert "gate raised RuntimeError" in body["gates"][0]["detail"]


def test_bad_arguments_do_not_produce_a_pass(tmp_path: Path) -> None:
    assert AGGMOD.main(["summarize_p25.py"]) == 1


# -------------------------------------------------------------------------- strictness


@pytest.mark.parametrize("value", [1, 1.0, "true", "True", [1], {"a": 1}, None, False, 0])
def test_only_a_real_boolean_true_passes_the_strict_check(value: Any) -> None:
    assert AGGMOD.is_true(value) is False


def test_a_real_boolean_true_passes_the_strict_check() -> None:
    assert AGGMOD.is_true(True) is True


@pytest.mark.parametrize("row,expected", [
    ({"rc": 0, "overall": "GO", "approved_routes": ["Standard"],
      "independent_audit_completed": False, "independently_executed": False}, "standard_only"),
    ({"rc": 1, "overall": "NO-GO", "approved_routes": []}, "refused"),
    ({"rc": 2, "overall": "INDETERMINATE", "approved_routes": []}, "refused"),
    ({"rc": 0, "overall": "GO", "approved_routes": ["Standard", "Optimized"],
      "independent_audit_completed": False, "independently_executed": False}, "unclassified"),
    ({"rc": 0, "overall": "GO", "approved_routes": ["Standard"],
      "independent_audit_completed": True, "independently_executed": False}, "unclassified"),
    ({"rc": 1, "overall": "GO", "approved_routes": []}, "unclassified"),
])
def test_the_outcome_class_is_derived_strictly(row: dict[str, Any], expected: str) -> None:
    assert AGGMOD.classify(row) == expected


def test_an_outcome_class_cannot_be_read_from_a_non_object() -> None:
    assert AGGMOD.classify("standard_only") is None
    assert AGGMOD.classify(None) is None


# --------------------------------------- each gate is checked, not merely present in the list
#
# Every test below was added because a mutant that weakened exactly this gate survived the
# suite. A gate the suite never exercises is a gate this audit is not really running.


def test_a_case_missing_from_one_aggregator_is_not_a_pass(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json", lambda d: d["detail"].pop("B :: control-p1-1"))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D02")["passed"]
    assert "not run" in gate(body, "D02")["detail"]


def test_a_fallback_reason_without_its_attribution_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json",
         lambda d: d["detail"]["G :: control-p2"].__setitem__("unexecuted_detail",
                                                              "Standard にフォールバック"))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D16")["passed"]


def test_a_partial_matrix_is_not_complete(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json", lambda d: d.__setitem__("runs", 10))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D10")["passed"]


def test_the_scope_gate_requires_the_claiming_case(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "routes_matrix.json",
         lambda d: d["detail"]["L :: control-p2"].__setitem__(
             "recorded_independent_optimized_audit_completed", None))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D19")["passed"]
    assert "claims a completed Optimized audit" in gate(body, "D19")["detail"]


def test_an_explicit_false_refused_as_indeterminate_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "nested_types.json",
         lambda d: d["cases"]["nested_bool_false"].update({"rc": 2, "overall": "INDETERMINATE"}))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D22")["passed"]
    assert "not NO-GO" in gate(body, "D22")["detail"]


def test_a_baseline_that_does_not_reach_go_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "nested_types.json",
         lambda d: d["cases"]["baseline"].update({"rc": 1, "overall": "NO-GO"}))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D23")["passed"]
    assert "not sound" in gate(body, "D23")["detail"]


def test_a_suite_that_exited_non_zero_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "suites.json",
         lambda d: d["runs"]["stage2_suites_integration_1thread"].__setitem__("rc", 1))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D27")["passed"]
    assert "exit 1" in gate(body, "D27")["detail"]


def test_a_disagreement_between_thread_counts_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "suites.json",
         lambda d: d["runs"]["contract_suite_head_2threads"].__setitem__("passed", 133))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D25")["passed"]


def test_a_drifted_required_gate_count_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "cli_nonregression.json",
         lambda d: d["after"]["p2.plain"].__setitem__("required_passed", 20))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D30")["passed"]
    assert "21/21" in gate(body, "D30")["detail"]


def test_a_short_installed_file_count_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "wheel_84.json", lambda d: d.__setitem__("installed_wheel_files_verified", 83))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D31")["passed"]
    assert "not 84" in gate(body, "D31")["detail"]


def test_a_short_manifest_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "integration.json",
         lambda d: d["verdict"].__setitem__("stage2_manifest_files", 85))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D32")["passed"]
    assert "not 86" in gate(body, "D32")["detail"]


def test_a_change_outside_the_declared_scope_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "protected_paths.json",
         lambda d: d["changed_paths"].append("backend/app/main.py"))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D33")["passed"]
    assert "outside the declared scope" in gate(body, "D33")["detail"]


def test_a_moved_official_tag_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "protected_paths.json", lambda d: d["tag"].__setitem__("commit", "0" * 40))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D34")["passed"]


def test_a_new_static_finding_is_caught(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "integration.json",
         lambda d: d["verdict"].__setitem__("ruff_findings_on_changed_files", 7))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D37")["passed"]
    assert "the handover reports 6" in gate(body, "D37")["detail"]


def test_a_suite_that_collected_nothing_is_not_green(tmp_path: Path) -> None:
    raw = copy_raw(tmp_path)
    edit(raw, "suites.json",
         lambda d: d["runs"]["backend_suite_head_1thread"].update({"passed": 0, "counts": {}}))
    rc, body = run(raw, tmp_path / "out.json")
    assert rc == 1
    assert not gate(body, "D28")["passed"]
    assert "no passing tests" in gate(body, "D28")["detail"]
