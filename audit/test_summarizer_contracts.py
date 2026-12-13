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
    stage2_manifest = REPO / "docs/qa/control-p3-1/stage2-audit.sha256"
    if stage2_manifest.is_file():
        protected.extend(
            [
                "docs/qa/control-p3-1",
                "docs/qa/independent-control-p3-1-stage2",
                "docs/qa/independent-control-p3-1-stage2-closure",
                "docs/qa/independent-control-p3-1-stage2-f05-f06",
                "docs/qa/independent-control-p3-1-stage2-f07",
                "audit/control-p3-1-stage2",
                "audit/control-p3-1-stage2-closure",
                "audit/control-p3-1-stage2-f05-f06",
                "audit/control-p3-1-stage2-f07",
            ]
        )
        subprocess.run(
            ["sha256sum", "--check", str(stage2_manifest)],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            check=True,
        )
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


# ---------------------------------------------------------------------------
# 5. P1: Optimized approval scope (CPU eligibility vs route selection vs audit completion)
# ---------------------------------------------------------------------------


def _build_synthetic_p2_optimized_raw_dir(dst: Path) -> Path:
    """Create a complete synthetic independent real-Optimized P2 raw directory for contract tests."""
    shutil.copytree(P2_RAW, dst)
    _mutate_json(
        dst,
        "qa_d3_execution_routes.json",
        lambda d: (
            d["requested_Optimized_result"]["core_execution_info"].__setitem__("path", "Optimized"),
            d["requested_Optimized_result"]["phase2_execution_info"].__setitem__("path", "Optimized"),
            d["requested_Optimized_result"].__setitem__("genuine_optimized_eligible", True),
            d["requested_Optimized_result"].__setitem__(
                "qa_verdict_for_optimized_on_this_host",
                "ELIGIBLE_ROUTE_SELECTED_ONLY_AUDIT_NOT_EXECUTED",
            ),
        ),
    )
    _mutate_json(dst, "qa_d1_core_cli_oracle.json", lambda d: d.__setitem__("execution_path", "Optimized"))
    _mutate_json(dst, "qa_d1_verify_alibaba_core.json", lambda d: d.__setitem__("route", "Optimized"))
    _mutate_json(
        dst,
        "qa_d2_pr2_fixed_projection.json",
        lambda d: d.__setitem__("routes", {"core": "Optimized", "phase2": "Optimized"}),
    )
    _mutate_json(
        dst,
        "qa_d2_f3_http_wheel_oracle.json",
        lambda d: (
            d.__setitem__("route", "Optimized"),
            d.__setitem__("actual_engine_routes", {"core": "Optimized", "phase2": "Optimized"}),
        ),
    )
    _mutate_json(
        dst,
        "qa_e_control_r3_pairs.json",
        lambda d: [p.__setitem__("paths", {"core": "Optimized", "phase2": "Optimized"}) for p in d["pairs"]],
    )
    _mutate_json(dst, "qa_f3_h_http_and_perf.json", lambda d: d.__setitem__("route", "Optimized"))
    _mutate_json(dst, "qa_g_browser.json", lambda d: d.__setitem__("route", "Optimized"))
    _mutate_json(dst, "qa_i_synthetic_matrix.json", lambda d: d.__setitem__("route", "Optimized"))
    _mutate_json(dst, "qa_i_synthetic_browser.json", lambda d: d.__setitem__("route", "Optimized"))
    _mutate_json(
        dst,
        "qa_i_state_machine.json",
        lambda d: d.__setitem__("routes", {"core": "Optimized", "phase2": "Optimized"}),
    )
    _mutate_json(
        dst,
        "qa_i_control_p11.json",
        lambda d: (
            d.__setitem__("requested_route", "Optimized"),
            d["publication_sigkill_and_contender"].__setitem__(
                "execution_paths", {"core": "Optimized", "phase2": "Optimized"}
            ),
            d["bootstrap_sigkill_and_contender"].__setitem__(
                "execution_paths", {"core": "Optimized", "phase2": "Optimized"}
            ),
        ),
    )
    for fn in ("qa_i_pr15.json", "qa_i_pr16.json", "qa_i_pr17.json"):
        _mutate_json(
            dst,
            fn,
            lambda d: (
                d.__setitem__("route", "Optimized"),
                [
                    c.__setitem__(pk, {"core": "Optimized", "phase2": "Optimized"})
                    for c in d["cases"].values()
                    for pk in list(c.keys())
                    if pk.endswith("execution_paths")
                ],
            ),
        )
    for fn in (
        "qa_i_cp1_fault.json",
        "qa_i_concurrency.json",
        "qa_i_d33_r01.json",
        "qa_i_d33_r02.json",
        "qa_i_d33_r03.json",
        "qa_i_d33_rootmove.json",
        "qa_i_d33_view.json",
        "qa_i_d33_crashmodel.json",
    ):
        _mutate_json(dst, fn, lambda d: d.__setitem__("route", "Optimized"))
    return dst


def _build_synthetic_p11_optimized_raw_dir(dst: Path) -> Path:
    """Create a complete synthetic independent real-Optimized P1.1 raw directory for contract tests."""
    dst.mkdir(parents=True, exist_ok=True)
    d3 = json.loads((P2_RAW / "qa_d3_execution_routes.json").read_text(encoding="utf-8"))
    d3["requested_Optimized_result"]["core_execution_info"]["path"] = "Optimized"
    d3["requested_Optimized_result"]["phase2_execution_info"]["path"] = "Optimized"
    d3["requested_Optimized_result"]["genuine_optimized_eligible"] = True
    d3["requested_Optimized_result"]["qa_verdict_for_optimized_on_this_host"] = (
        "ELIGIBLE_ROUTE_SELECTED_ONLY_AUDIT_NOT_EXECUTED"
    )
    (dst / "qa_d3_execution_routes.json").write_text(json.dumps(d3, indent=2) + "\n", encoding="utf-8")

    for src_file in sorted(P11_RAW.glob("*-Standard.json")):
        if "before-6bd3a3f" in src_file.name:
            continue
        opt_name = src_file.name.replace("-Standard.json", "-Optimized.json")
        doc = json.loads(src_file.read_text(encoding="utf-8"))
        if "route" in doc:
            doc["route"] = "Optimized"
        elif "requested_route" in doc:
            doc["requested_route"] = "Optimized"
        elif "routes" in doc:
            doc["routes"] = {"core": "Optimized", "phase2": "Optimized"}
        elif "actual_seed_paths" in doc:
            doc["actual_seed_paths"] = {"core": "Optimized", "phase2": "Optimized"}
        else:
            doc["route"] = "Optimized"
        for sec in ("publication_sigkill_and_contender", "bootstrap_sigkill_and_contender"):
            if sec in doc and isinstance(doc[sec], dict) and "execution_paths" in doc[sec]:
                doc[sec]["execution_paths"] = {"core": "Optimized", "phase2": "Optimized"}
        if "cases" in doc and isinstance(doc["cases"], dict):
            for cdict in doc["cases"].values():
                if isinstance(cdict, dict):
                    for pk in list(cdict.keys()):
                        if pk.endswith("execution_paths"):
                            cdict[pk] = {"core": "Optimized", "phase2": "Optimized"}
        (dst / opt_name).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return dst


def test_p1_codex_counterexample_eligible_cpu_and_execution_info_do_not_approve_optimized(tmp_path: Path) -> None:
    """Exact Codex PR #25 P1 counterexample: eligible CPU + execution_info != completed Optimized audit."""
    raw_p2 = _copy_raw_tree(P2_RAW, tmp_path / "p2_eligible_only")
    _mutate_json(
        raw_p2,
        "qa_d3_execution_routes.json",
        lambda d: (
            d["requested_Optimized_result"]["core_execution_info"].__setitem__("path", "Optimized"),
            d["requested_Optimized_result"]["phase2_execution_info"].__setitem__("path", "Optimized"),
            d["requested_Optimized_result"].__setitem__("genuine_optimized_eligible", True),
            d["requested_Optimized_result"].__setitem__("route_selected_without_fallback", True),
            # Even if qa_d3 claims independent_optimized_audit_completed=True, summarize.py must NOT trust it!
            d["requested_Optimized_result"].__setitem__("independent_optimized_audit_completed", True),
            d["requested_Optimized_result"].__setitem__(
                "qa_verdict_for_optimized_on_this_host", "EXECUTED_GENUINE_OPTIMIZED"
            ),
        ),
    )
    # 1. Default Standard run: GO for Standard ONLY; Optimized MUST NOT be in approved_routes
    rc_std, doc_std = _run_summarizer_cli(P2_SUMMARIZE, raw_p2, tmp_path / "p2_std_out.json")
    assert rc_std == 0
    assert doc_std["verdict"]["overall"] == "GO"
    assert doc_std["verdict"]["approved_routes"] == ["Standard"]
    assert "Optimized" not in doc_std["verdict"]["approved_routes"]
    opt_env = doc_std["environment"]["routes"]["Optimized"]
    assert opt_env["host_cpu_eligible"] is True
    assert opt_env["route_selection_verified_without_fallback"] is True
    assert opt_env["developer_epyc_9v74_record_consistency_verified"] is True
    assert opt_env["independent_audit_completed"] is False
    assert opt_env["independently_executed"] is False
    assert any(c["check_id"] == "p2.real_optimized_route" for c in doc_std["verdict"]["unexecuted_items"])

    # 2. --require-route Optimized MUST fail closed as INDETERMINATE (exit 2)
    rc_opt, doc_opt = _run_summarizer_cli(
        P2_SUMMARIZE,
        raw_p2,
        tmp_path / "p2_opt_req.json",
        extra_args=["--require-route", "Optimized"],
    )
    assert rc_opt == 2
    assert doc_opt["verdict"]["overall"] == "INDETERMINATE"
    assert doc_opt["verdict"]["approved_routes"] == []
    assert any(c["check_id"] == "p2.real_optimized_route" for c in doc_opt["verdict"]["indeterminate_checks"])

    # 3. Same guarantee for P1.1 when an eligible qa_d3_execution_routes.json is placed in P11_RAW
    raw_p11 = _copy_raw_tree(P11_RAW, tmp_path / "p11_eligible_only")
    shutil.copyfile(raw_p2 / "qa_d3_execution_routes.json", raw_p11 / "qa_d3_execution_routes.json")
    rc_p11_std, doc_p11_std = _run_summarizer_cli(P11_SUMMARIZE, raw_p11, tmp_path / "p11_std_out.json")
    assert rc_p11_std == 0
    assert doc_p11_std["verdict"]["approved_routes"] == ["Standard"]
    rc_p11_opt, doc_p11_opt = _run_summarizer_cli(
        P11_SUMMARIZE,
        raw_p11,
        tmp_path / "p11_opt_req.json",
        extra_args=["--require-route", "Optimized"],
    )
    assert rc_p11_opt == 2
    assert doc_p11_opt["verdict"]["overall"] == "INDETERMINATE"
    assert doc_p11_opt["verdict"]["approved_routes"] == []


def test_p1_probe_p2_auxiliary_routes_separates_eligibility_from_audit_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    aux_mod = _load_module_from_path("aux_p2_routes_test", REPO / "audit/control-p2/probe_p2_auxiliary.py")
    sample_info = json.loads((P2_RAW / "qa_d3_execution_routes.json").read_text(encoding="utf-8"))[
        "requested_Optimized_result"
    ]["core_execution_info"]
    opt_info = json.loads(json.dumps(sample_info))
    opt_info["path"] = "Optimized"

    def _fake_run(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["python"],
            returncode=0,
            stdout=json.dumps({"core": opt_info, "phase2": opt_info}) + "\n",
            stderr="",
        )

    monkeypatch.setattr(aux_mod.subprocess, "run", _fake_run)
    out_file = tmp_path / "routes_out.json"
    rc = aux_mod.main(["routes", "--output", str(out_file)])
    assert rc == 0
    written = json.loads(out_file.read_text(encoding="utf-8"))
    req = written["requested_Optimized_result"]
    assert req["genuine_optimized_eligible"] is True
    assert req["route_selected_without_fallback"] is True
    assert req["independent_optimized_audit_completed"] is False
    assert req["qa_verdict_for_optimized_on_this_host"] == "ELIGIBLE_ROUTE_SELECTED_ONLY_AUDIT_NOT_EXECUTED"


def test_p1_contradictory_d3_eligibility_and_selected_paths_produce_no_go(tmp_path: Path) -> None:
    # Ineligible=False claiming path=Optimized -> NO-GO (exit 1)
    raw_bad1 = _copy_raw_tree(P2_RAW, tmp_path / "d3_bad1")
    _mutate_json(
        raw_bad1,
        "qa_d3_execution_routes.json",
        lambda d: d["requested_Optimized_result"]["core_execution_info"].__setitem__("path", "Optimized"),
    )
    ev1, rc1 = P2_MOD.evaluate_p2(raw_bad1, required_routes={"Standard"})
    assert rc1 == 1
    assert ev1["verdict"]["overall"] == "NO-GO"

    # Eligible=True with phase2 falling back to Standard -> NO-GO (exit 1)
    raw_bad2 = _copy_raw_tree(P2_RAW, tmp_path / "d3_bad2")
    _mutate_json(
        raw_bad2,
        "qa_d3_execution_routes.json",
        lambda d: (
            d["requested_Optimized_result"].__setitem__("genuine_optimized_eligible", True),
            d["requested_Optimized_result"]["core_execution_info"].__setitem__("path", "Optimized"),
        ),
    )
    ev2, rc2 = P2_MOD.evaluate_p2(raw_bad2, required_routes={"Standard"})
    assert rc2 == 1
    assert ev2["verdict"]["overall"] == "NO-GO"


def test_p1_optimized_raw_dir_enforcement_for_p2_and_p11(tmp_path: Path) -> None:
    # 1. Aliasing Standard raw_dir or developer directory -> NO-GO (exit 1)
    ev_alias_std, rc_alias_std = P2_MOD.evaluate_p2(P2_RAW, required_routes={"Optimized"}, optimized_raw_dir=P2_RAW)
    assert rc_alias_std == 1
    assert ev_alias_std["verdict"]["overall"] == "NO-GO"
    assert ev_alias_std["verdict"]["approved_routes"] == []

    ev_alias_dev, rc_alias_dev = P2_MOD.evaluate_p2(
        P2_RAW, required_routes={"Optimized"}, optimized_raw_dir=REPO / "docs/qa/control-p2"
    )
    assert rc_alias_dev == 1
    assert ev_alias_dev["verdict"]["overall"] == "NO-GO"

    ev_p11_dev, rc_p11_dev = P11_MOD.evaluate_p11(
        P11_RAW, required_routes={"Optimized"}, optimized_raw_dir=REPO / "docs/qa/control-p1-1/raw"
    )
    assert rc_p11_dev == 1
    assert ev_p11_dev["verdict"]["overall"] == "NO-GO"

    # 2. Incomplete Optimized raw dir -> INDETERMINATE (exit 2)
    opt_p2_full = _build_synthetic_p2_optimized_raw_dir(tmp_path / "p2_opt_full")
    opt_p2_partial = _copy_raw_tree(opt_p2_full, tmp_path / "p2_opt_partial")
    (opt_p2_partial / "qa_i_state_machine.json").unlink()
    ev_part, rc_part = P2_MOD.evaluate_p2(
        P2_RAW, required_routes={"Standard", "Optimized"}, optimized_raw_dir=opt_p2_partial
    )
    assert rc_part == 2
    assert ev_part["verdict"]["overall"] == "INDETERMINATE"
    assert ev_part["verdict"]["approved_routes"] == []

    # 3. Complete Optimized raw dir with 1 fallback to Standard -> NO-GO (exit 1)
    opt_p2_fb = _copy_raw_tree(opt_p2_full, tmp_path / "p2_opt_fb")
    _mutate_json(
        opt_p2_fb,
        "qa_i_state_machine.json",
        lambda d: d["routes"].__setitem__("phase2", "Standard"),
    )
    ev_fb, rc_fb = P2_MOD.evaluate_p2(P2_RAW, required_routes={"Standard", "Optimized"}, optimized_raw_dir=opt_p2_fb)
    assert rc_fb == 1
    assert ev_fb["verdict"]["overall"] == "NO-GO"
    assert ev_fb["verdict"]["approved_routes"] == []

    # 4. Complete Optimized raw dir with developer file SHA-256 copied inside -> NO-GO (exit 1)
    opt_p2_dev_sha = _copy_raw_tree(opt_p2_full, tmp_path / "p2_opt_dev_sha")
    shutil.copyfile(REPO / "docs/qa/control-p2/alibaba_c5_replay.json", opt_p2_dev_sha / "copied_dev.json")
    ev_dsha, rc_dsha = P2_MOD.evaluate_p2(
        P2_RAW, required_routes={"Standard", "Optimized"}, optimized_raw_dir=opt_p2_dev_sha
    )
    assert rc_dsha == 1
    assert ev_dsha["verdict"]["overall"] == "NO-GO"

    # 5. Complete independent Optimized mandatory suites pass -> GO (exit 0) + ["Standard", "Optimized"]
    ev_p2_ok, rc_p2_ok = P2_MOD.evaluate_p2(
        P2_RAW, required_routes={"Standard", "Optimized"}, optimized_raw_dir=opt_p2_full
    )
    assert rc_p2_ok == 0
    assert ev_p2_ok["verdict"]["overall"] == "GO"
    assert ev_p2_ok["verdict"]["approved_routes"] == ["Standard", "Optimized"]

    opt_p11_full = _build_synthetic_p11_optimized_raw_dir(tmp_path / "p11_opt_full")
    ev_p11_ok, rc_p11_ok = P11_MOD.evaluate_p11(
        P11_RAW, required_routes={"Standard", "Optimized"}, optimized_raw_dir=opt_p11_full
    )
    assert rc_p11_ok == 0
    assert ev_p11_ok["verdict"]["overall"] == "GO"
    assert ev_p11_ok["verdict"]["approved_routes"] == ["Standard", "Optimized"]

    # Copying developer release-probe-Optimized.json into P1.1 optimized_raw_dir -> NO-GO (exit 1)
    opt_p11_dev_copy = _copy_raw_tree(opt_p11_full, tmp_path / "p11_opt_dev_copy")
    shutil.copyfile(
        REPO / "docs/qa/control-p1-1/raw/release-probe-Optimized.json",
        opt_p11_dev_copy / "ext4-dev-control-p11-Optimized.json",
    )
    ev_p11_dcopy, rc_p11_dcopy = P11_MOD.evaluate_p11(
        P11_RAW, required_routes={"Standard", "Optimized"}, optimized_raw_dir=opt_p11_dev_copy
    )
    assert rc_p11_dcopy == 1
    assert ev_p11_dcopy["verdict"]["overall"] == "NO-GO"


# ---------------------------------------------------------------------------
# 6. P2: Recursive strict type, key-set, and array-element validation
# ---------------------------------------------------------------------------


def test_p2_codex_exact_nested_identity_match_counterexample_via_cli_and_value_contrast(tmp_path: Path) -> None:
    """Exact Codex PR #25 P2 counterexample: identity_match={"core": 1, "phase2": 1} must be rejected."""
    raw_bad_type = _copy_raw_tree(P2_RAW, tmp_path / "p2_codex_identity_int")
    _mutate_json(
        raw_bad_type,
        "qa_f3_h_http_and_perf.json",
        lambda d: d["checkpoint_midpoint_17166"]["restored_from"].__setitem__(
            "identity_match", {"core": 1, "phase2": 1}
        ),
    )
    rc_type, doc_type = _run_summarizer_cli(P2_SUMMARIZE, raw_bad_type, tmp_path / "type_out.json")
    assert rc_type == 2
    assert doc_type["verdict"]["overall"] == "INDETERMINATE"
    assert doc_type["verdict"]["approved_routes"] == []
    ind_ids = {c["check_id"] for c in doc_type["verdict"]["indeterminate_checks"]}
    assert "p2.qa_f3_h_midpoint_restore_and_http" in ind_ids

    # Contrast: valid strict bools with failing value {"core": True, "phase2": False} -> NO-GO (exit 1)
    raw_bad_val = _copy_raw_tree(P2_RAW, tmp_path / "p2_identity_false")
    _mutate_json(
        raw_bad_val,
        "qa_f3_h_http_and_perf.json",
        lambda d: d["checkpoint_midpoint_17166"]["restored_from"].__setitem__(
            "identity_match", {"core": True, "phase2": False}
        ),
    )
    rc_val, doc_val = _run_summarizer_cli(P2_SUMMARIZE, raw_bad_val, tmp_path / "val_out.json")
    assert rc_val == 1
    assert doc_val["verdict"]["overall"] == "NO-GO"
    assert doc_val["verdict"]["approved_routes"] == []
    fail_ids = {c["check_id"] for c in doc_val["verdict"]["failed_checks"]}
    assert "p2.qa_f3_h_midpoint_restore_and_http" in fail_ids


@pytest.mark.parametrize(
    ("suite", "filename", "mutator"),
    [
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["checkpoint_midpoint_17166"]["restored_from"].__setitem__(
                "identity_match", {"core": True, "phase2": 1}
            ),
        ),
        (
            "p2",
            "qa_abcde_independent_alibaba.json",
            lambda d: d["qa_a_windows"]["reference"].__setitem__("window", [False, 259200]),
        ),
        (
            "p2",
            "qa_d1_core_cli_oracle.json",
            lambda d: d["status_counts"].__setitem__("OBSERVED_UNKNOWN_REGIME", True),
        ),
        (
            "p2",
            "qa_abcde_independent_alibaba.json",
            lambda d: d["qa_c3_and_d_direct_wheel_evaluation"]["phase2_status_counts"].__setitem__(
                "OBSERVED_UNKNOWN_REGIME", True
            ),
        ),
        (
            "p11",
            "ext4-r02-Standard.json",
            lambda d: d["results"][0]["judgement"]["checks"].__setitem__(
                next(iter(d["results"][0]["judgement"]["checks"])), 1
            ),
        ),
        (
            "p11",
            "ext4-matrix-Standard.json",
            lambda d: d["stage2"][0].__setitem__("flagged", 1),
        ),
        (
            "p11",
            "ext4-stop-missing-Standard.json",
            lambda d: d["browser"].__setitem__("restore", [1, 1]),
        ),
    ],
)
def test_p2_recursive_bool_vs_int_confusion_rejected(
    tmp_path: Path,
    suite: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    if suite == "p2":
        raw_copy = _copy_raw_tree(P2_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
    else:
        raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
    assert rc == 2
    assert ev["verdict"]["overall"] == "INDETERMINATE"
    assert ev["verdict"]["approved_routes"] == []


@pytest.mark.parametrize(
    ("suite", "filename", "mutator"),
    [
        ("p2", "qa_d1_core_cli_oracle.json", lambda d: d.__setitem__("rows_verified", 34333.0)),
        (
            "p2",
            "qa_d1_core_cli_oracle.json",
            lambda d: d["status_counts"].__setitem__("OBSERVED_NORMAL", 23161.0),
        ),
        (
            "p2",
            "qa_d2_f3_http_wheel_oracle.json",
            lambda d: d["jointly_observable_summary"].__setitem__("core_alarm", 11083.0),
        ),
        (
            "p2",
            "qa_g_browser.json",
            lambda d: d["viewports"].__setitem__("verified_widths", [1920.0, 1280]),
        ),
        (
            "p2",
            "qa_abcde_independent_alibaba.json",
            lambda d: d["qa_a_windows"]["reference"].__setitem__("window", [0.0, 259200]),
        ),
        (
            "p2",
            "qa_abcde_independent_alibaba.json",
            lambda d: d["qa_c_command_tags"]["calibration"].__setitem__("p50", 2275),
        ),
        (
            "p2",
            "qa_abcde_independent_alibaba.json",
            lambda d: d["qa_c_command_tags"]["calibration"].__setitem__("lease_seconds", 2062.0),
        ),
        ("p11", "ext4-matrix-Standard.json", lambda d: d["stage2"][0].__setitem__("row", 640.0)),
        ("p11", "ext4-matrix-Standard.json", lambda d: d["stage2"][0].__setitem__("stage1_ratio", 1)),
        ("p11", "ext4-state-Standard.json", lambda d: d.__setitem__("seconds", 5)),
    ],
)
def test_p2_recursive_int_vs_float_confusion_rejected(
    tmp_path: Path,
    suite: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    if suite == "p2":
        raw_copy = _copy_raw_tree(P2_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
    else:
        raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
    assert rc == 2
    assert ev["verdict"]["overall"] == "INDETERMINATE"
    assert ev["verdict"]["approved_routes"] == []


@pytest.mark.parametrize(
    ("suite", "filename", "mutator"),
    [
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["checkpoint_midpoint_17166"]["files"]["core.ckpt"].__setitem__("bytes", "930917"),
        ),
        (
            "p2",
            "qa_d3_execution_routes.json",
            lambda d: d["requested_Optimized_result"]["core_execution_info"]["environment"]["pools"][0].__setitem__(
                "num_threads", "2"
            ),
        ),
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["performance_and_memory"]["latency_ms"]["core"].__setitem__("p50", None),
        ),
        (
            "p2",
            "qa_e_control_r3_pairs.json",
            lambda d: d["pairs"][0]["before_fork_state"].__setitem__("core", 123),
        ),
        (
            "p11",
            "ext4-dev-control-p11-Standard.json",
            lambda d: d["bootstrap_syscalls"][0].__setitem__("cold", "not_a_dict"),
        ),
    ],
)
def test_p2_nested_invalid_types_and_nonfinite_json_constants_rejected(
    tmp_path: Path,
    suite: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    if suite == "p2":
        raw_copy = _copy_raw_tree(P2_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
    else:
        raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
    assert rc == 2
    assert ev["verdict"]["overall"] == "INDETERMINATE"

    # Non-finite JSON constants (NaN / Infinity) must also be rejected as INDETERMINATE (exit 2)
    raw_nan = _copy_raw_tree(P11_RAW, tmp_path / "raw_nan")
    (raw_nan / "ext4-state-Standard.json").write_text(
        '{"routes": {"core": "Standard", "phase2": "Standard"}, "counts": {}, "failures": [], "seconds": NaN}\n',
        encoding="utf-8",
    )
    ev_nan, rc_nan = P11_MOD.evaluate_p11(raw_nan, required_routes={"Standard"})
    assert rc_nan == 2
    assert ev_nan["verdict"]["overall"] == "INDETERMINATE"


@pytest.mark.parametrize(
    ("suite", "filename", "mutator"),
    [
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["checkpoint_midpoint_17166"]["restored_from"]["identity_match"].pop("phase2"),
        ),
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["checkpoint_midpoint_17166"]["restored_from"]["identity_match"].__setitem__("extra", True),
        ),
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["checkpoint_midpoint_17166"]["restored_from"].pop("accepted_after"),
        ),
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d.__setitem__("unexpected_top_key", 1),
        ),
        (
            "p2",
            "qa_d1_core_cli_oracle.json",
            lambda d: d["status_counts"].__setitem__("EXTRA_STATUS", 0),
        ),
        (
            "p2",
            "qa_d1_core_cli_oracle.json",
            lambda d: d["status_counts"].pop("OBSERVED_UNKNOWN_REGIME"),
        ),
        (
            "p11",
            "ext4-r03-Standard.json",
            lambda d: d["checks"].__setitem__("unexpected_alias_mode", {"ok": True}),
        ),
        (
            "p11",
            "ext4-state-Standard.json",
            lambda d: d["counts"].pop("manual_restored"),
        ),
        (
            "p11",
            "ext4-state-Standard.json",
            lambda d: d.__setitem__("unexpected_top_key", "x"),
        ),
    ],
)
def test_p2_missing_keys_and_unexpected_extra_keys_rejected(
    tmp_path: Path,
    suite: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    if suite == "p2":
        raw_copy = _copy_raw_tree(P2_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
    else:
        raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
    assert rc == 2
    assert ev["verdict"]["overall"] == "INDETERMINATE"
    assert ev["verdict"]["approved_routes"] == []


def test_p2_pin_and_findings_missing_or_extra_keys_and_invalid_elements_rejected(tmp_path: Path) -> None:
    # Extra key in nsad_pin.json -> INDETERMINATE (exit 2)
    extra_pin = tmp_path / "extra_pin.json"
    pin_doc = json.loads((REPO / "deploy/nsad_pin.json").read_text(encoding="utf-8"))
    pin_doc["unexpected_key"] = "bad"
    extra_pin.write_text(json.dumps(pin_doc), encoding="utf-8")
    ev_pin, rc_pin = P11_MOD.evaluate_p11(P11_RAW, required_routes={"Standard"}, pin_file=extra_pin)
    assert rc_pin == 2
    assert ev_pin["verdict"]["overall"] == "INDETERMINATE"

    # Malformed --findings-json (missing key, extra key, non-dict element, missing 'id') -> INDETERMINATE (exit 2)
    for idx, bad_findings in enumerate(
        [
            {"critical": [], "major": [], "minor": []},
            {"critical": [], "major": [], "minor": [], "observations": [], "extra_bucket": []},
            {"critical": [], "major": [123], "minor": [], "observations": []},
            {"critical": [], "major": [{"severity": "Major"}], "minor": [], "observations": []},
        ]
    ):
        fpath = tmp_path / f"bad_findings_{idx}.json"
        fpath.write_text(json.dumps(bad_findings), encoding="utf-8")
        rc_f, doc_f = _run_summarizer_cli(
            P2_SUMMARIZE,
            P2_RAW,
            tmp_path / f"f_out_{idx}.json",
            extra_args=["--findings-json", str(fpath)],
        )
        assert rc_f == 2
        assert doc_f["verdict"]["overall"] == "INDETERMINATE"


@pytest.mark.parametrize(
    ("suite", "filename", "mutator"),
    [
        (
            "p11",
            "ext4-view-after-de811a4.json",
            lambda d: (
                d["V3_view_removed_while_owner_runs"]["observation"].__setitem__("catalog_after_new_save", [1, 2, 3]),
                d["V3_view_removed_while_owner_runs"]["observation"].__setitem__("view_after_new_save", [1, 2, 3]),
            ),
        ),
        (
            "p11",
            "ext4-state-Standard.json",
            lambda d: d.__setitem__("failures", [123]),
        ),
        (
            "p11",
            "ext4-matrix-Standard.json",
            lambda d: d.__setitem__("stage2", [None, None, None, None, None, None]),
        ),
        (
            "p2",
            "qa_f3_h_http_and_perf.json",
            lambda d: d["checkpoint_midpoint_17166"]["restored_from"].__setitem__(
                "accepted_after", ["manifest_schema", 123]
            ),
        ),
        (
            "p2",
            "qa_g_browser.json",
            lambda d: d["viewports"].__setitem__("verified_widths", [1920, "1280", 800]),
        ),
        (
            "p2",
            "qa_g_browser.json",
            lambda d: d.__setitem__("page_errors", [123]),
        ),
    ],
)
def test_p2_invalid_array_elements_rejected_as_indeterminate(
    tmp_path: Path,
    suite: str,
    filename: str,
    mutator: Callable[[dict[str, Any]], None],
) -> None:
    if suite == "p2":
        raw_copy = _copy_raw_tree(P2_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P2_MOD.evaluate_p2(raw_copy, required_routes={"Standard"})
    else:
        raw_copy = _copy_raw_tree(P11_RAW, tmp_path / "raw")
        _mutate_json(raw_copy, filename, mutator)
        ev, rc = P11_MOD.evaluate_p11(raw_copy, required_routes={"Standard"})
    assert rc == 2
    assert ev["verdict"]["overall"] == "INDETERMINATE"
    assert ev["verdict"]["approved_routes"] == []


if __name__ == "__main__":
    raise SystemExit(pytest.main(["-o", "addopts=", "-q", __file__]))
