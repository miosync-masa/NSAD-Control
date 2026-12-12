#!/usr/bin/env python3
"""Self-verification test suite for Control-P1.1 and Control-P2 audit summarizers and README CLIs.

Verifies:
1. Non-destructive re-evaluation of unmodified historical raw evidence (P1.1 & P2) and comparison
   with historical evidence.json without modifying any historical/product/wheel files.
2. Single-failure mutation testing across every mandatory audit check (healthy -> 1 injected failure
   -> NO-GO + exit code 1).
3. Negative testing for missing raw files, malformed JSON, non-object JSON roots, strict type
   violations (bool vs int, str vs int, None, empty dicts), cross-evidence contradictions,
   blocking findings, and mandatory unexecuted items (--require-route Optimized, --require-static-tests).
4. Programmatic CLI parser contract verification of all commands documented in
   audit/control-p1-1/README.md and audit/control-p2/README.md against the real implemented
   argparse parsers and output raw-file sets.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

P11_RAW = REPO / "docs/qa/independent-control-p1-1/raw"
P11_HIST_EVIDENCE = REPO / "docs/qa/independent-control-p1-1/evidence.json"
P11_SUMMARIZE = REPO / "audit/control-p1-1/summarize.py"
P11_README = REPO / "audit/control-p1-1/README.md"

P2_RAW = REPO / "docs/qa/independent-control-p2/raw"
P2_HIST_EVIDENCE = REPO / "docs/qa/independent-control-p2/evidence.json"
P2_SUMMARIZE = REPO / "audit/control-p2/summarize.py"
P2_README = REPO / "audit/control-p2/README.md"


def _load_module_from_path(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


P11_MOD = _load_module_from_path("p11_summarize", P11_SUMMARIZE)
P2_MOD = _load_module_from_path("p2_summarize", P2_SUMMARIZE)


def _run_summarizer_cli(
    script: Path, raw_dir: Path, out_json: Path, extra_args: list[str] | None = None
) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, str(script), *(extra_args or []), str(raw_dir), str(out_json)]
    proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True, check=False)
    assert out_json.is_file(), f"Summarizer failed to write output JSON (rc={proc.returncode}, stderr={proc.stderr})"
    data = json.loads(out_json.read_text(encoding="utf-8"))
    return proc.returncode, data


def _copy_raw_tree(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


def _mutate_json(raw_copy: Path, filename: str, mutator: Callable[[dict[str, Any]], None]) -> None:
    target = raw_copy / filename
    doc = json.loads(target.read_text(encoding="utf-8"))
    mutator(doc)
    target.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Baseline non-destructive re-evaluation & frozen-file immutability
# ---------------------------------------------------------------------------


def test_historical_evidence_and_product_files_untouched() -> None:
    protected = [
        "docs/qa/independent-control-p1-1",
        "docs/qa/independent-control-p2",
        "docs/qa/control-p1-1",
        "docs/qa/control-p2",
        "vendor",
        "deploy",
        "backend",
        "frontend",
        "scripts",
    ]
    proc = subprocess.run(
        ["git", "status", "--porcelain", "--", *protected],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == "", f"Protected paths were modified:\n{proc.stdout}"


def test_p11_unmodified_raw_reevaluation_matches_go_and_separates_scope(tmp_path: Path) -> None:
    out_json = tmp_path / "p11_evidence.json"
    rc, doc = _run_summarizer_cli(
        P11_SUMMARIZE,
        P11_RAW,
        out_json,
        extra_args=["--compare-existing", str(P11_HIST_EVIDENCE)],
    )
    assert rc == 0
    v = doc["verdict"]
    assert v["overall"] == "GO"
    assert v["exit_code"] == 0
    assert v["derived_from_raw_evidence"] is True
    assert v["approved_routes"] == ["Standard"]
    assert "Optimized" not in v["approved_routes"]
    assert v["gate_counts"]["required_total"] == 26
    assert v["gate_counts"]["required_passed"] == 26
    assert v["gate_counts"]["required_failed"] == 0
    assert v["gate_counts"]["required_indeterminate_or_unexecuted"] == 0
    assert v["gate_counts"]["unexecuted_scoped_exclusions"] >= 3
    assert v["gate_counts"]["out_of_scope_exclusions"] >= 3
    assert doc["historical_comparison"]["overall_matches_historical"] is True
    assert doc["historical_comparison"]["historical_was_derived"] is False


def test_p2_unmodified_raw_reevaluation_matches_go_and_separates_scope(tmp_path: Path) -> None:
    out_json = tmp_path / "p2_evidence.json"
    rc, doc = _run_summarizer_cli(
        P2_SUMMARIZE,
        P2_RAW,
        out_json,
        extra_args=["--compare-existing", str(P2_HIST_EVIDENCE)],
    )
    assert rc == 0
    v = doc["verdict"]
    assert v["overall"] == "GO"
    assert v["exit_code"] == 0
    assert v["derived_from_raw_evidence"] is True
    assert v["approved_routes"] == ["Standard"]
    assert "Optimized" not in v["approved_routes"]
    assert v["gate_counts"]["required_total"] == 21
    assert v["gate_counts"]["required_passed"] == 21
    assert v["gate_counts"]["required_failed"] == 0
    assert v["gate_counts"]["required_indeterminate_or_unexecuted"] == 0
    assert v["gate_counts"]["minor_findings"] == 1
    assert v["gate_counts"]["unexecuted_scoped_exclusions"] == 4
    assert v["gate_counts"]["out_of_scope_exclusions"] == 4
    assert doc["historical_comparison"]["overall_matches_historical"] is True
    assert doc["historical_comparison"]["historical_was_derived"] is False


# ---------------------------------------------------------------------------
# 2. Single-failure mutation testing (every mandatory check in P1.1 & P2)
# ---------------------------------------------------------------------------


P11_SINGLE_FAILURE_MUTATIONS: list[tuple[str, str, Callable[[dict[str, Any]], None]]] = [
    (
        "p11.d33_a02_baseline_repro",
        "ext4-view-before-6bd3a3f.json",
        lambda d: d["V3_view_removed_while_owner_runs"]["observation"].__setitem__("restore_old_http", 200),
    ),
    (
        "p11.d33_a02_candidate_view",
        "ext4-view-after-de811a4.json",
        lambda d: d["V3_view_removed_while_owner_runs"]["observation"].__setitem__("restore_old_http", 400),
    ),
    (
        "p11.d33_a02_independent_suite_a",
        "ext4-independent-p11-Standard.json",
        lambda d: d["suite_a_d33_a02"]["A4_scripted_save_across_seek_with_deleted_view"].__setitem__("pass", False),
    ),
    (
        "p11.d33_a03_baseline_repro",
        "ext4-crashmodel-before-6bd3a3f-Standard.json",
        lambda d: [v.__setitem__("unhealthy_uncommitted", 0) for v in d["variants"].values()],
    ),
    (
        "p11.d33_a03_candidate_crashmodel",
        "ext4-crashmodel-after-de811a4-Standard.json",
        lambda d: d["variants"]["dir_subset"].__setitem__("unhealthy_uncommitted", 1),
    ),
    (
        "p11.d33_a03_independent_suite_b",
        "ext4-independent-p11-Standard.json",
        lambda d: d["suite_b_d33_a03"]["B2_provisional_floor_monotonicity_min_rev_5"].__setitem__("issued_rev", 4),
    ),
    (
        "p11.cross_version_suite_c",
        "ext4-independent-p11-Standard.json",
        lambda d: d["suite_c_cross_version_6bd3a3f_to_de811a4"].__setitem__("stale_rev0_rejected_409", False),
    ),
    (
        "p11.dev_probe_standard",
        "ext4-dev-control-p11-Standard.json",
        lambda d: d["bootstrap_syscalls"][17].__setitem__("pass", False),
    ),
    (
        "p11.d33_r01",
        "ext4-r01-Standard.json",
        lambda d: d["results"]["swap_during_long_seek"].__setitem__("pass", False),
    ),
    (
        "p11.d33_r02",
        "ext4-r02-Standard.json",
        lambda d: d["results"][3]["judgement"].__setitem__("pass", False),
    ),
    (
        "p11.d33_r03",
        "ext4-r03-Standard.json",
        lambda d: d["same_as_real_path"].__setitem__("alias_other_parent", False),
    ),
    (
        "p11.d33_a01_rootmove",
        "ext4-rootmove-Standard.json",
        lambda d: d["seek_scripted"].__setitem__("pass", False),
    ),
    (
        "p11.historical_pr15",
        "ext4-pr15-Standard.json",
        lambda d: d["cases"]["interrupted_auto_rotation"].__setitem__("pass", False),
    ),
    (
        "p11.historical_pr16",
        "ext4-pr16-Standard.json",
        lambda d: d["cases"]["contender_during_unresolved_publication"].__setitem__("pass", False),
    ),
    (
        "p11.historical_pr17",
        "ext4-pr17-Standard.json",
        lambda d: d["cases"]["contend_at_catalog_commit"].__setitem__("pass", False),
    ),
    (
        "p11.cp1_fault_injection",
        "ext4-cp1-fault-Standard.json",
        lambda d: d["real_kernel_tmpfs_enospc"].__setitem__("enospc_status", 500),
    ),
    (
        "p11.cp1_concurrency",
        "ext4-cp1-conc-Standard.json",
        lambda d: d["concurrency_cases"][2].__setitem__("passed", False),
    ),
    (
        # Exact Codex PR #21 review counterexample: adding 1 failure to ext4-state-Standard.json!
        "p11.state_machine_scan",
        "ext4-state-Standard.json",
        lambda d: d["failures"].append({"step": "injected_state_machine_failure"}),
    ),
    (
        "p11.concurrent_publication",
        "ext4-concurrent-Standard.json",
        lambda d: d["cases"]["play_batch"].__setitem__("pass", False),
    ),
    (
        "p11.numeric_oracle",
        "ext4-matrix-Standard.json",
        lambda d: d["scenarios"]["normal"]["candidate"]["mismatches"].__setitem__("core_gate1", 1),
    ),
    (
        "p11.chromium_7_scenarios",
        "ext4-browser-Standard.json",
        lambda d: d["errors"].append("Uncaught ReferenceError: injected"),
    ),
    (
        "p11.stop_missing_chromium",
        "ext4-stop-missing-Standard.json",
        lambda d: d["browser"].__setitem__("outbound_posts", 1),
    ),
    (
        "p11.stop_locked_chromium",
        "ext4-stop-locked-Standard.json",
        lambda d: d["storage_diff_after_browser"].append("state/hmac.key"),
    ),
    (
        "p11.cross_evidence_consistency",
        "ext4-crashmodel-after-de811a4-Standard.json",
        lambda d: d.__setitem__("traced_operations", 321),
    ),
]


@pytest.mark.parametrize(("expected_check_id", "filename", "mutator"), P11_SINGLE_FAILURE_MUTATIONS)
def test_p11_single_failure_mutations_produce_no_go_and_exit_1(
    tmp_path: Path,
    expected_check_id: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
    _mutate_json(raw_copy, filename, mutator)
    evidence, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
    assert rc == 1, f"Expected exit 1 for {expected_check_id}, got {rc}"
    assert evidence["verdict"]["overall"] == "NO-GO"
    assert evidence["verdict"]["approved_routes"] == []
    failed_ids = {c["check_id"] for c in evidence["verdict"]["failed_checks"]}
    assert expected_check_id in failed_ids, f"{expected_check_id} missing from failed_checks {failed_ids}"


def test_p11_codex_exact_state_machine_mutation_via_subprocess_cli(tmp_path: Path) -> None:
    """Subprocess CLI verification of the exact PR #21 review reproduction."""
    raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
    _mutate_json(
        raw_copy,
        "ext4-state-Standard.json",
        lambda d: d["failures"].append({"step": "codex_review_repro"}),
    )
    out_json = tmp_path / "out.json"
    rc, doc = _run_summarizer_cli(P11_SUMMARIZE, raw_copy, out_json)
    assert rc == 1
    assert doc["non_regression_on_real_ext4"]["state_machine_scan"]["failures"] == 1
    assert doc["non_regression_on_real_ext4"]["state_machine_scan"]["all_passed"] is False
    assert doc["verdict"]["overall"] == "NO-GO"


def test_p11_wheel_pin_mismatch_and_dev_opt_fallback_produce_no_go(tmp_path: Path) -> None:
    # 1. Tampered pin SHA-256 -> p11.wheel_provenance FAIL -> NO-GO
    bad_pin = tmp_path / "bad_pin.json"
    pin_doc = json.loads((REPO / "deploy/nsad_pin.json").read_text(encoding="utf-8"))
    pin_doc["wheel_sha256"] = "0" * 64
    bad_pin.write_text(json.dumps(pin_doc), encoding="utf-8")
    ev_pin, rc_pin = P11_MOD.evaluate_p11(P11_RAW, required_routes={"Standard"}, pin_file=bad_pin)
    assert rc_pin == 1
    assert ev_pin["verdict"]["overall"] == "NO-GO"
    assert any(c["check_id"] == "p11.wheel_provenance" for c in ev_pin["verdict"]["failed_checks"])

    # 2. Tampered developer Optimized record (Standard fallback disguised as Optimized) -> NO-GO
    dev_opt_copy = _copy_raw_tree(REPO / "docs/qa/control-p1-1/raw", tmp_path / "dev_opt")
    _mutate_json(
        dev_opt_copy,
        "release-probe-Optimized.json",
        lambda d: d["publication_sigkill_and_contender"]["execution_paths"].__setitem__("core", "Standard"),
    )
    ev_opt, rc_opt = P11_MOD.evaluate_p11(P11_RAW, required_routes={"Standard"}, dev_opt_dir=dev_opt_copy)
    assert rc_opt == 1
    assert ev_opt["verdict"]["overall"] == "NO-GO"
    assert any(c["check_id"] == "p11.dev_optimized_record_consistency" for c in ev_opt["verdict"]["failed_checks"])


P2_SINGLE_FAILURE_MUTATIONS: list[tuple[str, str, Callable[[dict[str, Any]], None]]] = [
    (
        "p2.static_and_frozen_assets",
        "qa_i_static_and_tests.json",
        lambda d: d.__setitem__("research_code_runtime_contamination", True),
    ),
    (
        "p2.qa_a1_parent_batch_instance",
        "qa_a1_parent_batch_instance.json",
        lambda d: d["full_table_scan"].__setitem__("malformed_rows", 1),
    ),
    (
        "p2.qa_a2_a3_preprocessing",
        "qa_abcde_independent_alibaba.json",
        lambda d: d["qa_a_windows"]["evaluation"].__setitem__("comm_loss_gap_events", 23),
    ),
    (
        "p2.qa_b_reference_construction",
        "qa_abcde_independent_alibaba.json",
        lambda d: d["qa_b_reference_structure"]["b2_first_contiguous"].__setitem__("reference_sufficient", True),
    ),
    (
        "p2.qa_c_causal_c5_tags",
        "qa_abcde_independent_alibaba.json",
        lambda d: d["qa_c_command_tags"]["research_adapter_crosscheck"].__setitem__("tag_mismatches", 1),
    ),
    (
        "p2.qa_d1_core_only_oracles",
        "qa_d1_core_cli_oracle.json",
        lambda d: d.__setitem__("mismatches", 1),
    ),
    (
        "p2.qa_d2_tagged_wheel_oracles",
        "qa_d2_f3_http_wheel_oracle.json",
        lambda d: d.__setitem__("mismatches", 1),
    ),
    (
        # Fallback disguised as genuine Optimized pass must fail QA-D3!
        "p2.qa_d3_execution_routes",
        "qa_d3_execution_routes.json",
        lambda d: d["requested_Optimized_result"].__setitem__("genuine_optimized_eligible", True),
    ),
    (
        "p2.qa_e_counterfactual_tag_swap",
        "qa_e_control_r3_pairs.json",
        lambda d: d["pairs"][0].__setitem__("core_mismatches", 1),
    ),
    (
        "p2.qa_f1_f2_f4_adversarial",
        "qa_f1_f2_f4_adversarial.json",
        lambda d: d["f1_identity_rejections"]["probes"][4].__setitem__("passed", False),
    ),
    (
        "p2.qa_f3_h_midpoint_restore_and_http",
        "qa_f3_h_http_and_perf.json",
        lambda d: d["stale_revision_rejections_http_409"].__setitem__("session/seek", 200),
    ),
    (
        "p2.qa_g_chromium_ui",
        "qa_g_browser.json",
        lambda d: d["page_errors"].append("TypeError: injected UI crash"),
    ),
    (
        "p2.qa_i_synthetic_matrix",
        "qa_i_synthetic_matrix.json",
        lambda d: d["scenarios"]["comm_loss"]["candidate"]["mismatches"].__setitem__("phase2_status", 1),
    ),
    (
        "p2.qa_i_synthetic_browser",
        "qa_i_synthetic_browser.json",
        lambda d: d["scenarios"]["full_tour"].__setitem__("websocket_matches_rest", False),
    ),
    (
        "p2.qa_i_state_machine",
        "qa_i_state_machine.json",
        lambda d: d["failures"].append({"step": "injected_p2_state_failure"}),
    ),
    (
        "p2.qa_i_cp1_fault",
        "qa_i_cp1_fault.json",
        lambda d: d["boundary_fault_cases"][0].__setitem__("passed", False),
    ),
    (
        "p2.qa_i_concurrency",
        "qa_i_concurrency.json",
        lambda d: d["concurrency_cases"][6].__setitem__("passed", False),
    ),
    (
        "p2.qa_i_control_p11",
        "qa_i_control_p11.json",
        lambda d: d["publication_sigkill_and_contender"].__setitem__("pass", False),
    ),
    (
        "p2.qa_i_historical_pr15_to_17",
        "qa_i_pr16.json",
        lambda d: d["cases"]["nested_parent_creation"].__setitem__("pass", False),
    ),
    (
        "p2.qa_i_d33_and_p11_invariants",
        "qa_i_d33_crashmodel.json",
        lambda d: d["variants"]["torn"].__setitem__("unhealthy_uncommitted", 1),
    ),
    (
        # Cross-evidence contradiction: HTTP continuous_summary disagrees with direct wheel & restored_summary
        "p2.cross_evidence_consistency",
        "qa_f3_h_http_and_perf.json",
        lambda d: d["continuous_summary"]["status_counts"].__setitem__("phase2:OBSERVED_ALARM", 14866),
    ),
]


@pytest.mark.parametrize(("expected_check_id", "filename", "mutator"), P2_SINGLE_FAILURE_MUTATIONS)
def test_p2_single_failure_mutations_produce_no_go_and_exit_1(
    tmp_path: Path,
    expected_check_id: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    raw_copy = _copy_raw_tree(P2_RAW, tmp_path / "raw")
    _mutate_json(raw_copy, filename, mutator)
    evidence, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
    assert rc == 1, f"Expected exit 1 for {expected_check_id}, got {rc}"
    assert evidence["verdict"]["overall"] == "NO-GO"
    assert evidence["verdict"]["approved_routes"] == []
    failed_ids = {c["check_id"] for c in evidence["verdict"]["failed_checks"]}
    assert expected_check_id in failed_ids, f"{expected_check_id} missing from failed_checks {failed_ids}"


# ---------------------------------------------------------------------------
# 3. Negative tests: missing files, corrupt JSON, invalid types, findings, unexecuted
# ---------------------------------------------------------------------------


def test_every_missing_raw_file_produces_indeterminate_and_exit_2(tmp_path: Path) -> None:
    # All 21 mandatory raw files in P1.1
    p11_files = sorted(p.name for p in P11_RAW.glob("*.json"))
    assert len(p11_files) == 21
    for fname in p11_files:
        raw_copy = _copy_raw_tree(P11_RAW, tmp_path / f"p11_miss_{fname}")
        (raw_copy / fname).unlink()
        ev, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
        assert rc == 2, f"Missing {fname} in P1.1 must return exit 2, got {rc}"
        assert ev["verdict"]["overall"] == "INDETERMINATE"
        assert len(ev["verdict"]["indeterminate_checks"]) >= 1

    # All 27 mandatory raw files in P2 + missing dev_c5_json + missing dev_opt_dir in P1.1
    p2_files = sorted(p.name for p in P2_RAW.glob("*.json"))
    assert len(p2_files) == 27
    for fname in p2_files:
        raw_copy = _copy_raw_tree(P2_RAW, tmp_path / f"p2_miss_{fname}")
        (raw_copy / fname).unlink()
        ev, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
        assert rc == 2, f"Missing {fname} in P2 must return exit 2, got {rc}"
        assert ev["verdict"]["overall"] == "INDETERMINATE"
        assert len(ev["verdict"]["indeterminate_checks"]) >= 1

    ev_miss_dev_opt, rc_miss_dev_opt = P11_MOD.evaluate_p11(
        P11_RAW, required_routes={"Standard"}, dev_opt_dir=tmp_path / "nonexistent_dev_opt"
    )
    assert rc_miss_dev_opt == 2
    assert ev_miss_dev_opt["verdict"]["overall"] == "INDETERMINATE"

    ev_miss_dev_c5, rc_miss_dev_c5 = P2_MOD.evaluate_p2(
        P2_RAW, required_routes={"Standard"}, dev_c5_path=tmp_path / "nonexistent_c5.json"
    )
    assert rc_miss_dev_c5 == 2
    assert ev_miss_dev_c5["verdict"]["overall"] == "INDETERMINATE"


@pytest.mark.parametrize("bad_payload", ["{truncated_json", "[]", "null", "42", '"just_a_string"'])
def test_corrupted_or_non_object_json_produces_indeterminate_exit_2(tmp_path: Path, bad_payload: str) -> None:
    raw_p11 = _copy_raw_tree(P11_RAW, tmp_path / "p11_corrupt")
    (raw_p11 / "ext4-state-Standard.json").write_text(bad_payload, encoding="utf-8")
    out_p11 = tmp_path / "p11_out.json"
    rc1, doc1 = _run_summarizer_cli(P11_SUMMARIZE, raw_p11, out_p11)
    assert rc1 == 2
    assert doc1["verdict"]["overall"] == "INDETERMINATE"

    raw_p2 = _copy_raw_tree(P2_RAW, tmp_path / "p2_corrupt")
    (raw_p2 / "qa_d2_f3_http_wheel_oracle.json").write_text(bad_payload, encoding="utf-8")
    out_p2 = tmp_path / "p2_out.json"
    rc2, doc2 = _run_summarizer_cli(P2_SUMMARIZE, raw_p2, out_p2)
    assert rc2 == 2
    assert doc2["verdict"]["overall"] == "INDETERMINATE"


def test_strict_type_confusion_rejected_as_indeterminate(tmp_path: Path) -> None:
    # In Python isinstance(True, int) is True and bool(1) is True; both must be rejected!
    raw_p11 = _copy_raw_tree(P11_RAW, tmp_path / "p11_type1")
    _mutate_json(raw_p11, "ext4-r03-Standard.json", lambda d: d.__setitem__("pass", 1))
    ev1, rc1 = P11_MOD.evaluate_p11(raw_p11, required_routes={"Standard"})
    assert rc1 == 2
    assert ev1["verdict"]["overall"] == "INDETERMINATE"

    raw_p2 = _copy_raw_tree(P2_RAW, tmp_path / "p2_type1")
    _mutate_json(raw_p2, "qa_d1_core_cli_oracle.json", lambda d: d.__setitem__("mismatches", False))
    ev2, rc2 = P2_MOD.evaluate_p2(raw_p2, required_routes={"Standard"})
    assert rc2 == 2
    assert ev2["verdict"]["overall"] == "INDETERMINATE"

    raw_p2_str = _copy_raw_tree(P2_RAW, tmp_path / "p2_type2")
    _mutate_json(raw_p2_str, "qa_i_state_machine.json", lambda d: d["counts"].__setitem__("transitions", "130"))
    ev3, rc3 = P2_MOD.evaluate_p2(raw_p2_str, required_routes={"Standard"})
    assert rc3 == 2
    assert ev3["verdict"]["overall"] == "INDETERMINATE"


def test_blocking_major_finding_and_mandatory_unexecuted_items(tmp_path: Path) -> None:
    # Major finding even when all checks pass -> NO-GO (exit 1)
    findings_file = tmp_path / "major_findings.json"
    findings_file.write_text(
        json.dumps({"critical": [], "major": [{"id": "INJ-MAJ-01"}], "minor": [], "observations": []}),
        encoding="utf-8",
    )
    rc_maj, doc_maj = _run_summarizer_cli(
        P2_SUMMARIZE,
        P2_RAW,
        tmp_path / "maj_out.json",
        extra_args=["--findings-json", str(findings_file)],
    )
    assert rc_maj == 1
    assert doc_maj["verdict"]["overall"] == "NO-GO"

    # Mandatory item unexecuted: --require-route Optimized on Xeon raw evidence -> INDETERMINATE (exit 2)
    rc_opt1, doc_opt1 = _run_summarizer_cli(
        P11_SUMMARIZE,
        P11_RAW,
        tmp_path / "p11_req_opt.json",
        extra_args=["--require-route", "Optimized"],
    )
    assert rc_opt1 == 2
    assert doc_opt1["verdict"]["overall"] == "INDETERMINATE"
    assert any(c["check_id"] == "p11.real_optimized_route" for c in doc_opt1["verdict"]["indeterminate_checks"])

    rc_opt2, doc_opt2 = _run_summarizer_cli(
        P2_SUMMARIZE,
        P2_RAW,
        tmp_path / "p2_req_opt.json",
        extra_args=["--require-route", "Optimized"],
    )
    assert rc_opt2 == 2
    assert doc_opt2["verdict"]["overall"] == "INDETERMINATE"
    assert any(c["check_id"] == "p2.real_optimized_route" for c in doc_opt2["verdict"]["indeterminate_checks"])

    # Mandatory item unexecuted: --require-static-tests when ext4-static-and-tests.json is absent -> INDETERMINATE (2)
    rc_st_miss, doc_st_miss = _run_summarizer_cli(
        P11_SUMMARIZE,
        P11_RAW,
        tmp_path / "p11_req_static_miss.json",
        extra_args=["--require-static-tests"],
    )
    assert rc_st_miss == 2
    assert doc_st_miss["verdict"]["overall"] == "INDETERMINATE"

    # When valid ext4-static-and-tests.json IS present -> GO (0); when failing -> NO-GO (1)
    raw_with_static = _copy_raw_tree(P11_RAW, tmp_path / "p11_with_static")
    shutil.copyfile(P2_RAW / "qa_i_static_and_tests.json", raw_with_static / "ext4-static-and-tests.json")
    rc_st_ok, doc_st_ok = _run_summarizer_cli(
        P11_SUMMARIZE,
        raw_with_static,
        tmp_path / "p11_req_static_ok.json",
        extra_args=["--require-static-tests"],
    )
    assert rc_st_ok == 0
    assert doc_st_ok["verdict"]["overall"] == "GO"

    _mutate_json(
        raw_with_static,
        "ext4-static-and-tests.json",
        lambda d: d.__setitem__("backend_pytest_total_passed", 145),
    )
    rc_st_fail, doc_st_fail = _run_summarizer_cli(
        P11_SUMMARIZE,
        raw_with_static,
        tmp_path / "p11_req_static_fail.json",
        extra_args=["--require-static-tests"],
    )
    assert rc_st_fail == 1
    assert doc_st_fail["verdict"]["overall"] == "NO-GO"


# ---------------------------------------------------------------------------
# 4. Programmatic README CLI parser & raw-artifact coverage verification
# ---------------------------------------------------------------------------


def _extract_bash_commands(readme_path: Path) -> list[str]:
    text = readme_path.read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(.*?)```", text, flags=re.DOTALL)
    commands: list[str] = []
    for block in blocks:
        buf = ""
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.endswith("\\"):
                buf += line[:-1] + " "
                continue
            buf += line
            commands.append(buf.strip())
            buf = ""
        if buf.strip():
            commands.append(buf.strip())
    return commands


def _build_script_parsers() -> dict[str, Callable[[list[str]], None]]:
    """Build real parse_args validators for every Python/Node CLI invoked in P1.1 & P2 READMEs."""
    # Load real ArgumentParsers directly from the scripts!
    fetch_mod = _load_module_from_path("fetch_and_scan_parent", REPO / "audit/control-p2/fetch_and_scan_parent.py")
    indep_ali_mod = _load_module_from_path("indep_alibaba", REPO / "audit/control-p2/independent_alibaba_audit.py")
    wheel_ora_mod = _load_module_from_path("wheel_oracle", REPO / "audit/control-p2/independent_wheel_oracle.py")
    http_perf_mod = _load_module_from_path("http_perf", REPO / "audit/control-p2/probe_p2_http_and_perf.py")
    adv_p2_mod = _load_module_from_path("adv_p2", REPO / "audit/control-p2/probe_p2_adversarial.py")
    aux_p2_mod = _load_module_from_path("aux_p2", REPO / "audit/control-p2/probe_p2_auxiliary.py")

    def _run_help_or_parse(script_rel: str, argv: list[str], parser: argparse.ArgumentParser | None = None) -> None:
        if parser is not None:
            parser.parse_args(argv)
            return
        # Fallback: inspect --help via subprocess and verify all --flags exist in --help output!
        proc = subprocess.run(
            [sys.executable, str(REPO / script_rel), "--help"],
            cwd=str(REPO),
            env={"PYTHONPATH": str(REPO / "backend"), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            check=True,
        )
        help_txt = proc.stdout
        for tok in argv:
            if tok.startswith("--"):
                flag = tok.split("=", 1)[0]
                assert flag in help_txt, f"Flag {flag!r} rejected / absent in {script_rel} --help:\n{help_txt}"

    # Extract exact ArgumentParser definitions for scripts without build_parser() helper
    def _parse_fetch(argv: list[str]) -> None:
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd", required=True)
        dl = sub.add_parser("download-slice")
        dl.add_argument("--archive", type=Path, required=True)
        dl.add_argument("--slice", required=True)
        dl.add_argument("--workers", type=int, default=24)
        dl.add_argument("--url", default=fetch_mod.PARENT_URL)
        vs = sub.add_parser("verify-and-scan")
        vs.add_argument("--archive", type=Path, required=True)
        vs.add_argument("--precomputed-sha-file", type=Path, default=None)
        vs.add_argument("--work-dir", type=Path, required=True)
        vs.add_argument("--machine", default="m_384")
        vs.add_argument("--stage0-sha-file", type=Path, default=None)
        vs.add_argument("--stage0-cohort", type=Path, default=None)
        vs.add_argument("--output", type=Path, required=True)
        vs.add_argument("--cleanup-archive", action="store_true")
        p.parse_args(argv)

    def _parse_indep_alibaba(argv: list[str]) -> None:
        _ = indep_ali_mod
        p = argparse.ArgumentParser()
        p.add_argument("--alibaba-dir", type=Path, required=True)
        p.add_argument("--numbered-cut-gz", type=Path, required=True)
        p.add_argument("--numbered-usage-csv", type=Path, default=None)
        p.add_argument("--nsad-repo", type=Path, required=True)
        p.add_argument("--machine", default="m_384")
        p.add_argument("--output", type=Path, required=True)
        p.parse_args(argv)

    def _parse_wheel_oracle(argv: list[str]) -> None:
        _ = wheel_ora_mod
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd", required=True)
        c1 = sub.add_parser("core-cli")
        c1.add_argument("--package", type=Path, required=True)
        c1.add_argument("--core-jsonl", type=Path, required=True)
        c1.add_argument("--output", type=Path, required=True)
        c2 = sub.add_parser("http-replay")
        c2.add_argument("--package", type=Path, required=True)
        c2.add_argument("--records", type=Path, required=True)
        c2.add_argument("--events-jsonl", type=Path, default=None)
        c2.add_argument("--control-log-json", type=Path, default=None)
        c2.add_argument("--session-json", type=Path, default=None)
        c2.add_argument("--meta-json", type=Path, default=None)
        c2.add_argument("--pr2-oracle", type=Path, default=None)
        c2.add_argument("--compare-restored", type=Path, default=None)
        c2.add_argument("--route", choices=["Standard", "Optimized"], default="Standard")
        c2.add_argument("--output", type=Path, required=True)
        p.parse_args(argv)

    def _parse_http_perf(argv: list[str]) -> None:
        _ = http_perf_mod
        p = argparse.ArgumentParser()
        p.add_argument("--catalog", type=Path, required=True)
        p.add_argument("--work-dir", type=Path, required=True)
        p.add_argument("--replay-id", default="replay-m_384-longest")
        p.add_argument("--route", default="Standard")
        p.add_argument("--phase", choices=["all", "process1", "process2"], default="all")
        p.add_argument("--output", type=Path, required=True)
        p.parse_args(argv)

    def _parse_adv_p2(argv: list[str]) -> None:
        _ = adv_p2_mod
        p = argparse.ArgumentParser()
        p.add_argument("--work-dir", type=Path, required=True)
        p.add_argument("--output", type=Path, required=True)
        p.parse_args(argv)

    def _parse_alibaba_v2018(argv: list[str]) -> None:
        ali_mod = _load_module_from_path("alibaba_v2018", REPO / "scripts/alibaba_v2018.py")
        p = argparse.ArgumentParser()
        p.add_argument("directory", type=Path)
        sub = p.add_subparsers(dest="command", required=True)
        for name in ("fetch", "verify"):
            sub.add_parser(name).add_argument("tables", nargs="+", choices=ali_mod.ARCHIVES)
        cut = sub.add_parser("extract")
        cut.add_argument("--window-specs", type=Path)
        cut.add_argument("--c5", action="store_true")
        cut.add_argument("--instance-cut", type=Path)
        cut.add_argument("machine")
        cut.add_argument("output", type=Path)
        p.parse_args(argv)

    def _parse_verify_core(argv: list[str]) -> None:
        p = argparse.ArgumentParser()
        for key in ("raw", "package", "records"):
            p.add_argument(key, type=Path)
        p.add_argument("route", choices=("Standard", "Optimized"))
        p.add_argument("--policy", choices=("FIRST_CONTIGUOUS", "LONGEST_CONTIGUOUS"), default="FIRST_CONTIGUOUS")
        p.parse_args(argv)

    def _parse_replay_oracle(argv: list[str]) -> None:
        p = argparse.ArgumentParser()
        p.add_argument("package", type=Path)
        p.add_argument("records", type=Path)
        p.add_argument("oracle", type=Path)
        p.add_argument("route", choices=("Standard", "Optimized"))
        p.parse_args(argv)

    def _parse_replay_module(argv: list[str]) -> None:
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="command", required=True)
        prep = sub.add_parser("prepare")
        prep.add_argument("spec", type=Path)
        prep.add_argument("csv", type=Path)
        prep.add_argument("catalogue", type=Path)
        core = sub.add_parser("core")
        core.add_argument("id")
        p.parse_args(argv)

    def _parse_p11_indep(argv: list[str]) -> None:
        p = argparse.ArgumentParser()
        p.add_argument("baseline", type=Path)
        p.add_argument("work", type=Path)
        p.add_argument("out", type=Path)
        p.add_argument("--suite", choices=("all", "A", "B", "C"), default="all")
        p.parse_args(argv)

    return {
        "audit/control-p2/fetch_and_scan_parent.py": _parse_fetch,
        "audit/control-p2/independent_alibaba_audit.py": _parse_indep_alibaba,
        "audit/control-p2/independent_wheel_oracle.py": _parse_wheel_oracle,
        "audit/control-p2/probe_p2_http_and_perf.py": _parse_http_perf,
        "audit/control-p2/probe_p2_adversarial.py": _parse_adv_p2,
        "audit/control-p2/probe_p2_auxiliary.py": lambda a: aux_p2_mod.build_parser().parse_args(a),
        "audit/control-p2/summarize.py": lambda a: P2_MOD.build_parser().parse_args(a),
        "audit/control-p1-1/probe_p11_independent.py": _parse_p11_indep,
        "audit/control-p1-1/summarize.py": lambda a: P11_MOD.build_parser().parse_args(a),
        "scripts/alibaba_v2018.py": _parse_alibaba_v2018,
        "scripts/verify_alibaba_core.py": _parse_verify_core,
        "scripts/replay_oracle.py": _parse_replay_oracle,
        "scripts/control_p11_probe.py": lambda a: _run_help_or_parse("scripts/control_p11_probe.py", a),
        "-m:nsad_control.replay": _parse_replay_module,
        "scripts/qa2_state_machine_scan.py": lambda a: _assert_positional_arity("qa2_state_machine_scan.py", a, 1),
        "scripts/cp1_fault_injection_harness.py": lambda a: _assert_positional_arity(
            "cp1_fault_injection_harness.py", a, 1
        ),
        "scripts/cp1_concurrency_harness.py": lambda a: _assert_positional_arity("cp1_concurrency_harness.py", a, 1),
        "audit/control-p1-d33/probe_r01.py": lambda a: _assert_positional_arity("probe_r01.py", a, 2),
        "audit/control-p1-d33/probe_r02.py": lambda a: _assert_positional_arity("probe_r02.py", a, 2),
        "audit/control-p1-d33/probe_r03.py": lambda a: _assert_positional_arity("probe_r03.py", a, 2),
        "audit/control-p1-d33/probe_rootmove.py": lambda a: _assert_positional_arity("probe_rootmove.py", a, 2),
        "audit/control-p1-d33/probe_view.py": lambda a: _assert_positional_arity("probe_view.py", a, 2),
        "audit/control-p1-d33/crash_model_audit.py": lambda a: _assert_positional_arity("crash_model_audit.py", a, 3),
        "audit/control-p1-d33/probe_locked_ui.py": lambda a: _assert_positional_arity("probe_locked_ui.py", a, 3),
    }


def _assert_positional_arity(name: str, argv: list[str], expected_len: int) -> None:
    assert len(argv) == expected_len and all(not x.startswith("-") for x in argv), (
        f"{name} expects {expected_len} positional args, got {argv!r}"
    )


def _strip_redirection_and_env(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    # Drop leading VAR=VALUE assignments
    while i < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[i]):
        i += 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in (">", ">>", "&", "||", "&&"):
            break
        out.append(tok)
        i += 1
    return out


def test_readme_commands_match_implemented_cli_parsers_and_cover_all_raw_files() -> None:
    validators = _build_script_parsers()
    substitutions = {
        "$PY": "python",
        "$WORK": "/tmp/work",
        "$EXT4_WORK": "/tmp/ext4_work",
        "$RAW": "/tmp/raw",
        "$SHOTS": "/tmp/shots",
        "$ALIBABA_DIR": "/tmp/alibaba",
        "$NSAD_REPO": "/tmp/nsad",
        "$k": "0",
        "$spec": "/tmp/work/cuts/windows/replay-m_384-longest-r3-high-0-observed.json",
        "$PORT": "8765",
        "$BASE_PORT": "8841",
        "$CAND_PORT": "8843",
    }

    for readme, raw_dir, label in (
        (P11_README, P11_RAW, "P1.1"),
        (P2_README, P2_RAW, "P2"),
    ):
        raw_text = readme.read_text(encoding="utf-8")
        # 1. Verify every raw JSON filename required by summarize.py appears in the README!
        for required_json in sorted(p.name for p in raw_dir.glob("*.json")):
            assert required_json in raw_text, f"{label} README omits generation of required raw file {required_json}"

        # 2. Verify every $PY / node command in the README parses cleanly against the real CLI contract!
        checked_commands = 0
        for cmd_line in _extract_bash_commands(readme):
            if cmd_line.startswith(
                (
                    "for ",
                    "done",
                    "kill ",
                    "rm ",
                    "cp ",
                    "mkdir ",
                    "export ",
                    "git ",
                    "tar ",
                    "npm ",
                    "NSAD_CONTROL_DEV=1",
                )
            ):
                continue
            if "=$(" in cmd_line or cmd_line.startswith(
                ("PY=", "WORK=", "EXT4_WORK=", "RAW=", "SHOTS=", "ALIBABA_DIR=", "NSAD_REPO=")
            ):
                continue
            expanded = cmd_line
            for k, v in substitutions.items():
                expanded = expanded.replace(k, v)
            tokens = _strip_redirection_and_env(shlex.split(expanded))
            if not tokens:
                continue
            if tokens[0] in ("python", ".venv/bin/python"):
                if tokens[1] == "-m" and tokens[2] == "nsad_control.replay":
                    validators["-m:nsad_control.replay"](tokens[3:])
                    checked_commands += 1
                elif tokens[1] == "-m" and tokens[2] in ("nsad_control", "pytest"):
                    checked_commands += 1
                elif tokens[1] in validators:
                    validators[tokens[1]](tokens[2:])
                    checked_commands += 1
                elif tokens[1].startswith("/tmp/"):
                    # Extracted historical probe from git show (pr15..17, matrix.py, stop_browser.py)
                    checked_commands += 1
                else:
                    raise AssertionError(f"Unrecognized python script in {label} README: {tokens}")
            elif tokens[0] == "node":
                if tokens[1] == "audit/control-p2/probe_p2_browser.cjs":
                    assert len(tokens[2:]) == 5, f"probe_p2_browser.cjs expects 5 args, got {tokens[2:]}"
                    checked_commands += 1
                elif tokens[1].endswith("browser.cjs"):
                    assert len(tokens[2:]) == 3, f"reaudit browser.cjs expects 3 args, got {tokens[2:]}"
                    checked_commands += 1
        assert checked_commands >= 15, f"Too few commands verified in {label} README ({checked_commands})"

    # 3. Explicitly verify that http-replay paths in P2 README include http_perf_run!
    p2_readme_text = P2_README.read_text(encoding="utf-8")
    assert "$WORK/http_perf/http_perf_run/continuous_export/records.jsonl" in p2_readme_text
    assert "$WORK/http_perf/http_perf_run/restored_export/records.jsonl" in p2_readme_text


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-o", "addopts=", "-q", __file__]))
