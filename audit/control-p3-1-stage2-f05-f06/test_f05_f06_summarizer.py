#!/usr/bin/env python3
"""Self-verification test suite for Control-P3.1 Stage 2 F05/F06 Independent Closure Audit (`dadbbd0`).

Proves that `audit/control-p3-1-stage2-f05-f06/summarize.py` and `README.md`:
  1. Derive `NO-GO` and exit code `1` on the actual `dadbbd0` raw evidence (verifying
     `CP3-S2-F01..F06` closed while catching residual Major `CP3-S2-F07` on
     `s2f.f05_post_stop_latched_and_unpolled_admission`).
  2. Derive `GO` and exit code `0` (strictly scoped to `["Standard"]`) when the residual
     unpolled-admission defect is repaired in a healthy control copy (40/40 mandatory gates passed).
  3. Detect a single injected failure on EVERY ONE of the 40 mandatory gates (39 JSON
     mutations + 1 live wheel pin mismatch = 40/40 gates -> `NO-GO`, exit code `1`).
  4. Reject missing files (across all 12 raw files), corrupted/non-object JSON, strict
     `bool` vs `int` type confusion, cross-evidence contradictions, relaxed A06 timeout /
     4-slot / 30s flags, and unexecuted `--require-route Optimized` with non-`GO` and
     non-zero exit codes (`1` or `2`).
  5. Match every Python reproduction command in `audit/control-p3-1-stage2-f05-f06/README.md`
     against each script's `build_parser()` and confirm all 12 raw files + `evidence.json`
     are covered.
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

F05_F06_AUDIT_DIR = Path(__file__).resolve().parent
REPO_ROOT = F05_F06_AUDIT_DIR.parents[1]
INITIAL_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2"
F05_F06_RAW_DIR = REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2-f05-f06" / "raw"

EXPECTED_RAW_FILES = (
    "static_and_tests.json",
    "a01_canonical_and_index.json",
    "a02_durability_and_ownership.json",
    "a03_generations_and_transitions.json",
    "a04_wheel_equivalence.json",
    "a05_memory_and_perf.json",
    "a06_concurrency_and_leaks.json",
    "closure_f01_f04.json",
    "closure_f05_admission_projection.json",
    "closure_f06_lock_contract.json",
    "closure_a06_recheck.json",
    "closure_local_perf.json",
)


def load_module_from(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


SUMMARIZE_MOD = load_module_from(F05_F06_AUDIT_DIR / "summarize.py", "stage2_f05_f06_summarize")
GATE_MOD = load_module_from(INITIAL_AUDIT_DIR / "verdict_gate.py", "stage2_f05_f06_verdict_gate")


def build_healthy_control_dir(dst_raw: Path) -> Path:
    """Copy actual F05/F06 raw evidence and repair residual CP3-S2-F07 in `closure_f05_admission_projection.json`."""
    shutil.copytree(F05_F06_RAW_DIR, dst_raw)
    cf05_path = dst_raw / "closure_f05_admission_projection.json"
    cf05 = json.loads(cf05_path.read_text(encoding="utf-8"))
    c4 = cf05["cases"]["post_stop_refusal_latched_and_unpolled_disk_transitions"]
    c4["pass"] = True
    c4["unpolled_ws_on_missing_revision"]["pass"] = True
    c4["unpolled_ws_on_missing_revision"]["close_code"] = 1013
    c4["unpolled_ws_on_missing_revision"]["accepted_and_sent_hello_before_rejection"] = False
    for entry in c4["unpolled_real_tcp_disk_transitions"].values():
        entry["pass"] = True
        entry["http_statuses_without_prior_status_poll"] = {
            k: 409 for k in entry["http_statuses_without_prior_status_poll"]
        }
        entry["internal_cached_read_refused_without_prior_status_poll"] = True
        entry["spurious_projection_read_fault"] = None
    cf05["all_passed"] = True
    cf05["failed_cases"] = []
    cf05["cases_passed"] = cf05["cases_total"]
    cf05_path.write_text(json.dumps(cf05, indent=2) + "\n", encoding="utf-8")
    return dst_raw


def mutate_json(raw_dir: Path, filename: str, mutator: Any) -> None:
    p = raw_dir / filename
    doc = json.loads(p.read_text(encoding="utf-8"))
    mutator(doc)
    p.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _set_case_fail(doc: dict[str, Any], case_key: str) -> None:
    doc["cases"][case_key]["pass"] = False
    doc["all_passed"] = False


def _set_check_fail(doc: dict[str, Any], check_key: str) -> None:
    doc["checks"][check_key] = False
    doc["all_passed"] = False


def test_actual_f05_f06_raw_evidence_evaluates_to_no_go_exit_1_due_to_f07(tmp_path: Path) -> None:
    for fname in EXPECTED_RAW_FILES:
        assert (F05_F06_RAW_DIR / fname).is_file(), f"Missing F05/F06 raw evidence file: {fname}"

    out_json = tmp_path / "f05_f06_evidence.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(F05_F06_AUDIT_DIR / "summarize.py"),
            "--raw-dir",
            str(F05_F06_RAW_DIR),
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
    assert doc["verdict"]["gate_counts"]["required_total"] == 40
    assert doc["verdict"]["gate_counts"]["required_passed"] == 39
    assert doc["verdict"]["gate_counts"]["required_failed"] == 1
    for fid in ("CP3-S2-F01", "CP3-S2-F02", "CP3-S2-F03", "CP3-S2-F04", "CP3-S2-F05", "CP3-S2-F06"):
        assert doc["findings_closure_status"][fid] == "CLOSED"
    major_ids = {f["id"] for f in doc["findings"] if f["severity"] == "Major"}
    assert "CP3-S2-F07" in major_ids


def test_healthy_control_evaluates_to_go_exit_0_standard_only(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "healthy_raw")
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_GO == 0
    assert evidence["verdict"]["overall"] == "GO"
    assert evidence["verdict"]["approved_routes"] == ["Standard"]
    assert evidence["verdict"]["gate_counts"]["required_total"] == 40
    assert evidence["verdict"]["gate_counts"]["required_passed"] == 40
    assert evidence["verdict"]["gate_counts"]["required_failed"] == 0
    assert evidence["findings"] == []


SINGLE_FAILURE_MUTATIONS: list[tuple[str, str, Any]] = [
    (
        "s2.static_git_and_frozen_boundaries",
        "static_and_tests.json",
        lambda d: _set_check_fail(d, "pr27_probe_hashes_unmodified"),
    ),
    (
        "s2.static_backend_pytest_and_ruff",
        "static_and_tests.json",
        lambda d: _set_check_fail(d, "backend_pytest_passed"),
    ),
    (
        "s2.static_frontend_vitest_and_build",
        "static_and_tests.json",
        lambda d: _set_check_fail(d, "frontend_vitest_passed"),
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
        lambda d: d["unchanged_pr2_fixed_projection"].__setitem__("mismatches", 1),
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
        lambda d: d["cases"]["reader_slot_release_under_aborted_future_write_f04_diagnostic"].__setitem__(
            "in_flight_pinned_reader_aborted_mid_stream", True
        ),
    ),
    (
        "s2c.unmodified_pr26_before_vs_after",
        "closure_f01_f04.json",
        lambda d: _set_case_fail(d, "unmodified_pr26_counterexamples_before_vs_after"),
    ),
    (
        "s2c.f01_expanded_closure_matrix",
        "closure_f01_f04.json",
        lambda d: _set_case_fail(d, "f01_expanded_closure_matrix"),
    ),
    (
        "s2c.f02_expanded_closure_matrix",
        "closure_f01_f04.json",
        lambda d: _set_case_fail(d, "f02_expanded_closure_matrix"),
    ),
    (
        "s2c.f03_expanded_closure_matrix",
        "closure_f01_f04.json",
        lambda d: _set_case_fail(d, "f03_expanded_closure_matrix"),
    ),
    (
        "s2c.f04_expanded_closure_matrix",
        "closure_f01_f04.json",
        lambda d: _set_case_fail(d, "f04_expanded_closure_matrix"),
    ),
    (
        "s2c.a06_nondeterminism_investigation",
        "closure_a06_recheck.json",
        lambda d: _set_check_fail(d, "optimized_2_of_3_report_matches_known_teardown_429_mechanism"),
    ),
    (
        "s2c.f02_hmac_local_perf_and_storage",
        "closure_local_perf.json",
        lambda d: _set_check_fail(d, "auto_save_clock_reference_o1_under_100us"),
    ),
    (
        "s2f.unmodified_pr27_f05_before_vs_after",
        "closure_f05_admission_projection.json",
        lambda d: _set_case_fail(d, "unmodified_pr27_f05_before_vs_after"),
    ),
    (
        "s2f.f05_clock_revocation_separation_atomicity_and_generations",
        "closure_f05_admission_projection.json",
        lambda d: _set_case_fail(d, "admission_projection_separation_atomicity_monotonicity_and_generations"),
    ),
    (
        "s2f.f05_post_stop_latched_and_unpolled_admission",
        "closure_f05_admission_projection.json",
        lambda d: _set_case_fail(d, "post_stop_refusal_latched_and_unpolled_disk_transitions"),
    ),
    (
        "s2f.f06_shared_rlock_paged_scan_and_zero_sql_auto",
        "closure_f06_lock_contract.json",
        lambda d: _set_case_fail(d, "paged_128_clock_state_completeness_and_interpage_races"),
    ),
    (
        "s2.cross_evidence_consistency",
        "a05_memory_and_perf.json",
        lambda d: d["direct_trials"]["stage2"][0].__setitem__("total_records", 34333),
    ),
]


@pytest.mark.parametrize(("expected_gate_id", "target_file", "mutator"), SINGLE_FAILURE_MUTATIONS)
def test_single_failure_mutation_on_all_39_json_gates_flips_go_to_no_go(
    tmp_path: Path,
    expected_gate_id: str,
    target_file: str,
    mutator: Any,
) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "mut_raw")
    mutate_json(healthy_dir, target_file, mutator)
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"
    failed_ids = {c["check_id"] for c in evidence["verdict"]["failed_checks"]}
    assert expected_gate_id in failed_ids


def test_live_wheel_pin_mismatch_gate_40_flips_go_to_no_go(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "wheel_mut")
    bad_pin = tmp_path / "bad_nsad_pin.json"
    pin_doc = json.loads((REPO_ROOT / "deploy" / "nsad_pin.json").read_text(encoding="utf-8"))
    pin_doc["wheel_sha256"] = "0" * 64
    bad_pin.write_text(json.dumps(pin_doc), encoding="utf-8")
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir, pin_path=bad_pin)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"
    assert "s2.live_wheel_provenance" in {c["check_id"] for c in evidence["verdict"]["failed_checks"]}


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [
        ("timeouts_or_thresholds_relaxed", True),
        ("four_slot_limit_preserved", False),
        ("thirty_second_send_deadline_preserved", False),
    ],
)
def test_a06_limit_or_timeout_relaxation_rejected_as_no_go(
    tmp_path: Path, field_name: str, bad_value: bool
) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "relax_raw")
    mutate_json(healthy_dir, "closure_a06_recheck.json", lambda d: d.__setitem__(field_name, bad_value))
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"
    assert "s2c.a06_nondeterminism_investigation" in {c["check_id"] for c in evidence["verdict"]["failed_checks"]}


def test_contradictory_all_passed_header_triggers_no_go(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "contra_raw")
    mutate_json(healthy_dir, "closure_f06_lock_contract.json", lambda d: d.__setitem__("all_passed", False))
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_NO_GO == 1
    assert evidence["verdict"]["overall"] == "NO-GO"


@pytest.mark.parametrize("missing_file", EXPECTED_RAW_FILES)
def test_missing_raw_file_evaluates_to_indeterminate_exit_2(tmp_path: Path, missing_file: str) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "missing_raw")
    (healthy_dir / missing_file).unlink()
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"


@pytest.mark.parametrize("bad_payload", ["{truncated", "[]", '"GO"', "123", "null"])
def test_corrupted_or_non_object_json_evaluates_to_indeterminate_exit_2(tmp_path: Path, bad_payload: str) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "corrupt_raw")
    (healthy_dir / "closure_f05_admission_projection.json").write_text(bad_payload, encoding="utf-8")
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"


@pytest.mark.parametrize(
    ("target_file", "mutator"),
    [
        ("closure_f05_admission_projection.json", lambda d: d.__setitem__("all_passed", "true")),
        ("closure_f06_lock_contract.json", lambda d: d.__setitem__("all_passed", 1)),
        ("closure_local_perf.json", lambda d: d.__setitem__("trials_per_variant", True)),
        ("closure_a06_recheck.json", lambda d: d.__setitem__("four_slot_limit_preserved", "yes")),
    ],
)
def test_strict_type_confusion_rejected_as_indeterminate(
    tmp_path: Path, target_file: str, mutator: Any
) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "type_raw")
    mutate_json(healthy_dir, target_file, mutator)
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"


def test_requiring_unexecuted_optimized_route_evaluates_to_indeterminate_exit_2(tmp_path: Path) -> None:
    healthy_dir = build_healthy_control_dir(tmp_path / "opt_raw")
    mutate_json(
        healthy_dir,
        "static_and_tests.json",
        lambda d: d["environment"].__setitem__("eligible_for_real_optimized", False),
    )
    evidence, rc = SUMMARIZE_MOD.evaluate_f05_f06_closure_evidence(healthy_dir, require_optimized_route=True)
    assert rc == GATE_MOD.EXIT_INDETERMINATE == 2
    assert evidence["verdict"]["overall"] == "INDETERMINATE"
    assert "s2.real_optimized_route" in {c["check_id"] for c in evidence["verdict"]["indeterminate_checks"]}


def test_f05_f06_readme_commands_match_implemented_cli_parsers() -> None:
    readme_text = (F05_F06_AUDIT_DIR / "README.md").read_text(encoding="utf-8")
    code_blocks = re.findall(r"```bash\n(.*?)```", readme_text, flags=re.DOTALL)
    assert len(code_blocks) >= 8

    script_specs = [
        ("audit/control-p3-1-stage2-f05-f06", "probe_static_f05_f06.py"),
        ("audit/control-p3-1-stage2", "probe_a01_canonical_and_index.py"),
        ("audit/control-p3-1-stage2", "probe_a02_durability_and_ownership.py"),
        ("audit/control-p3-1-stage2", "probe_a03_generations_and_transitions.py"),
        ("audit/control-p3-1-stage2", "probe_a04_wheel_equivalence.py"),
        ("audit/control-p3-1-stage2", "probe_a05_memory_and_perf.py"),
        ("audit/control-p3-1-stage2", "probe_a06_concurrency_and_leaks.py"),
        ("audit/control-p3-1-stage2-closure", "probe_closure_f01_f04.py"),
        ("audit/control-p3-1-stage2-f05-f06", "probe_f05_admission_and_projection.py"),
        ("audit/control-p3-1-stage2-f05-f06", "probe_f06_lock_contract.py"),
        ("audit/control-p3-1-stage2-f05-f06", "probe_a06_recheck.py"),
        ("audit/control-p3-1-stage2-f05-f06", "probe_local_perf.py"),
        ("audit/control-p3-1-stage2-f05-f06", "summarize.py"),
    ]
    script_modules: dict[str, Any] = {}
    for rel_dir, script_name in script_specs:
        rel_path = f"{rel_dir}/{script_name}"
        full_path = REPO_ROOT / rel_path
        assert full_path.is_file(), f"Missing script: {rel_path}"
        mod = load_module_from(full_path, f"f56_cli_{rel_dir.replace('/', '_')}_{script_name.replace('.', '_')}")
        assert hasattr(mod, "build_parser"), f"{rel_path} missing build_parser()"
        script_modules[rel_path] = mod

    verified_scripts: set[str] = set()
    produced_outputs: set[str] = set()
    for block in code_blocks:
        joined = block.replace("\\\n", " ")
        for raw_line in joined.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "export ", "git ")) or "-m pytest" in line:
                continue
            tokens = shlex.split(line)
            while tokens and "=" in tokens[0] and not tokens[0].startswith("-"):
                tokens = tokens[1:]
            assert tokens and tokens[0].endswith("python")
            script_rel = tokens[1]
            assert script_rel in script_modules, f"Unknown script in F05/F06 README: {script_rel}"
            argv = copy.deepcopy(tokens[2:])
            parsed = script_modules[script_rel].build_parser().parse_args(argv)
            verified_scripts.add(script_rel)
            if hasattr(parsed, "output") and parsed.output is not None:
                produced_outputs.add(Path(parsed.output).name)

    assert verified_scripts == set(script_modules.keys())
    for raw_name in EXPECTED_RAW_FILES:
        assert raw_name in produced_outputs, f"F05/F06 README missing command producing {raw_name}"
    assert "evidence.json" in produced_outputs
