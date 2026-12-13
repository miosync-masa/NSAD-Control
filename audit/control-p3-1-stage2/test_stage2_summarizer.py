#!/usr/bin/env python3
"""Self-verification test suite for Control-P3.1 Stage 2 independent audit tooling.

Proves that the Stage 2 audit summarizer (`summarize.py`) and README CLI commands:
  1. Derive `NO-GO` and non-zero exit code (`1`) on the unmodified Stage 2 raw
     evidence (due to Major findings CP3-S2-F01, CP3-S2-F02, CP3-S2-F03).
  2. Derive `GO` and exit code `0` (scoped strictly to `["Standard"]`) when all
     3 failing sub-cases are repaired in a healthy control copy.
  3. Detect a single injected failure on EVERY mandatory gate (28 single-failure
     mutations from the healthy control copy -> `NO-GO`, exit code `1`).
  4. Reject missing files, corrupted JSON, non-object JSON, strict type
     confusions (`bool` vs `int`), cross-evidence contradictions, and unexecuted
     required routes (`--require-route Optimized`) with non-`GO` and non-zero
     exit codes (`1` or `2`).
  5. Match every Python reproduction command in `audit/control-p3-1-stage2/README.md`
     against the actual `build_parser()` of each script.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

STAGE2_AUDIT_DIR = Path(__file__).resolve().parent
REPO_ROOT = STAGE2_AUDIT_DIR.parents[1]
RAW_DIR = REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2" / "raw"

EXPECTED_RAW_FILES = (
    "static_and_tests.json",
    "a01_canonical_and_index.json",
    "a02_durability_and_ownership.json",
    "a03_generations_and_transitions.json",
    "a04_wheel_equivalence.json",
    "a05_memory_and_perf.json",
    "a06_concurrency_and_leaks.json",
)


def load_module_from(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


SUMMARIZE_MOD = load_module_from(STAGE2_AUDIT_DIR / "summarize.py", "stage2_summarize")
GATE_MOD = load_module_from(STAGE2_AUDIT_DIR / "verdict_gate.py", "stage2_verdict_gate")


def build_healthy_control_dir(dst_raw: Path) -> Path:
    """Copy actual raw evidence into `dst_raw` and repair the 3 known Stage 2 Major defects."""
    shutil.copytree(RAW_DIR, dst_raw)

    a01_path = dst_raw / "a01_canonical_and_index.json"
    a01 = json.loads(a01_path.read_text(encoding="utf-8"))
    a01["cases"]["a01_03_semantic_cross_kind_offset_swap"]["pass"] = True
    a01["cases"]["a01_03_semantic_cross_kind_offset_swap"]["cross_kind_swap_detected_on_read"] = True
    a01["cases"]["a01_03_semantic_cross_kind_offset_swap"]["manual_save_http_status"] = 409
    a01["cases"]["a01_05_clock_mapping_tamper_canonical_and_checkpoint"]["pass"] = True
    a01["cases"]["a01_05_clock_mapping_tamper_canonical_and_checkpoint"][
        "canonical_corrupted_events_surviving_recover"
    ] = 0
    a01["cases"]["a01_05_clock_mapping_tamper_canonical_and_checkpoint"]["manual_save_http_status"] = 409
    a01["all_passed"] = True
    a01["failed_cases"] = []
    a01["cases_passed"] = a01["cases_total"]
    a01_path.write_text(json.dumps(a01, indent=2) + "\n", encoding="utf-8")

    a02_path = dst_raw / "a02_durability_and_ownership.json"
    a02 = json.loads(a02_path.read_text(encoding="utf-8"))
    a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]["pass"] = True
    a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]["real_kernel_tmpfs_enospc"]["pass"] = True
    a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]["real_kernel_tmpfs_enospc"][
        "reboot_restore_c1_http"
    ] = 200
    a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]["real_ext4_pre_head_eio"]["pass"] = True
    a02["cases"]["a02_03_pre_head_abort_prior_checkpoint_isolation"]["real_ext4_pre_head_eio"][
        "reboot_restore_c1_http"
    ] = 200
    a02["all_passed"] = True
    a02["failed_cases"] = []
    a02["cases_passed"] = a02["cases_total"]
    a02_path.write_text(json.dumps(a02, indent=2) + "\n", encoding="utf-8")
    return dst_raw


def mutate_json(raw_dir: Path, filename: str, mutator: Any) -> None:
    p = raw_dir / filename
    doc = json.loads(p.read_text(encoding="utf-8"))
    mutator(doc)
    p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def test_actual_raw_evidence_evaluates_to_no_go_exit_1(tmp_path: Path) -> None:
    for fname in EXPECTED_RAW_FILES:
        assert (RAW_DIR / fname).is_file(), f"Missing raw evidence file: {fname}"

    out_json = tmp_path / "evidence.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(STAGE2_AUDIT_DIR / "summarize.py"),
            "--raw-dir",
            str(RAW_DIR),
            "--output",
            str(out_json),
            "--require-route",
            "Standard",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == GATE_MOD.EXIT_NO_GO == 1
    doc = json.loads(out_json.read_text(encoding="utf-8"))
    assert doc["verdict"]["overall"] == "NO-GO"
    assert doc["verdict"]["exit_code"] == 1
    assert doc["verdict"]["approved_routes"] == []
    assert doc["verdict"]["gate_counts"]["required_total"] == 29
    assert doc["verdict"]["gate_counts"]["required_failed"] == 3
    assert doc["verdict"]["gate_counts"]["major_findings"] == 3
    finding_ids = {f["id"] for f in doc["findings"] if f["severity"] == "Major"}
    assert finding_ids == {"CP3-S2-F01", "CP3-S2-F02", "CP3-S2-F03"}
    assert len(doc["verdict"]["unexecuted_items"]) == 3
    assert len(doc["verdict"]["out_of_scope_items"]) == 3


def test_healthy_control_copy_evaluates_to_go_exit_0_standard_only(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "healthy_raw")
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_GO == 0
    assert evidence["verdict"]["overall"] == "GO"
    assert evidence["verdict"]["approved_routes"] == ["Standard"]
    assert "Optimized" not in evidence["verdict"]["approved_routes"]
    assert evidence["verdict"]["gate_counts"]["required_total"] == 29
    assert evidence["verdict"]["gate_counts"]["required_passed"] == 29
    assert evidence["verdict"]["gate_counts"]["required_failed"] == 0
    assert evidence["verdict"]["gate_counts"]["major_findings"] == 0


def _set_case_fail(doc: dict[str, Any], case_key: str) -> None:
    doc["cases"][case_key]["pass"] = False
    doc["all_passed"] = False


def _set_check_fail(doc: dict[str, Any], check_key: str) -> None:
    doc["checks"][check_key] = False
    doc["all_passed"] = False


SINGLE_FAILURE_MUTATIONS: list[tuple[str, str, Any]] = [
    (
        "s2.static_git_and_frozen_boundaries",
        "static_and_tests.json",
        lambda d: _set_check_fail(d, "frozen_boundaries_zero_diff"),
    ),
    (
        "s2.static_backend_pytest_and_ruff",
        "static_and_tests.json",
        lambda d: (
            _set_check_fail(d, "backend_pytest_passed"),
            d["test_suites"].__setitem__("backend_pytest_failed", 1),
        ),
    ),
    (
        "s2.static_frontend_vitest_and_build",
        "static_and_tests.json",
        lambda d: (
            _set_check_fail(d, "frontend_vitest_passed"),
            d["test_suites"].__setitem__("frontend_vitest_passed", 6),
        ),
    ),
    (
        "s2.a01_01_sqlite_rebuild_and_frontier_cap",
        "a01_canonical_and_index.json",
        lambda d: _set_case_fail(d, "a01_01_sqlite_rebuild_and_frontier_cap"),
    ),
    (
        "s2.a01_02_partial_loss_wrong_hash_and_same_kind_swap",
        "a01_canonical_and_index.json",
        lambda d: _set_case_fail(d, "a01_02_partial_loss_wrong_hash_and_same_kind_swap"),
    ),
    (
        "s2.a01_03_semantic_cross_kind_offset_swap",
        "a01_canonical_and_index.json",
        lambda d: _set_case_fail(d, "a01_03_semantic_cross_kind_offset_swap"),
    ),
    (
        "s2.a01_04_event_index_omission_and_spurious_detection",
        "a01_canonical_and_index.json",
        lambda d: _set_case_fail(d, "a01_04_event_index_omission_and_spurious_detection"),
    ),
    (
        "s2.a01_05_clock_mapping_tamper",
        "a01_canonical_and_index.json",
        lambda d: _set_case_fail(d, "a01_05_clock_mapping_tamper_canonical_and_checkpoint"),
    ),
    (
        "s2.a01_06_segment_and_head_integrity_refusals",
        "a01_canonical_and_index.json",
        lambda d: _set_case_fail(d, "a01_06_segment_and_head_integrity_refusals"),
    ),
    (
        "s2.a02_01_commit_boundaries_and_syscall_faults",
        "a02_durability_and_ownership.json",
        lambda d: _set_case_fail(d, "a02_01_commit_boundaries_and_syscall_faults"),
    ),
    (
        "s2.a02_02_real_kernel_tmpfs_enospc_mid_stream",
        "a02_durability_and_ownership.json",
        lambda d: _set_case_fail(d, "a02_02_real_kernel_tmpfs_enospc_mid_stream"),
    ),
    (
        "s2.a02_03_pre_head_checkpoint_isolation",
        "a02_durability_and_ownership.json",
        lambda d: _set_case_fail(d, "a02_03_pre_head_abort_prior_checkpoint_isolation"),
    ),
    (
        "s2.a02_04_fork_isolation_and_contender_zero_tree_diff",
        "a02_durability_and_ownership.json",
        lambda d: _set_case_fail(d, "a02_04_fork_isolation_and_contender_zero_tree_diff"),
    ),
    (
        "s2.a02_05_path_replacement_post_stop_and_untrusted_revision",
        "a02_durability_and_ownership.json",
        lambda d: _set_case_fail(d, "a02_05_path_replacement_post_stop_and_untrusted_revision_zero_writes"),
    ),
    (
        "s2.a03_01_p2_vs_stage2_multistep_equivalence",
        "a03_generations_and_transitions.json",
        lambda d: _set_case_fail(d, "a03_01_p2_vs_stage2_multistep_equivalence"),
    ),
    (
        "s2.a03_02_pinned_old_generation_and_auto_clock_ref",
        "a03_generations_and_transitions.json",
        lambda d: _set_case_fail(d, "a03_02_pinned_old_generation_and_auto_clock_ref_tamper_fallback"),
    ),
    (
        "s2.a03_03_durable_head_vs_published_frontier_and_orphan",
        "a03_generations_and_transitions.json",
        lambda d: _set_case_fail(d, "a03_03_durable_head_vs_published_frontier_and_orphan_non_adoption"),
    ),
    (
        "s2.a03_04_stage3_operation_id_handoff",
        "a03_generations_and_transitions.json",
        lambda d: _set_case_fail(d, "a03_04_stage3_operation_id_handoff_recorded"),
    ),
    (
        "s2.a04_sequential_34334_canonical_oracle",
        "a04_wheel_equivalence.json",
        lambda d: d["sequential_canonical_oracle"].__setitem__("mismatches", 1),
    ),
    (
        "s2.a04_separate_process_midpoint_17166_restore",
        "a04_wheel_equivalence.json",
        lambda d: d["canonical_generations_verified"]["restored_from_midpoint_17166"].__setitem__(
            "post_restore_34334_mismatches", 1
        ),
    ),
    (
        "s2.a04_unchanged_pr2_314603_projection",
        "a04_wheel_equivalence.json",
        lambda d: d["unchanged_pr2_fixed_projection"].__setitem__("mismatches", 2),
    ),
    (
        "s2.a05_container_bounds_and_compact_auto",
        "a05_memory_and_perf.json",
        lambda d: _set_check_fail(d, "container_bounds_respected"),
    ),
    (
        "s2.a05_alternating_rss_hwm_and_slope_vs_p2",
        "a05_memory_and_perf.json",
        lambda d: _set_check_fail(d, "stage2_reduces_end_rss_vs_p2"),
    ),
    (
        "s2.a05_ws_max_multiscale_and_i19_envelope",
        "a05_memory_and_perf.json",
        lambda d: _set_check_fail(d, "i19_envelope_and_no_filtering"),
    ),
    (
        "s2.a06_4slot_limit_asgi_and_real_tcp",
        "a06_concurrency_and_leaks.json",
        lambda d: _set_case_fail(d, "asgi_4slot_limit_and_simultaneous_legacy_plus_export"),
    ),
    (
        "s2.a06_slow_pinned_reader_and_sqlite_interleave",
        "a06_concurrency_and_leaks.json",
        lambda d: _set_case_fail(d, "slow_pinned_reader_across_writes_and_generation_switch"),
    ),
    (
        "s2.a06_disconnect_cancel_exception_zero_leaks",
        "a06_concurrency_and_leaks.json",
        lambda d: _set_case_fail(d, "real_tcp_4slot_disconnects_cancellations_and_fd_leaks"),
    ),
    (
        "s2.cross_evidence_consistency",
        "a05_memory_and_perf.json",
        lambda d: d["direct_trials"]["stage2"][0].__setitem__("total_records", 34333),
    ),
]


@pytest.mark.parametrize(("expected_gate_id", "target_file", "mutator"), SINGLE_FAILURE_MUTATIONS)
def test_single_failure_mutation_flips_go_to_no_go(
    tmp_path: Path,
    expected_gate_id: str,
    target_file: str,
    mutator: Any,
) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "mut_raw")
    mutate_json(healthy_dir, target_file, mutator)
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"
    failed_ids = {c["check_id"] for c in evidence["verdict"]["failed_checks"]}
    assert expected_gate_id in failed_ids


def test_live_wheel_pin_mismatch_flips_go_to_no_go(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "wheel_mut")
    bad_pin = tmp_path / "bad_nsad_pin.json"
    pin_doc = json.loads((REPO_ROOT / "deploy" / "nsad_pin.json").read_text(encoding="utf-8"))
    pin_doc["wheel_sha256"] = "0" * 64
    bad_pin.write_text(json.dumps(pin_doc), encoding="utf-8")
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir, pin_path=bad_pin)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"
    failed_ids = {c["check_id"] for c in evidence["verdict"]["failed_checks"]}
    assert "s2.live_wheel_provenance" in failed_ids


def test_contradictory_all_passed_header_triggers_no_go(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "contra_raw")
    # Every individual case in a03 passes, while top-level all_passed contradicts them as False
    mutate_json(healthy_dir, "a03_generations_and_transitions.json", lambda d: d.__setitem__("all_passed", False))
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"
    failed_ids = {c["check_id"] for c in evidence["verdict"]["failed_checks"]}
    assert "s2.cross_evidence_consistency" in failed_ids


@pytest.mark.parametrize("missing_file", EXPECTED_RAW_FILES)
def test_missing_raw_file_evaluates_to_indeterminate_exit_2(tmp_path: Path, missing_file: str) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "miss_raw")
    (healthy_dir / missing_file).unlink()
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"
    assert evidence["verdict"]["approved_routes"] == []


@pytest.mark.parametrize("bad_payload", ["{truncated", "[]", '"GO"', "123", "null"])
def test_corrupted_or_non_object_json_evaluates_to_indeterminate_exit_2(tmp_path: Path, bad_payload: str) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "bad_json_raw")
    (healthy_dir / "a04_wheel_equivalence.json").write_text(bad_payload, encoding="utf-8")
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"


@pytest.mark.parametrize(
    ("target_file", "type_mutator"),
    [
        # int `1` in place of strict bool `True`
        ("a04_wheel_equivalence.json", lambda d: d.__setitem__("all_passed", 1)),
        # bool `False` in place of strict int `0` (`False == 0` in Python unless strict type-checked!)
        (
            "a04_wheel_equivalence.json",
            lambda d: d["sequential_canonical_oracle"].__setitem__("mismatches", False),
        ),
        # bool `True` in place of strict int `trials_per_variant`
        ("a05_memory_and_perf.json", lambda d: d.__setitem__("trials_per_variant", True)),
        # string `"0.0"` in place of float `0.0`
        (
            "a04_wheel_equivalence.json",
            lambda d: d["sequential_canonical_oracle"].__setitem__("float_tolerance", "0.0"),
        ),
    ],
)
def test_strict_type_confusion_rejected_as_indeterminate(
    tmp_path: Path,
    target_file: str,
    type_mutator: Any,
) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "type_raw")
    mutate_json(healthy_dir, target_file, type_mutator)
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"


def test_requiring_unexecuted_optimized_route_evaluates_to_indeterminate_exit_2(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "opt_req_raw")
    # Ensure environment declares ineligible Xeon host (`eligible_for_real_optimized: False`)
    mutate_json(
        healthy_dir,
        "static_and_tests.json",
        lambda d: d["environment"].__setitem__("eligible_for_real_optimized", False),
    )
    evidence, rc = SUMMARIZE_MOD.evaluate_stage2_evidence(healthy_dir, require_optimized_route=True)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"
    ind_ids = {c["check_id"] for c in evidence["verdict"]["indeterminate_checks"]}
    assert "s2.real_optimized_route" in ind_ids


def test_readme_commands_match_implemented_cli_parsers() -> None:
    readme_text = (STAGE2_AUDIT_DIR / "README.md").read_text(encoding="utf-8")
    code_blocks = re.findall(r"```bash\n(.*?)```", readme_text, flags=re.DOTALL)
    assert len(code_blocks) >= 8

    script_modules: dict[str, Any] = {}
    for script_name in (
        "probe_static_and_tests.py",
        "probe_a01_canonical_and_index.py",
        "probe_a02_durability_and_ownership.py",
        "probe_a03_generations_and_transitions.py",
        "probe_a04_wheel_equivalence.py",
        "probe_a05_memory_and_perf.py",
        "probe_a06_concurrency_and_leaks.py",
        "summarize.py",
    ):
        script_path = STAGE2_AUDIT_DIR / script_name
        assert script_path.is_file(), f"Missing script referenced by audit suite: {script_name}"
        mod = load_module_from(script_path, f"cli_check_{script_name.replace('.', '_')}")
        assert hasattr(mod, "build_parser"), f"{script_name} missing build_parser()"
        script_modules[f"audit/control-p3-1-stage2/{script_name}"] = mod

    verified_scripts: set[str] = set()
    produced_outputs: set[str] = set()
    for block in code_blocks:
        joined = block.replace("\\\n", " ")
        for raw_line in joined.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "export ", "git ")) or "-m pytest" in line:
                continue
            tokens = shlex.split(line)
            # Strip leading VAR=VAL env assignments
            while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
                tokens = tokens[1:]
            assert tokens and tokens[0].endswith("python")
            script_rel = tokens[1]
            assert script_rel in script_modules, f"Unknown script in README: {script_rel}"
            argv = copy.deepcopy(tokens[2:])
            parsed = script_modules[script_rel].build_parser().parse_args(argv)
            verified_scripts.add(script_rel)
            if hasattr(parsed, "output") and parsed.output is not None:
                produced_outputs.add(Path(parsed.output).name)

    assert verified_scripts == set(script_modules.keys())
    for raw_name in EXPECTED_RAW_FILES:
        assert raw_name in produced_outputs, f"README does not show how to generate {raw_name}"
    assert "evidence.json" in produced_outputs
