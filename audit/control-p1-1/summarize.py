#!/usr/bin/env python3
"""Aggregate raw audit JSON outputs into docs/qa/independent-control-p1-1/evidence.json.

Derives the overall verdict (GO / NO-GO / INDETERMINATE) and process exit code
(0 / 1 / 2) strictly from recursively type-checked mandatory audit gates rather
than hard-coding GO, and strictly separates host CPU eligibility, execution_info
route selection, developer Optimized records, and completed independent audit runs.

Usage:
    python audit/control-p1-1/summarize.py RAW_DIR OUT_EVIDENCE_JSON
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from audit.verdict_gate import (  # noqa: E402
    EXIT_INDETERMINATE,
    EXPECTED_NSAD_SOURCE_COMMIT,
    EXPECTED_WHEEL_FILES_COUNT,
    EXPECTED_WHEEL_SHA256,
    AuditGateRunner,
    EvidenceFailureError,
    EvidenceSchemaError,
    RawEvidenceStore,
    assert_equal,
    assert_true,
    compare_with_historical_evidence,
    get_path,
    load_strict_json_object,
    require_bool,
    require_dict,
    require_float,
    require_int,
    require_optional_str,
    require_str,
    require_typed_list,
    require_typed_map,
    sha256_path,
    validate_execution_info,
    validate_findings_payload,
    verify_local_wheel_provenance,
)

EXPECTED_SYNTHETIC_SCENARIOS = frozenset(
    {
        "normal",
        "load_switch",
        "unknown_tag_hold",
        "structural_deviation",
        "comm_loss",
        "checkpoint_restart",
        "full_tour",
    }
)
EXPECTED_SUITE_A_KEYS = (
    "A1_delete_then_restore_then_save",
    "A2_delete_then_save_first_then_restore_all",
    "A3_live_view_corruption_matrix_14_cases",
    "A4_scripted_save_across_seek_with_deleted_view",
    "A5_observation_nonsaving_seek_before_repair",
    "A6_observation_directory_at_view_fails_closed",
    "A7_live_catalog_loss_or_corruption_refuses_503",
    "A8_repair_view_eio_enospc_preserves_catalog_and_session",
    "A9_post_catalog_pre_view_eio_enospc_sigkill",
    "A10_cold_boot_catalog_authentication_and_locked_zero_diff",
)
EXPECTED_SUITE_B_KEYS = (
    "B1_bootstrap_3stage_eio_enospc_sigkill_sweep",
    "B2_provisional_floor_monotonicity_min_rev_5",
    "B3_ambiguous_legacy_and_torn_markers_fail_closed_zero_diff",
    "B4_post_complete_missing_rev_zero_checkpoints_stops_missing",
    "B5_contradictory_pending_with_prior_history_stops_corrupted",
)
EXPECTED_CRASH_VARIANTS = ("base", "dev_reorder", "writeback", "torn", "dir_subset")
EXPECTED_R01_KEYS = ("alias_after_real_parent_eio", "swap_idle", "swap_during_play", "swap_during_long_seek")
EXPECTED_R03_MODES = ("real", "alias_same_parent", "alias_other_parent")
EXPECTED_ROOTMOVE_MODES = ("idle", "play", "seek", "seek_scripted")

DEFAULT_OBSERVATIONS = [
    {
        "id": "P11-O1",
        "severity": "Observation",
        "scope": "outside power-loss / cooperative fault model",
        "summary": (
            "稼働中に外部主体が state/checkpoint-list.json を削除した直後、"
            "保存や復元を伴わない POST /api/session/seek または POST /api/session/start を先に実行すると、"
            "Runner._refresh_checkpoints() がビューを再読込するため "
            "GET /api/checkpoints が一時的に空配列を返す。"
            "ただし耐久台帳 state/published-checkpoints.json は無傷であり、"
            "ID 指定の POST /api/checkpoints/{id}/restore（HTTP 200）、次回保存、"
            "または再起動で即座に全件再構築される（docs/api_contract.md の記載どおり）。"
        ),
        "evidence": (
            "d33_a02_closure.independent_adversarial_suite_a_on_real_ext4.A5_observation_nonsaving_seek_before_repair"
        ),
    },
    {
        "id": "P11-O2",
        "severity": "Observation",
        "scope": "outside power-loss / cooperative fault model",
        "summary": (
            "外部主体が state/checkpoint-list.json を削除して同名ディレクトリを作成した場合、"
            "os.replace が IsADirectoryError となるため復元は HTTP 503、"
            "次回起動は STORAGE_IO_ERROR（HTTP 409）でフェイルクローズ停止し、"
            "耐久台帳 state/published-checkpoints.json の既存 ID は一切失われない。"
        ),
        "evidence": (
            "d33_a02_closure.independent_adversarial_suite_a_on_real_ext4.A6_observation_directory_at_view_fails_closed"
        ),
    },
]


def _validate_failure_entry(item: Any, label: str) -> Any:
    if type(item) is str:
        return require_str(item, label)
    return require_dict(item, label, non_empty=True)


def _validate_matrix_stage2_row(item: Any, label: str) -> dict[str, Any]:
    row = require_dict(
        item,
        label,
        required_keys=(
            "scenario",
            "engine",
            "row",
            "valid_index",
            "ratio_hex",
            "retrospective_spans",
            "stage1_ratio",
            "stage2_ratio",
            "realtime_ratio",
            "flagged",
            "stage2_flagged",
            "audit_flagged",
            "stabilized_regime",
            "dominant_sensor",
            "dominant_sign",
            "stage2_evaluations",
            "audit_evaluations",
        ),
    )
    require_str(row["scenario"], f"{label}.scenario")
    require_str(row["engine"], f"{label}.engine")
    require_int(row["row"], f"{label}.row", min_value=0)
    require_int(row["valid_index"], f"{label}.valid_index", min_value=0)
    require_str(row["ratio_hex"], f"{label}.ratio_hex")
    require_int(row["retrospective_spans"], f"{label}.retrospective_spans", min_value=0)
    require_float(row["stage1_ratio"], f"{label}.stage1_ratio")
    require_float(row["stage2_ratio"], f"{label}.stage2_ratio")
    require_float(row["realtime_ratio"], f"{label}.realtime_ratio")
    require_bool(row["flagged"], f"{label}.flagged")
    require_bool(row["stage2_flagged"], f"{label}.stage2_flagged")
    require_bool(row["audit_flagged"], f"{label}.audit_flagged")
    require_int(row["stabilized_regime"], f"{label}.stabilized_regime")
    require_int(row["dominant_sensor"], f"{label}.dominant_sensor")
    require_int(row["dominant_sign"], f"{label}.dominant_sign")
    require_int(row["stage2_evaluations"], f"{label}.stage2_evaluations", min_value=0)
    require_int(row["audit_evaluations"], f"{label}.audit_evaluations", min_value=0)
    return row


def _validate_browser_stage2_row(item: Any, label: str) -> dict[str, Any]:
    row = require_dict(
        item,
        label,
        required_keys=(
            "scenario",
            "row",
            "engine",
            "ratios",
            "judgment",
            "audit",
            "work",
            "diagnosis",
            "diag_headers",
            "diag_cells",
            "incidents",
            "notification_returns",
            "statuses",
            "header",
            "stale",
            "history_panels",
            "wave",
            "transition_tally",
        ),
    )
    require_str(row["scenario"], f"{label}.scenario")
    require_int(row["row"], f"{label}.row", min_value=0)
    require_str(row["engine"], f"{label}.engine")
    require_typed_list(row["ratios"], f"{label}.ratios", lambda v, lbl: require_str(v, lbl, non_empty=False))
    require_str(row["judgment"], f"{label}.judgment")
    require_str(row["audit"], f"{label}.audit")
    require_str(row["work"], f"{label}.work")
    require_str(row["diagnosis"], f"{label}.diagnosis", non_empty=False)
    require_typed_list(row["diag_headers"], f"{label}.diag_headers", require_str)
    require_typed_list(
        row["diag_cells"],
        f"{label}.diag_cells",
        lambda v, lbl: require_typed_list(
            v,
            lbl,
            lambda x, xlbl: require_int(x, xlbl) if type(x) is int else require_str(x, xlbl, non_empty=False),
        ),
    )
    require_typed_list(row["incidents"], f"{label}.incidents", lambda v, lbl: require_str(v, lbl, non_empty=False))
    require_typed_list(
        row["notification_returns"],
        f"{label}.notification_returns",
        lambda v, lbl: require_str(v, lbl, non_empty=False),
    )
    require_typed_list(row["statuses"], f"{label}.statuses", require_str)
    require_str(row["header"], f"{label}.header")
    require_optional_str(row["stale"], f"{label}.stale", non_empty=False)
    require_int(row["history_panels"], f"{label}.history_panels", min_value=0)
    require_typed_list(row["wave"], f"{label}.wave", require_str)
    require_str(row["transition_tally"], f"{label}.transition_tally", non_empty=False)
    return row


def _check_view_case(view_obj: dict[str, Any], key: str, label: str) -> None:
    case = require_dict(
        view_obj.get(key),
        f"{label}.{key}",
        required_keys=("ids", "reader", "next_owner", "checks", "pass"),
    )
    require_typed_list(case["ids"], f"{label}.{key}.ids", require_str, non_empty=True)
    require_dict(case["reader"], f"{label}.{key}.reader", non_empty=True)
    require_dict(case["next_owner"], f"{label}.{key}.next_owner", non_empty=True)
    assert_true(require_bool(case["pass"], f"{label}.{key}.pass"), f"{label}.{key}.pass is False")
    checks = require_typed_map(case["checks"], f"{label}.{key}.checks", require_bool, non_empty=True)
    for ck, cv in checks.items():
        assert_true(cv, f"{label}.{key}.checks.{ck} is False")


def _check_pr_three_case_probe(
    obj: dict[str, Any],
    label: str,
    expected_cases: tuple[str, ...],
    *,
    expected_route: str = "Standard",
) -> None:
    require_dict(obj, label, required_keys=("route", "cases", "all_passed"))
    assert_equal(require_str(obj["route"], f"{label}.route"), expected_route, f"{label}.route")
    assert_true(require_bool(obj["all_passed"], f"{label}.all_passed"), f"{label}.all_passed is False")
    cases = require_dict(obj["cases"], f"{label}.cases", required_keys=expected_cases)
    expected_paths = {"core": expected_route, "phase2": expected_route}
    for ck in expected_cases:
        cdict = require_dict(cases[ck], f"{label}.cases.{ck}", non_empty=True)
        if "pass" not in cdict:
            raise EvidenceSchemaError(f"{label}.cases.{ck}: missing required key 'pass'")
        assert_true(require_bool(cdict["pass"], f"{label}.cases.{ck}.pass"), f"{label}.cases.{ck}.pass is False")
        for pk, pv in cdict.items():
            if pk.endswith("execution_paths"):
                assert_equal(
                    require_dict(pv, f"{label}.cases.{ck}.{pk}"),
                    expected_paths,
                    f"{label}.cases.{ck}.{pk}",
                )


def _check_control_p11_probe_doc(dp: dict[str, Any], label: str, *, expected_route: str) -> dict[str, Any]:
    require_dict(
        dp,
        label,
        required_keys=(
            "requested_route",
            "bootstrap_syscalls",
            "publication_sigkill_and_contender",
            "bootstrap_sigkill_and_contender",
            "pass",
            "seconds",
        ),
    )
    assert_equal(require_str(dp["requested_route"], f"{label}.requested_route"), expected_route, f"{label}.route")
    require_float(dp["seconds"], f"{label}.seconds", min_value=0.0)
    assert_true(require_bool(dp["pass"], f"{label}.pass"), f"{label}.pass is False")

    def _validate_syscall_item(sc: Any, sc_label: str) -> dict[str, Any]:
        sdict = require_dict(
            sc,
            sc_label,
            required_keys=("step", "phase", "fault", "interrupted", "cold", "again", "pass"),
        )
        require_str(sdict["step"], f"{sc_label}.step")
        require_str(sdict["phase"], f"{sc_label}.phase")
        require_str(sdict["fault"], f"{sc_label}.fault")
        require_dict(sdict["interrupted"], f"{sc_label}.interrupted", non_empty=True)
        require_dict(sdict["cold"], f"{sc_label}.cold", non_empty=True)
        require_dict(sdict["again"], f"{sc_label}.again", non_empty=True)
        require_bool(sdict["pass"], f"{sc_label}.pass")
        return sdict

    syscalls = require_typed_list(dp["bootstrap_syscalls"], f"{label}.bootstrap_syscalls", _validate_syscall_item)
    assert_equal(len(syscalls), 50, f"{label}.bootstrap_syscalls count")
    for idx, sdict in enumerate(syscalls):
        assert_true(sdict["pass"], f"{label}.bootstrap_syscalls[{idx}] failed")
    for sec in ("publication_sigkill_and_contender", "bootstrap_sigkill_and_contender"):
        blk = require_dict(dp[sec], f"{label}.{sec}", required_keys=("execution_paths", "checks", "pass"))
        assert_true(require_bool(blk["pass"], f"{label}.{sec}.pass"), f"{label}.{sec}.pass is False")
        paths = require_dict(blk["execution_paths"], f"{label}.{sec}.execution_paths")
        assert_equal(paths, {"core": expected_route, "phase2": expected_route}, f"{label}.{sec}.execution_paths")
        checks = require_typed_map(blk["checks"], f"{label}.{sec}.checks", require_bool, non_empty=True)
        for ck, cv in checks.items():
            assert_true(cv, f"{label}.{sec}.checks.{ck} is False")
    return {"bootstrap_syscalls_passed": 50}


def _check_crashmodel_doc(
    cm: dict[str, Any],
    label: str,
    *,
    expected_unhealthy_total: int,
    expected_total_images: int | None,
    require_pass_flag: bool,
    expected_route: str | None = None,
) -> dict[str, Any]:
    require_dict(
        cm,
        label,
        required_keys=(
            "traced_operations",
            "milestones",
            "developer_variants_images",
            "developer_key_unique_states",
            "strict_key_unique_states_same_images",
            "dedup_merged_distinct_states",
            "variants",
            "base_durable_tree_transitions",
            "unique_states",
            "failures",
            "seconds",
            "pass",
        ),
        optional_keys=("route",),
    )
    if expected_route is not None:
        assert_equal(require_str(cm.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    require_int(cm["traced_operations"], f"{label}.traced_operations", min_value=1)
    require_int(cm["developer_variants_images"], f"{label}.developer_variants_images", min_value=1)
    dev_u = require_int(cm["developer_key_unique_states"], f"{label}.developer_key_unique_states", min_value=1)
    strict_u = require_int(
        cm["strict_key_unique_states_same_images"], f"{label}.strict_key_unique_states_same_images", min_value=1
    )
    dedup = require_bool(cm["dedup_merged_distinct_states"], f"{label}.dedup_merged_distinct_states")
    require_float(cm["seconds"], f"{label}.seconds", min_value=0.0)
    pflag = require_bool(cm["pass"], f"{label}.pass")
    require_typed_list(cm["milestones"], f"{label}.milestones", lambda v, lbl: require_dict(v, lbl, non_empty=True))
    require_typed_list(
        cm["base_durable_tree_transitions"],
        f"{label}.base_durable_tree_transitions",
        lambda v, lbl: require_dict(v, lbl, non_empty=True),
    )
    require_typed_list(
        cm["unique_states"], f"{label}.unique_states", lambda v, lbl: require_dict(v, lbl, non_empty=True)
    )
    failures = require_typed_list(cm["failures"], f"{label}.failures", _validate_failure_entry)
    variants = require_dict(cm["variants"], f"{label}.variants", required_keys=EXPECTED_CRASH_VARIANTS)

    total_images = 0
    unhealthy_total = 0
    variant_failures = 0
    for k in EXPECTED_CRASH_VARIANTS:
        vd = require_dict(
            variants[k],
            f"{label}.variants.{k}",
            required_keys=("images", "unique", "unhealthy_uncommitted", "failures"),
        )
        total_images += require_int(vd["images"], f"{label}.{k}.images", min_value=1)
        require_int(vd["unique"], f"{label}.{k}.unique", min_value=0)
        unhealthy_total += require_int(vd["unhealthy_uncommitted"], f"{label}.{k}.unhealthy", min_value=0)
        variant_failures += require_int(vd["failures"], f"{label}.{k}.failures", min_value=0)

    if require_pass_flag:
        assert_true(pflag, f"{label}.pass is False")
        assert_equal(dedup, False, f"{label}.dedup_merged_distinct_states")
        assert_equal(dev_u, strict_u, f"{label} developer vs strict unique state count")
    if expected_total_images is not None:
        assert_equal(total_images, expected_total_images, f"{label}.total_images")
    assert_equal(unhealthy_total, expected_unhealthy_total, f"{label}.unhealthy_uncommitted_total")
    assert_equal(variant_failures, 0, f"{label}.variant_failures")
    assert_equal(len(failures), 0, f"{label}.failures count")
    return {"total_images": total_images, "unhealthy_uncommitted_total": unhealthy_total}


def _check_r01_doc(r01: dict[str, Any], label: str, *, expected_route: str | None = None) -> dict[str, Any]:
    require_dict(r01, label, required_keys=("summary", "results"), optional_keys=("route",))
    if expected_route is not None:
        assert_equal(require_str(r01.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    s = require_dict(r01["summary"], f"{label}.summary", required_keys=("cases", "passed"))
    assert_equal(require_int(s["cases"], f"{label}.cases"), 4, f"{label}.summary.cases")
    assert_equal(require_int(s["passed"], f"{label}.passed"), 4, f"{label}.summary.passed")
    results = require_dict(r01["results"], f"{label}.results", required_keys=EXPECTED_R01_KEYS)
    for ck in EXPECTED_R01_KEYS:
        cdict = require_dict(results[ck], f"{label}.results.{ck}", required_keys=("evidence", "checks", "pass"))
        require_dict(cdict["evidence"], f"{label}.results.{ck}.evidence", non_empty=True)
        checks = require_typed_map(cdict["checks"], f"{label}.results.{ck}.checks", require_bool, non_empty=True)
        assert_true(require_bool(cdict["pass"], f"{label}.results.{ck}.pass"), f"{label}.results.{ck} failed")
        for chk_k, chk_v in checks.items():
            assert_true(chk_v, f"{label}.results.{ck}.checks.{chk_k} is False")
    return {"passed": 4}


def _check_r02_doc(r02: dict[str, Any], label: str, *, expected_route: str | None = None) -> dict[str, Any]:
    require_dict(r02, label, required_keys=("summary", "results"), optional_keys=("route",))
    if expected_route is not None:
        assert_equal(require_str(r02.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    s = require_dict(r02["summary"], f"{label}.summary", required_keys=("boundaries", "passed"))
    assert_equal(require_int(s["boundaries"], f"{label}.boundaries"), 10, f"{label}.summary.boundaries")
    assert_equal(require_int(s["passed"], f"{label}.passed"), 10, f"{label}.summary.passed")

    def _validate_r02_item(item: Any, item_label: str) -> dict[str, Any]:
        idict = require_dict(
            item,
            item_label,
            required_keys=(
                "boundary",
                "then",
                "id1",
                "id2",
                "at_boundary",
                "save_response",
                "after_owner_gone",
                "next_owner",
                "judgement",
            ),
            optional_keys=("owner_after_eio", "owner_restore_id2_http", "owner_saved_log", "contender_after_eio"),
        )
        for sk in ("boundary", "then", "id1", "id2"):
            require_str(idict[sk], f"{item_label}.{sk}")
        for dk in ("at_boundary", "save_response", "after_owner_gone", "next_owner"):
            require_dict(idict[dk], f"{item_label}.{dk}", non_empty=True)
        jd = require_dict(
            idict["judgement"],
            f"{item_label}.judgement",
            required_keys=("checks", "pass", "next_owner_publishes_id2", "next_owner_restore_id2_http"),
        )
        require_bool(jd["pass"], f"{item_label}.judgement.pass")
        require_bool(jd["next_owner_publishes_id2"], f"{item_label}.judgement.next_owner_publishes_id2")
        require_int(jd["next_owner_restore_id2_http"], f"{item_label}.judgement.next_owner_restore_id2_http")
        require_typed_map(jd["checks"], f"{item_label}.judgement.checks", require_bool, non_empty=True)
        return idict

    results = require_typed_list(r02["results"], f"{label}.results", _validate_r02_item)
    assert_equal(len(results), 10, f"{label}.results count")
    for idx, idict in enumerate(results):
        jd = idict["judgement"]
        assert_true(jd["pass"], f"{label}.results[{idx}] failed")
        for ck, cv in jd["checks"].items():
            assert_true(cv, f"{label}[{idx}].checks.{ck} is False")
    return {"passed": 10}


def _check_r03_doc(r03: dict[str, Any], label: str, *, expected_route: str | None = None) -> dict[str, Any]:
    require_dict(
        r03,
        label,
        required_keys=("pass", "checks", "same_as_real_path", "results"),
        optional_keys=("route",),
    )
    if expected_route is not None:
        assert_equal(require_str(r03.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    assert_true(require_bool(r03["pass"], f"{label}.pass"), f"{label}.pass is False")
    same = require_typed_map(
        r03["same_as_real_path"],
        f"{label}.same_as_real_path",
        require_bool,
        exact_keys=EXPECTED_R03_MODES,
    )
    for m in EXPECTED_R03_MODES:
        assert_true(same[m], f"{label}.same_as_real_path.{m} is False")
    checks = require_dict(r03["checks"], f"{label}.checks", required_keys=EXPECTED_R03_MODES)
    results = require_dict(r03["results"], f"{label}.results", required_keys=EXPECTED_R03_MODES)
    for m in EXPECTED_R03_MODES:
        mc = require_typed_map(checks[m], f"{label}.checks.{m}", require_bool, non_empty=True)
        for ck, cv in mc.items():
            assert_true(cv, f"{label}.checks.{m}.{ck} is False")
        require_dict(results[m], f"{label}.results.{m}", non_empty=True)
    return {"modes_verified": 3}


def _check_rootmove_doc(rm: dict[str, Any], label: str, *, expected_route: str | None = None) -> dict[str, Any]:
    require_dict(rm, label, required_keys=EXPECTED_ROOTMOVE_MODES, optional_keys=("route",))
    if expected_route is not None:
        assert_equal(require_str(rm.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    for m in EXPECTED_ROOTMOVE_MODES:
        md = require_dict(
            rm[m],
            f"{label}.{m}",
            required_keys=(
                "mode",
                "status_after",
                "save_attempt",
                "configured_path_recreated",
                "configured_path_tree",
                "writes_after_move",
                "writes_to_configured_path_after_move",
                "new_storage_catalog",
                "moved_tree_changed_after_move",
                "control_tail",
                "pass",
            ),
            optional_keys=("save_after_move", "seek_response"),
        )
        assert_equal(require_str(md["mode"], f"{label}.{m}.mode"), m, f"{label}.{m}.mode")
        require_dict(md["status_after"], f"{label}.{m}.status_after", non_empty=True)
        require_int(md["save_attempt"], f"{label}.{m}.save_attempt")
        assert_true(require_bool(md["pass"], f"{label}.{m}.pass"), f"{label}.{m}.pass is False")
        assert_equal(
            require_bool(md["configured_path_recreated"], f"{label}.{m}.configured_path_recreated"),
            False,
            f"{label}.{m}.configured_path_recreated",
        )
        require_typed_list(md["configured_path_tree"], f"{label}.{m}.configured_path_tree", require_str)
        require_typed_list(md["writes_after_move"], f"{label}.{m}.writes_after_move", require_str)
        writes_cfg = require_typed_list(
            md["writes_to_configured_path_after_move"],
            f"{label}.{m}.writes_after_move_cfg",
            require_str,
        )
        assert_equal(len(writes_cfg), 0, f"{label}.{m}.writes_to_configured_path_after_move")
        require_typed_list(md["moved_tree_changed_after_move"], f"{label}.{m}.moved_changed", require_str)
        require_typed_list(
            md["control_tail"], f"{label}.{m}.control_tail", lambda v, lbl: require_dict(v, lbl, non_empty=True)
        )
    return {"modes_passed": 4}


def _check_cp1_fault_doc(df: dict[str, Any], label: str, *, expected_route: str | None = None) -> dict[str, Any]:
    require_dict(
        df,
        label,
        required_keys=(
            "suite",
            "backing_filesystem",
            "elapsed_seconds",
            "all_passed",
            "volatile_power_loss_simulation",
            "real_kernel_tmpfs_enospc",
            "boundary_fault_cases",
        ),
        optional_keys=("route",),
    )
    if expected_route is not None:
        assert_equal(require_str(df.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    require_str(df["suite"], f"{label}.suite")
    require_float(df["elapsed_seconds"], f"{label}.elapsed_seconds", min_value=0.0)
    bfs = require_str(df["backing_filesystem"], f"{label}.backing_filesystem")
    assert_true("ext4" in bfs, f"{label}.backing_filesystem must be ext4, got {bfs!r}")
    assert_true(require_bool(df["all_passed"], f"{label}.all_passed"), f"{label}.all_passed is False")

    def _validate_fault_case(c: Any, c_label: str) -> dict[str, Any]:
        cd = require_dict(c, c_label, required_keys=("case", "passed"))
        require_str(cd["case"], f"{c_label}.case")
        require_bool(cd["passed"], f"{c_label}.passed")
        return cd

    cases = require_typed_list(df["boundary_fault_cases"], f"{label}.boundary_fault_cases", _validate_fault_case)
    assert_equal(len(cases), 15, f"{label}.boundary_fault_cases count")
    for idx, cd in enumerate(cases):
        assert_true(cd["passed"], f"{label} boundary case {cd['case']} ({idx}) failed")
    tmpfs = require_dict(
        df["real_kernel_tmpfs_enospc"],
        f"{label}.real_kernel_tmpfs_enospc",
        required_keys=("supported", "ok", "first_checkpoint", "enospc_status"),
    )
    require_str(tmpfs["first_checkpoint"], f"{label}.tmpfs.first_checkpoint")
    assert_true(require_bool(tmpfs["supported"], f"{label}.tmpfs.supported"), "tmpfs ENOSPC not supported")
    assert_true(require_bool(tmpfs["ok"], f"{label}.tmpfs.ok"), "tmpfs ENOSPC failed")
    assert_equal(require_int(tmpfs["enospc_status"], f"{label}.tmpfs.enospc_status"), 503, "tmpfs status")
    vps = require_dict(
        df["volatile_power_loss_simulation"],
        f"{label}.volatile_power_loss_simulation",
        required_keys=(
            "total_persistence_syscalls_traced",
            "crash_images_evaluated",
            "crash_images_booted_and_verified",
            "post_crash_checkpoint_restores_verified",
            "committed_milestones_verified",
        ),
    )
    for vk in vps:
        require_int(vps[vk], f"{label}.vps.{vk}", min_value=0)
    assert_equal(vps["crash_images_evaluated"], 644, f"{label}.vps.crash_images_evaluated")
    assert_equal(vps["committed_milestones_verified"], 3, f"{label}.vps.committed_milestones_verified")
    return {"boundary_cases": "15/15", "enospc_status": 503}


def _check_cp1_conc_doc(dc: dict[str, Any], label: str, *, expected_route: str | None = None) -> dict[str, Any]:
    require_dict(
        dc,
        label,
        required_keys=("suite", "backing_filesystem", "elapsed_seconds", "all_passed", "concurrency_cases"),
        optional_keys=("route",),
    )
    if expected_route is not None:
        assert_equal(require_str(dc.get("route"), f"{label}.route"), expected_route, f"{label}.route")
    require_str(dc["suite"], f"{label}.suite")
    require_float(dc["elapsed_seconds"], f"{label}.elapsed_seconds", min_value=0.0)
    bfs = require_str(dc["backing_filesystem"], f"{label}.backing_filesystem")
    assert_true("ext4" in bfs, f"{label}.backing_filesystem must be ext4, got {bfs!r}")
    assert_true(require_bool(dc["all_passed"], f"{label}.all_passed"), f"{label}.all_passed is False")

    def _validate_conc_case(c: Any, c_label: str) -> dict[str, Any]:
        cd = require_dict(c, c_label, required_keys=("case", "passed"))
        require_str(cd["case"], f"{c_label}.case")
        require_bool(cd["passed"], f"{c_label}.passed")
        return cd

    cases = require_typed_list(dc["concurrency_cases"], f"{label}.concurrency_cases", _validate_conc_case)
    assert_equal(len(cases), 7, f"{label}.concurrency_cases count")
    for idx, cd in enumerate(cases):
        assert_true(cd["passed"], f"{label} case {cd['case']} ({idx}) failed")
    return {"concurrency_cases": "7/7"}


def _check_state_scan_doc(ss: dict[str, Any], label: str, *, expected_route: str) -> dict[str, Any]:
    require_dict(ss, label, required_keys=("routes", "counts", "failures", "seconds"))
    require_float(ss["seconds"], f"{label}.seconds", min_value=0.0)
    routes = require_dict(ss["routes"], f"{label}.routes")
    counts = require_typed_map(
        ss["counts"],
        f"{label}.counts",
        lambda v, lbl: require_int(v, lbl, min_value=0),
        exact_keys=(
            "transitions",
            "manual_restored",
            "scripted_restored",
            "scripted_sparse_rev_restored",
            "auto_verified",
            "negative_mutations_refused",
            "healthy_revision_restarts_verified",
            "revision_fail_closed_verified",
        ),
    )
    failures = require_typed_list(ss["failures"], f"{label}.failures", _validate_failure_entry)
    assert_equal(routes, {"core": expected_route, "phase2": expected_route}, f"{label}.routes")
    assert_equal(counts["transitions"], 130, f"{label}.counts.transitions")
    assert_equal(counts["negative_mutations_refused"], 6, f"{label}.counts.negative_mutations_refused")
    assert_equal(counts["revision_fail_closed_verified"], 4, f"{label}.counts.revision_fail_closed_verified")
    assert_equal(len(failures), 0, f"{label}.failures count")
    return {"transitions": counts["transitions"], "failures": len(failures)}


def _check_matrix_doc(mx: dict[str, Any], label: str, *, expected_route: str) -> dict[str, Any]:
    require_dict(mx, label, required_keys=("route", "scenarios", "stage2"))
    assert_equal(require_str(mx["route"], f"{label}.route"), expected_route, f"{label}.route")
    scenarios = require_dict(mx["scenarios"], f"{label}.scenarios", required_keys=EXPECTED_SYNTHETIC_SCENARIOS)
    cand_total = 0
    base_total = 0
    mismatches_total = 0
    for sname in sorted(EXPECTED_SYNTHETIC_SCENARIOS):
        sd = require_dict(
            scenarios[sname],
            f"{label}.scenarios.{sname}",
            required_keys=("baseline", "candidate", "m02_only_differences"),
        )
        require_dict(sd["m02_only_differences"], f"{label}.{sname}.m02_only_differences")
        for side in ("baseline", "candidate"):
            side_d = require_dict(
                sd[side],
                f"{label}.scenarios.{sname}.{side}",
                required_keys=(
                    "rows",
                    "checks",
                    "mismatches",
                    "first_mismatch",
                    "observations",
                    "incidents",
                    "B_C_count_evidence",
                    "observations_sha256",
                ),
            )
            require_int(side_d["rows"], f"{label}.{sname}.{side}.rows", min_value=1)
            require_str(side_d["observations_sha256"], f"{label}.{sname}.{side}.observations_sha256")
            require_dict(side_d["first_mismatch"], f"{label}.{sname}.{side}.first_mismatch")
            require_dict(side_d["observations"], f"{label}.{sname}.{side}.observations", non_empty=True)
            require_dict(side_d["incidents"], f"{label}.{sname}.{side}.incidents")
            require_dict(side_d["B_C_count_evidence"], f"{label}.{sname}.{side}.B_C_count_evidence", non_empty=True)
            checks_d = require_typed_map(
                side_d["checks"],
                f"{label}.{sname}.{side}.checks",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                non_empty=True,
            )
            side_checks = sum(checks_d.values())
            if side == "candidate":
                cand_total += side_checks
            else:
                base_total += side_checks
            mm = require_typed_map(
                side_d["mismatches"],
                f"{label}.{sname}.{side}.mismatches",
                lambda v, lbl: require_int(v, lbl, min_value=0),
            )
            mismatches_total += sum(mm.values())
    stage2 = require_typed_list(mx["stage2"], f"{label}.stage2", _validate_matrix_stage2_row, non_empty=True)
    assert_equal(cand_total, 92445, f"{label} candidate comparisons_total")
    assert_equal(base_total, 92445, f"{label} baseline comparisons_total")
    assert_equal(mismatches_total, 0, f"{label} mismatches_total")
    assert_equal(len(stage2), 6, f"{label} stage2 rows")
    return {"comparisons_total": cand_total, "mismatches": mismatches_total}


def _check_browser_doc(br: dict[str, Any], label: str, *, expected_route: str) -> dict[str, Any]:
    require_dict(br, label, required_keys=("browser", "route", "stage2", "scenarios", "errors"))
    assert_equal(require_str(br["route"], f"{label}.route"), expected_route, f"{label}.route")
    bver = require_str(br["browser"], f"{label}.browser")
    scenarios = require_dict(br["scenarios"], f"{label}.scenarios", required_keys=EXPECTED_SYNTHETIC_SCENARIOS)
    for sname in sorted(EXPECTED_SYNTHETIC_SCENARIOS):
        sd = require_dict(scenarios[sname], f"{label}.scenarios.{sname}", non_empty=True)
        if "rows" not in sd or "websocket_matches_rest" not in sd:
            raise EvidenceSchemaError(f"{label}.scenarios.{sname}: missing 'rows' or 'websocket_matches_rest'")
        require_int(sd["rows"], f"{label}.{sname}.rows", min_value=1)
        assert_true(
            require_bool(sd["websocket_matches_rest"], f"{label}.{sname}.websocket_matches_rest"),
            f"{label}.{sname}.websocket_matches_rest is False",
        )
    errors = require_typed_list(br["errors"], f"{label}.errors", require_str)
    stage2 = require_typed_list(br["stage2"], f"{label}.stage2", _validate_browser_stage2_row, non_empty=True)
    assert_equal(len(errors), 0, f"{label}.errors count")
    assert_equal(len(stage2), 6, f"{label}.stage2 rows")
    return {"browser": bver, "scenarios_passed": 7}


def _validate_d3_host_routes_doc(d3: dict[str, Any], label: str) -> dict[str, Any]:
    require_dict(
        d3,
        label,
        required_keys=(
            "host_cpu_model",
            "platform",
            "requested_Optimized_result",
            "developer_submitted_epyc_optimized_record_consistency",
        ),
    )
    require_str(d3["host_cpu_model"], f"{label}.host_cpu_model")
    require_str(d3["platform"], f"{label}.platform")
    req_opt = require_dict(
        d3["requested_Optimized_result"],
        f"{label}.requested_Optimized_result",
        required_keys=(
            "core_execution_info",
            "phase2_execution_info",
            "genuine_optimized_eligible",
            "qa_verdict_for_optimized_on_this_host",
        ),
        optional_keys=("route_selected_without_fallback", "independent_optimized_audit_completed"),
    )
    core_info = validate_execution_info(req_opt["core_execution_info"], f"{label}.core_execution_info")
    p2_info = validate_execution_info(req_opt["phase2_execution_info"], f"{label}.phase2_execution_info")
    c_path = core_info["path"]
    p_path = p2_info["path"]
    eligible = require_bool(req_opt["genuine_optimized_eligible"], f"{label}.genuine_optimized_eligible")
    qa_v = require_str(req_opt["qa_verdict_for_optimized_on_this_host"], f"{label}.qa_verdict")
    if "route_selected_without_fallback" in req_opt:
        sel_flag = require_bool(req_opt["route_selected_without_fallback"], f"{label}.route_selected_without_fallback")
        assert_equal(sel_flag, eligible, f"{label}.route_selected_without_fallback")
    if "independent_optimized_audit_completed" in req_opt:
        require_bool(
            req_opt["independent_optimized_audit_completed"], f"{label}.independent_optimized_audit_completed"
        )
    if eligible:
        assert_equal(c_path, "Optimized", f"{label}.core_execution_info.path when eligible=True")
        assert_equal(p_path, "Optimized", f"{label}.phase2_execution_info.path when eligible=True")
    else:
        assert_equal(c_path, "Standard", f"{label}.core_execution_info.path when eligible=False")
        assert_equal(p_path, "Standard", f"{label}.phase2_execution_info.path when eligible=False")
        assert_true(
            "NOT_EXECUTED" in qa_v or "FALLBACK_NOT_COUNTED" in qa_v,
            f"Ineligible host must not claim Optimized pass, got {qa_v!r}",
        )
    dev_rec = require_dict(
        d3["developer_submitted_epyc_optimized_record_consistency"],
        f"{label}.developer_submitted_epyc_optimized_record_consistency",
        required_keys=("submitted_optimized_keys", "submitted_optimized_summary", "submitted_standard_summary"),
    )
    require_typed_list(dev_rec["submitted_optimized_keys"], f"{label}.submitted_optimized_keys", require_str)
    require_dict(dev_rec["submitted_optimized_summary"], f"{label}.submitted_optimized_summary")
    require_dict(dev_rec["submitted_standard_summary"], f"{label}.submitted_standard_summary")
    return {
        "host_cpu_eligible": eligible,
        "selected_execution_paths": {"core": c_path, "phase2": p_path},
        "route_selection_verified_without_fallback": eligible and c_path == "Optimized" and p_path == "Optimized",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path, help="Directory containing Control-P1.1 Standard raw JSON outputs")
    parser.add_argument("out_evidence_json", type=Path, help="Destination path for aggregated evidence.json")
    parser.add_argument(
        "--require-route",
        action="append",
        choices=("Standard", "Optimized"),
        default=None,
        help="Require independent execution of the specified route(s) (default: Standard)",
    )
    parser.add_argument(
        "--optimized-raw-dir",
        type=Path,
        default=None,
        help="Optional directory containing complete independent real-Optimized mandatory probe outputs",
    )
    parser.add_argument(
        "--require-static-tests",
        action="store_true",
        help="Require ext4-static-and-tests.json in raw_dir (otherwise recorded as unexecuted_scoped)",
    )
    parser.add_argument(
        "--dev-opt-dir",
        type=Path,
        default=REPO / "docs/qa/control-p1-1/raw",
        help="Directory containing developer-submitted Optimized probe records for consistency checking",
    )
    parser.add_argument("--pin-file", type=Path, default=None, help="Override path to deploy/nsad_pin.json")
    parser.add_argument("--vendor-wheel", type=Path, default=None, help="Override path to pinned NSAD wheel")
    parser.add_argument(
        "--findings-json",
        type=Path,
        default=None,
        help="Optional JSON file providing findings {critical, major, minor, observations}",
    )
    parser.add_argument(
        "--compare-existing",
        type=Path,
        default=None,
        help="Optional path to an unmodified historical evidence.json for non-destructive verdict comparison",
    )
    return parser


def evaluate_p11(
    raw_dir: Path,
    *,
    required_routes: set[str],
    optimized_raw_dir: Path | None = None,
    require_static_tests: bool = False,
    dev_opt_dir: Path = REPO / "docs/qa/control-p1-1/raw",
    pin_file: Path | None = None,
    vendor_wheel: Path | None = None,
    findings_override: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[dict[str, Any], int]:
    store = RawEvidenceStore(raw_dir)
    gate = AuditGateRunner()
    summary_cache: dict[str, Any] = {}

    # 1. Wheel provenance (live pin + vendor wheel + 84 installed files)
    def check_wheel() -> dict[str, Any]:
        prov = verify_local_wheel_provenance(
            REPO,
            pin_path=pin_file,
            vendor_wheel_path=vendor_wheel,
        )
        summary_cache["wheel"] = prov
        return prov

    gate.run_required("p11.wheel_provenance", "固定 NSAD wheel SHA-256 とインストール済 84 ファイルの照合", check_wheel)

    # 2. D33-A02 baseline reproduction (6bd3a3f)
    def check_view_before() -> dict[str, Any]:
        vb = store.load("ext4-view-before-6bd3a3f.json")
        require_dict(
            vb,
            "view_before",
            required_keys=("V1_view_removed_offline", "V2_catalog_removed_offline", "V3_view_removed_while_owner_runs"),
        )
        _check_view_case(vb, "V1_view_removed_offline", "view_before")
        _check_view_case(vb, "V2_catalog_removed_offline", "view_before")
        v3 = require_dict(
            vb["V3_view_removed_while_owner_runs"],
            "view_before.V3",
            required_keys=("ids", "observation", "saves_survive_restart"),
        )
        require_typed_list(v3["ids"], "view_before.V3.ids", require_str, non_empty=True)
        require_bool(v3["saves_survive_restart"], "view_before.V3.saves_survive_restart")
        obs = require_dict(
            v3["observation"],
            "view_before.V3.observation",
            required_keys=(
                "restore_old_http",
                "new_save_http",
                "lists_after_new_save",
                "catalog_after_new_save",
                "view_after_new_save",
                "after_restart",
                "after_restart_restore",
            ),
        )
        old_http = require_int(obs["restore_old_http"], "view_before.V3.restore_old_http")
        require_int(obs["new_save_http"], "view_before.V3.new_save_http")
        require_dict(obs["lists_after_new_save"], "view_before.V3.lists_after_new_save", non_empty=True)
        cat = require_typed_list(obs["catalog_after_new_save"], "view_before.V3.catalog_after_new_save", require_str)
        vw = require_typed_list(obs["view_after_new_save"], "view_before.V3.view_after_new_save", require_str)
        require_dict(obs["after_restart"], "view_before.V3.after_restart", non_empty=True)
        require_typed_list(obs["after_restart_restore"], "view_before.V3.after_restart_restore", require_int)
        assert_equal(old_http, 400, "view_before.V3.restore_old_http (baseline reproduction)")
        assert_equal(len(cat), 1, "view_before.V3.catalog_after_new_save count")
        assert_equal(len(vw), 1, "view_before.V3.view_after_new_save count")
        summary_cache["view_before"] = vb
        return {"V3_restore_old_http": old_http, "V3_catalog_count": len(cat)}

    gate.run_required(
        "p11.d33_a02_baseline_repro", "D33-A02 修正前基準版（6bd3a3f）での不具合再現確認", check_view_before
    )

    # 3. D33-A02 candidate closure (de811a4)
    def check_view_after() -> dict[str, Any]:
        va = store.load("ext4-view-after-de811a4.json")
        require_dict(
            va,
            "view_after",
            required_keys=("V1_view_removed_offline", "V2_catalog_removed_offline", "V3_view_removed_while_owner_runs"),
        )
        _check_view_case(va, "V1_view_removed_offline", "view_after")
        _check_view_case(va, "V2_catalog_removed_offline", "view_after")
        v3 = require_dict(
            va["V3_view_removed_while_owner_runs"],
            "view_after.V3",
            required_keys=("ids", "observation", "saves_survive_restart"),
        )
        require_typed_list(v3["ids"], "view_after.V3.ids", require_str, non_empty=True)
        assert_true(
            require_bool(v3["saves_survive_restart"], "view_after.V3.saves_survive_restart"),
            "view_after.V3.saves_survive_restart is False",
        )
        obs = require_dict(
            v3["observation"],
            "view_after.V3.observation",
            required_keys=(
                "restore_old_http",
                "new_save_http",
                "lists_after_new_save",
                "catalog_after_new_save",
                "view_after_new_save",
                "after_restart",
                "after_restart_restore",
            ),
        )
        old_http = require_int(obs["restore_old_http"], "view_after.V3.restore_old_http")
        new_http = require_int(obs["new_save_http"], "view_after.V3.new_save_http")
        require_dict(obs["lists_after_new_save"], "view_after.V3.lists_after_new_save", non_empty=True)
        cat = require_typed_list(
            obs["catalog_after_new_save"], "view_after.V3.catalog_after_new_save", require_str, non_empty=True
        )
        vw = require_typed_list(
            obs["view_after_new_save"], "view_after.V3.view_after_new_save", require_str, non_empty=True
        )
        require_dict(obs["after_restart"], "view_after.V3.after_restart", non_empty=True)
        require_typed_list(obs["after_restart_restore"], "view_after.V3.after_restart_restore", require_int)
        assert_equal(old_http, 200, "view_after.V3.restore_old_http")
        assert_equal(new_http, 200, "view_after.V3.new_save_http")
        assert_equal(len(cat), 3, "view_after.V3.catalog_after_new_save count")
        assert_equal(cat, vw, "view_after.V3.catalog_equals_view")
        summary_cache["view_after"] = va
        return {"V3_restore_old_http": old_http, "V3_catalog_count": len(cat)}

    gate.run_required("p11.d33_a02_candidate_view", "D33-A02 候補版（de811a4）での公開ビュー修復確認", check_view_after)

    # 4. D33-A02 independent Suite A (A1..A10)
    def check_suite_a(target_store: RawEvidenceStore = store, route_name: str = "Standard") -> dict[str, Any]:
        indep = target_store.load(f"ext4-independent-p11-{route_name}.json")
        require_dict(
            indep,
            "indep",
            required_keys=(
                "probe",
                "filesystem_type",
                "baseline_worktree",
                "suite_a_d33_a02",
                "suite_b_d33_a03",
                "suite_c_cross_version_6bd3a3f_to_de811a4",
                "seconds",
                "pass",
            ),
            optional_keys=("route",),
        )
        if route_name != "Standard":
            assert_equal(require_str(indep.get("route"), "indep.route"), route_name, "indep.route")
        require_str(indep["probe"], "indep.probe")
        require_str(indep["baseline_worktree"], "indep.baseline_worktree")
        require_float(indep["seconds"], "indep.seconds", min_value=0.0)
        assert_equal(require_str(indep["filesystem_type"], "indep.filesystem_type"), "ext4", "indep.filesystem_type")
        assert_true(require_bool(indep["pass"], "indep.pass"), "indep.pass is False")
        suite_a = require_dict(indep["suite_a_d33_a02"], "indep.suite_a_d33_a02", required_keys=EXPECTED_SUITE_A_KEYS)
        for key in EXPECTED_SUITE_A_KEYS:
            item = require_dict(suite_a[key], f"suite_a.{key}", non_empty=True)
            if "pass" not in item:
                raise EvidenceSchemaError(f"suite_a.{key}: missing required key 'pass'")
            assert_true(require_bool(item["pass"], f"suite_a.{key}.pass"), f"suite_a.{key}.pass is False")
        a1 = require_dict(
            suite_a["A1_delete_then_restore_then_save"],
            "suite_a.A1",
            required_keys=("pass", "restore_a_status", "save_c_status", "catalog_equals_view_equals_ui", "count"),
        )
        require_int(a1["restore_a_status"], "suite_a.A1.restore_a_status")
        require_int(a1["save_c_status"], "suite_a.A1.save_c_status")
        require_int(a1["count"], "suite_a.A1.count", min_value=1)
        assert_true(
            require_bool(a1["catalog_equals_view_equals_ui"], "suite_a.A1.catalog_equals_view_equals_ui"),
            "suite_a.A1.catalog_equals_view_equals_ui is False",
        )
        a3 = require_dict(
            suite_a["A3_live_view_corruption_matrix_14_cases"],
            "suite_a.A3",
            required_keys=("pass", "cases", "variants"),
        )
        require_typed_list(a3["variants"], "suite_a.A3.variants", require_str, non_empty=True)
        assert_equal(require_int(a3["cases"], "suite_a.A3.cases"), 14, "suite_a.A3.cases")
        a6 = require_dict(
            suite_a["A6_observation_directory_at_view_fails_closed"],
            "suite_a.A6",
            required_keys=("pass", "restore_status", "reboot_status", "catalog_preserved"),
        )
        require_int(a6["restore_status"], "suite_a.A6.restore_status")
        require_str(a6["reboot_status"], "suite_a.A6.reboot_status")
        assert_true(
            require_bool(a6["catalog_preserved"], "suite_a.A6.catalog_preserved"),
            "suite_a.A6.catalog_preserved is False",
        )
        if route_name == "Standard":
            summary_cache["indep_p11"] = indep
        return {"cases_passed": len(EXPECTED_SUITE_A_KEYS)}

    gate.run_required(
        "p11.d33_a02_independent_suite_a", "D33-A02／I-16 実 ext4 独立敵対的 Suite A（A1〜A10）", check_suite_a
    )

    # 5. D33-A03 baseline crash model (6bd3a3f)
    def check_cm_before() -> dict[str, Any]:
        cmb = store.load("ext4-crashmodel-before-6bd3a3f-Standard.json")
        res = _check_crashmodel_doc(
            cmb,
            "cm_before",
            expected_unhealthy_total=5,
            expected_total_images=None,
            require_pass_flag=False,
        )
        summary_cache["cm_before"] = cmb
        return {"unhealthy_uncommitted_total": res["unhealthy_uncommitted_total"]}

    gate.run_required(
        "p11.d33_a03_baseline_repro", "D33-A03 修正前基準版（6bd3a3f）での 5 像停止再現確認", check_cm_before
    )

    # 6. D33-A03 candidate crash model (de811a4)
    def check_cm_after() -> dict[str, Any]:
        cma = store.load("ext4-crashmodel-after-de811a4-Standard.json")
        try:
            res = _check_crashmodel_doc(
                cma,
                "cm_after",
                expected_unhealthy_total=0,
                expected_total_images=1653,
                require_pass_flag=True,
            )
        except EvidenceFailureError:
            summary_cache["cm_after"] = cma
            raise
        summary_cache["cm_after"] = cma
        return res

    gate.run_required(
        "p11.d33_a03_candidate_crashmodel",
        "D33-A03／I-17 候補版（de811a4）揮発電源断モデル 1,653 像・違反 0",
        check_cm_after,
    )

    # 7. D33-A03 independent Suite B (B1..B5)
    def check_suite_b(target_store: RawEvidenceStore = store, route_name: str = "Standard") -> dict[str, Any]:
        indep = target_store.load(f"ext4-independent-p11-{route_name}.json")
        suite_b = require_dict(
            indep.get("suite_b_d33_a03"),
            "indep.suite_b_d33_a03",
            required_keys=EXPECTED_SUITE_B_KEYS,
        )
        for key in EXPECTED_SUITE_B_KEYS:
            item = require_dict(suite_b[key], f"suite_b.{key}", non_empty=True)
            if "pass" not in item:
                raise EvidenceSchemaError(f"suite_b.{key}: missing required key 'pass'")
            assert_true(require_bool(item["pass"], f"suite_b.{key}.pass"), f"suite_b.{key}.pass is False")
        b1 = require_dict(
            suite_b["B1_bootstrap_3stage_eio_enospc_sigkill_sweep"], "suite_b.B1", required_keys=("pass", "cases")
        )
        assert_equal(require_int(b1["cases"], "suite_b.B1.cases"), 18, "suite_b.B1.cases")
        b2 = require_dict(
            suite_b["B2_provisional_floor_monotonicity_min_rev_5"], "suite_b.B2", required_keys=("pass", "issued_rev")
        )
        assert_equal(require_int(b2["issued_rev"], "suite_b.B2.rev"), 5, "suite_b.B2.issued_rev")
        b3 = require_dict(
            suite_b["B3_ambiguous_legacy_and_torn_markers_fail_closed_zero_diff"],
            "suite_b.B3",
            required_keys=("pass", "cases"),
        )
        assert_equal(require_int(b3["cases"], "suite_b.B3.cases"), 7, "suite_b.B3.cases")
        require_dict(
            suite_b["B4_post_complete_missing_rev_zero_checkpoints_stops_missing"],
            "suite_b.B4",
            required_keys=("pass",),
        )
        b5 = require_dict(
            suite_b["B5_contradictory_pending_with_prior_history_stops_corrupted"],
            "suite_b.B5",
            required_keys=("pass", "cases"),
        )
        assert_equal(require_int(b5["cases"], "suite_b.B5.cases"), 5, "suite_b.B5.cases")
        return {"cases_passed": len(EXPECTED_SUITE_B_KEYS)}

    gate.run_required(
        "p11.d33_a03_independent_suite_b", "D33-A03／I-17 実 ext4 独立敵対的 Suite B（B1〜B5）", check_suite_b
    )

    # 8. Cross-version Suite C (6bd3a3f -> de811a4)
    def check_suite_c(target_store: RawEvidenceStore = store, route_name: str = "Standard") -> dict[str, Any]:
        indep = target_store.load(f"ext4-independent-p11-{route_name}.json")
        sc = require_dict(
            indep.get("suite_c_cross_version_6bd3a3f_to_de811a4"),
            "indep.suite_c",
            required_keys=(
                "pass",
                "baseline_commit",
                "restored_scripted_360_rev",
                "restored_manual_700_rev",
                "stale_rev0_rejected_409",
                "ws_resync_from_zero",
                "seal_and_old_checkpoints_zero_diff",
                "new_save_appended_total",
            ),
        )
        assert_true(require_bool(sc["pass"], "suite_c.pass"), "suite_c.pass is False")
        assert_equal(
            require_str(sc["baseline_commit"], "suite_c.baseline_commit"),
            "6bd3a3f52739d72f617eeafafa5f40465130935c",
            "suite_c.baseline_commit",
        )
        assert_equal(require_int(sc["restored_scripted_360_rev"], "suite_c.rev1"), 1, "suite_c.rev1")
        assert_equal(require_int(sc["restored_manual_700_rev"], "suite_c.rev2"), 2, "suite_c.rev2")
        assert_true(
            require_bool(sc["stale_rev0_rejected_409"], "suite_c.stale_rev0_rejected_409"),
            "suite_c.stale_rev0_rejected_409 is False",
        )
        assert_true(
            require_bool(sc["seal_and_old_checkpoints_zero_diff"], "suite_c.seal_and_old_checkpoints_zero_diff"),
            "suite_c.seal_and_old_checkpoints_zero_diff is False",
        )
        assert_equal(require_int(sc["new_save_appended_total"], "suite_c.new_save_total"), 3, "suite_c.new_saves")
        ws = require_dict(
            sc["ws_resync_from_zero"],
            "suite_c.ws_resync_from_zero",
            required_keys=("types", "sync_event", "keep_until", "control_keep_until", "records_start"),
        )
        require_typed_list(ws["types"], "suite_c.ws.types", require_str, non_empty=True)
        assert_equal(require_str(ws["sync_event"], "suite_c.ws.sync_event"), "reset", "suite_c.ws.sync_event")
        assert_equal(require_int(ws["keep_until"], "suite_c.ws.keep_until"), 0, "suite_c.ws.keep_until")
        require_int(ws["control_keep_until"], "suite_c.ws.control_keep_until", min_value=0)
        assert_equal(require_int(ws["records_start"], "suite_c.ws.records_start"), 0, "suite_c.ws.records_start")
        return {"new_save_appended_total": 3}

    gate.run_required(
        "p11.cross_version_suite_c", "旧版（6bd3a3f）→候補版（de811a4）別プロセス復元・版間互換性", check_suite_c
    )

    # 9. Developer P1.1 probe re-execution on real ext4 (Standard)
    def check_dev_p11() -> dict[str, Any]:
        dp = store.load("ext4-dev-control-p11-Standard.json")
        res = _check_control_p11_probe_doc(dp, "dev_p11", expected_route="Standard")
        summary_cache["dev_p11"] = dp
        return res

    gate.run_required(
        "p11.dev_probe_standard", "開発者 control_p11_probe（Standard・実 ext4）50/50 境界再実行", check_dev_p11
    )

    # 10. Developer-submitted Optimized record internal consistency check (NEVER counted as auditor Optimized run!)
    def check_dev_opt_record() -> dict[str, Any]:
        rel_path = dev_opt_dir / "release-probe-Optimized.json"
        cr_path = dev_opt_dir / "crash-Optimized.json"
        rel = store.load_path(rel_path, label="release-probe-Optimized.json")
        cr = store.load_path(cr_path, label="crash-Optimized.json")
        _check_control_p11_probe_doc(rel, "dev_opt_release", expected_route="Optimized")
        cr_res = _check_crashmodel_doc(
            cr,
            "dev_opt_crash",
            expected_unhealthy_total=0,
            expected_total_images=1653,
            require_pass_flag=True,
        )
        summary_cache["dev_opt"] = {
            "rel_path": rel_path,
            "cr_path": cr_path,
            "rel_sha256": sha256_path(rel_path),
            "cr_sha256": sha256_path(cr_path),
            "rel": rel,
            "cr": cr,
        }
        return {"bootstrap_syscalls": "50/50", "crash_images_total": cr_res["total_images"]}

    gate.run_required(
        "p11.dev_optimized_record_consistency",
        "開発者提出 EPYC 実 Optimized 記録の内部整合確認（独立実行合格には不算入）",
        check_dev_opt_record,
    )

    # 11-14. D-33 probes: R01, R02, R03, D33-A01 rootmove
    def check_r01() -> dict[str, Any]:
        r01 = store.load("ext4-r01-Standard.json")
        res = _check_r01_doc(r01, "r01")
        summary_cache["r01"] = r01
        return res

    gate.run_required("p11.d33_r01", "D-33 R01 実体の親 fsync EIO と別名付替え（4/4）", check_r01)

    def check_r02() -> dict[str, Any]:
        r02 = store.load("ext4-r02-Standard.json")
        res = _check_r02_doc(r02, "r02")
        summary_cache["r02"] = r02
        return res

    gate.run_required("p11.d33_r02", "D-33 R02 公開 10 境界の未確定非表示と回復（10/10）", check_r02)

    def check_r03() -> dict[str, Any]:
        r03 = store.load("ext4-r03-Standard.json")
        res = _check_r03_doc(r03, "r03")
        summary_cache["r03"] = r03
        return res

    gate.run_required("p11.d33_r03", "D-33 R03 実体パス・同親別名・別親別名の意味論一致", check_r03)

    def check_rootmove() -> dict[str, Any]:
        rm = store.load("ext4-rootmove-Standard.json")
        res = _check_rootmove_doc(rm, "rootmove")
        summary_cache["rootmove"] = rm
        return res

    gate.run_required("p11.d33_a01_rootmove", "D33-A01 保存領域ルート移動 4 モード非回帰（4/4）", check_rootmove)

    # 15-17. Fixed historical probes PR #15, #16, #17
    def check_pr15() -> dict[str, Any]:
        p15 = store.load("ext4-pr15-Standard.json")
        _check_pr_three_case_probe(
            p15,
            "pr15",
            (
                "retry_unsynced_ancestor",
                "interrupted_auto_rotation",
                "unsynced_publication_after_process_death",
            ),
            expected_route="Standard",
        )
        summary_cache["pr15"] = p15
        return {"cases_passed": 3}

    gate.run_required("p11.historical_pr15", "PR #15 固定耐久性プローブ（3/3）", check_pr15)

    def check_pr16() -> dict[str, Any]:
        p16 = store.load("ext4-pr16-Standard.json")
        _check_pr_three_case_probe(
            p16,
            "pr16",
            (
                "nested_parent_creation",
                "cold_restart_after_root_parent_error",
                "contender_during_unresolved_publication",
            ),
            expected_route="Standard",
        )
        summary_cache["pr16"] = p16
        return {"cases_passed": 3}

    gate.run_required("p11.historical_pr16", "PR #16 固定コミット境界プローブ（3/3）", check_pr16)

    def check_pr17() -> dict[str, Any]:
        p17 = store.load("ext4-pr17-Standard.json")
        _check_pr_three_case_probe(
            p17,
            "pr17",
            (
                "contend_at_catalog_commit",
                "alias_after_failed_root_parent",
                "healthy_alias_immediate_restore",
            ),
            expected_route="Standard",
        )
        summary_cache["pr17"] = p17
        return {"cases_passed": 3}

    gate.run_required("p11.historical_pr17", "PR #17 固定台帳耐久性プローブ（3/3）", check_pr17)

    # 18. CP1 fault injection harness (15/15 + real kernel tmpfs ENOSPC)
    def check_cp1_fault() -> dict[str, Any]:
        df = store.load("ext4-cp1-fault-Standard.json")
        try:
            res = _check_cp1_fault_doc(df, "cp1_fault")
        except EvidenceFailureError:
            summary_cache["dev_fault"] = df
            raise
        summary_cache["dev_fault"] = df
        return res

    gate.run_required(
        "p11.cp1_fault_injection", "Control-P1 障害注入ハーネス（15/15＋実カーネル tmpfs ENOSPC）", check_cp1_fault
    )

    # 19. CP1 concurrency harness (7/7)
    def check_cp1_conc() -> dict[str, Any]:
        dc = store.load("ext4-cp1-conc-Standard.json")
        res = _check_cp1_conc_doc(dc, "cp1_conc")
        summary_cache["dev_conc"] = dc
        return res

    gate.run_required("p11.cp1_concurrency", "Control-P1 プロセス間排他ハーネス（7/7）", check_cp1_conc)

    # 20. State machine scan (130 transitions, 0 failures)
    def check_state_scan() -> dict[str, Any]:
        ss = store.load("ext4-state-Standard.json")
        try:
            res = _check_state_scan_doc(ss, "state_scan", expected_route="Standard")
        except EvidenceFailureError:
            summary_cache["state_scan"] = ss
            raise
        summary_cache["state_scan"] = ss
        return res

    gate.run_required("p11.state_machine_scan", "状態機械走査（130 遷移・失敗 0）", check_state_scan)

    # 21. Concurrent publication (forward_seek + play_batch)
    def check_concurrent_pub(
        target_store: RawEvidenceStore = store,
        route_name: str = "Standard",
    ) -> dict[str, Any]:
        cp = target_store.load(f"ext4-concurrent-{route_name}.json")
        require_dict(cp, "concurrent", required_keys=("route", "first_notification_row_used", "cases"))
        assert_equal(require_str(cp["route"], "concurrent.route"), route_name, "concurrent.route")
        require_int(cp["first_notification_row_used"], "concurrent.first_notification_row_used", min_value=0)
        cases = require_dict(cp["cases"], "concurrent.cases", required_keys=("forward_seek", "play_batch"))
        for ck in ("forward_seek", "play_batch"):
            cd = require_dict(
                cases[ck],
                f"concurrent.cases.{ck}",
                required_keys=("execution_paths", "initial_head", "initial_notifications", "during", "after", "pass"),
            )
            require_int(cd["initial_head"], f"concurrent.cases.{ck}.initial_head", min_value=0)
            require_typed_map(
                cd["initial_notifications"],
                f"concurrent.cases.{ck}.initial_notifications",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                exact_keys=("core", "phase2"),
            )
            require_dict(cd["during"], f"concurrent.cases.{ck}.during", non_empty=True)
            require_dict(cd["after"], f"concurrent.cases.{ck}.after", non_empty=True)
            assert_true(require_bool(cd["pass"], f"concurrent.cases.{ck}.pass"), f"concurrent.cases.{ck} failed")
            assert_equal(
                require_dict(cd["execution_paths"], f"concurrent.cases.{ck}.paths"),
                {"core": route_name, "phase2": route_name},
                f"concurrent.cases.{ck}.execution_paths",
            )
        if route_name == "Standard":
            summary_cache["concurrent"] = cp
        return {"cases_passed": 2}

    gate.run_required(
        "p11.concurrent_publication", "並行公開アトミック性（forward_seek / play_batch）", check_concurrent_pub
    )

    # 22. Numeric oracle (7 scenarios, 92,445 checks, 0 mismatches)
    def check_matrix() -> dict[str, Any]:
        mx = store.load("ext4-matrix-Standard.json")
        res = _check_matrix_doc(mx, "matrix", expected_route="Standard")
        summary_cache["matrix"] = mx
        return res

    gate.run_required("p11.numeric_oracle", "合成 7 シナリオ数値オラクル（92,445 比較・不一致 0）", check_matrix)

    # 23. Chromium 7 scenarios
    def check_browser() -> dict[str, Any]:
        br = store.load("ext4-browser-Standard.json")
        try:
            res = _check_browser_doc(br, "browser", expected_route="Standard")
        except EvidenceFailureError:
            summary_cache["browser"] = br
            raise
        summary_cache["browser"] = br
        return res

    gate.run_required(
        "p11.chromium_7_scenarios", "実 Chromium 7 シナリオ UI／WebSocket 照合（エラー 0）", check_browser
    )

    # 24-25. Stop screens (MISSING & STORAGE_LOCKED)
    def check_stop_missing(
        target_store: RawEvidenceStore = store,
        route_name: str = "Standard",
    ) -> dict[str, Any]:
        sm = target_store.load(f"ext4-stop-missing-{route_name}.json")
        require_dict(
            sm,
            "stop_missing",
            required_keys=(
                "actual_seed_paths",
                "startup_steps",
                "status",
                "browser",
                "same_storage_tree_after_chromium",
            ),
        )
        require_typed_list(sm["startup_steps"], "stop_missing.startup_steps", require_str, non_empty=True)
        paths = require_dict(sm["actual_seed_paths"], "stop_missing.actual_seed_paths")
        st = require_dict(
            sm["status"],
            "stop_missing.status",
            required_keys=("healthy", "status", "last_rev", "recorded_max_rev", "reason"),
        )
        h_val = require_bool(st["healthy"], "stop_missing.status.healthy")
        st_val = require_str(st["status"], "stop_missing.status.status")
        if st["last_rev"] is not None:
            raise EvidenceFailureError(f"stop_missing.status.last_rev expected None, got {st['last_rev']!r}")
        require_int(st["recorded_max_rev"], "stop_missing.status.recorded_max_rev", min_value=0)
        require_str(st["reason"], "stop_missing.status.reason")
        br = require_dict(
            sm["browser"],
            "stop_missing.browser",
            required_keys=("banner", "role", "integrity", "locked", "restore", "outbound_posts", "browser"),
        )
        require_str(br["banner"], "stop_missing.browser.banner")
        role_val = require_str(br["role"], "stop_missing.browser.role")
        require_str(br["integrity"], "stop_missing.browser.integrity")
        require_str(br["browser"], "stop_missing.browser.browser")
        require_typed_list(br["restore"], "stop_missing.browser.restore", require_bool, non_empty=True)
        require_typed_list(
            br["locked"],
            "stop_missing.browser.locked",
            lambda pair, lbl: (
                require_typed_list(pair, lbl, lambda x, xlbl: x, expected_len=2),
                require_str(pair[0], f"{lbl}[0]"),
                require_bool(pair[1], f"{lbl}[1]"),
            ),
            non_empty=True,
        )
        posts_val = require_int(br["outbound_posts"], "stop_missing.browser.outbound_posts")
        same_tree = require_bool(
            sm["same_storage_tree_after_chromium"],
            "stop_missing.same_storage_tree_after_chromium",
        )
        if route_name == "Standard":
            summary_cache["stop_missing"] = sm
        assert_equal(paths, {"core": route_name, "phase2": route_name}, "stop_missing.actual_seed_paths")
        assert_equal(h_val, False, "stop_missing.healthy")
        assert_equal(st_val, "MISSING", "stop_missing.status")
        assert_equal(posts_val, 0, "outbound_posts")
        assert_equal(role_val, "alert", "stop_missing.browser.role")
        assert_true(same_tree, "stop_missing.same_storage_tree_after_chromium is False")
        return {"status": "MISSING", "outbound_posts": 0}

    gate.run_required(
        "p11.stop_missing_chromium", "MISSING 停止画面の実 Chromium 無変更（POST 0 件・差分ゼロ）", check_stop_missing
    )

    def check_stop_locked(
        target_store: RawEvidenceStore = store,
        route_name: str = "Standard",
    ) -> dict[str, Any]:
        sl = target_store.load(f"ext4-stop-locked-{route_name}.json")
        require_dict(
            sl,
            "stop_locked",
            required_keys=(
                "contender_revision_state",
                "contender_lists",
                "stop_cjs_exit",
                "stop_cjs_stdout",
                "stop_cjs_stderr",
                "storage_diff_after_browser",
                "owner_still_lists",
                "pass",
            ),
            optional_keys=("route",),
        )
        if route_name != "Standard":
            assert_equal(require_str(sl.get("route"), "stop_locked.route"), route_name, "stop_locked.route")
        pflag = require_bool(sl["pass"], "stop_locked.pass")
        cjs_rc = require_int(sl["stop_cjs_exit"], "stop_locked.stop_cjs_exit")
        require_str(sl["stop_cjs_stderr"], "stop_locked.stop_cjs_stderr", non_empty=False)
        crs = require_dict(
            sl["contender_revision_state"],
            "stop_locked.contender_revision_state",
            required_keys=("healthy", "status", "last_rev", "recorded_max_rev", "reason"),
        )
        c_healthy = require_bool(crs["healthy"], "stop_locked.healthy")
        c_status = require_str(crs["status"], "stop_locked.status")
        require_str(crs["reason"], "stop_locked.reason")
        for lk in ("contender_lists", "owner_still_lists"):
            ld = require_dict(
                sl[lk],
                f"stop_locked.{lk}",
                required_keys=("rest", "status", "storage_state", "revision_status", "revision_healthy"),
            )
            require_typed_list(ld["rest"], f"stop_locked.{lk}.rest", require_str)
            require_typed_list(ld["status"], f"stop_locked.{lk}.status", require_str)
            require_str(ld["storage_state"], f"stop_locked.{lk}.storage_state")
            require_str(ld["revision_status"], f"stop_locked.{lk}.revision_status")
            require_bool(ld["revision_healthy"], f"stop_locked.{lk}.revision_healthy")
        out = require_dict(
            sl["stop_cjs_stdout"],
            "stop_locked.stop_cjs_stdout",
            required_keys=("banner", "role", "integrity", "locked", "restore", "outbound_posts", "browser"),
        )
        require_str(out["banner"], "stop_locked.stdout.banner")
        require_str(out["role"], "stop_locked.stdout.role")
        require_str(out["integrity"], "stop_locked.stdout.integrity")
        require_str(out["browser"], "stop_locked.stdout.browser")
        require_typed_list(out["restore"], "stop_locked.stdout.restore", require_bool, non_empty=True)
        require_typed_list(
            out["locked"],
            "stop_locked.stdout.locked",
            lambda pair, lbl: (
                require_typed_list(pair, lbl, lambda x, xlbl: x, expected_len=2),
                require_str(pair[0], f"{lbl}[0]"),
                require_bool(pair[1], f"{lbl}[1]"),
            ),
            non_empty=True,
        )
        posts_val = require_int(out["outbound_posts"], "stop_locked.outbound_posts")
        diff = require_typed_list(sl["storage_diff_after_browser"], "stop_locked.storage_diff", require_str)
        if route_name == "Standard":
            summary_cache["stop_locked"] = sl
        assert_true(pflag, "stop_locked.pass is False")
        assert_equal(cjs_rc, 0, "stop_locked.stop_cjs_exit")
        assert_equal(c_healthy, False, "stop_locked.healthy")
        assert_equal(c_status, "STORAGE_LOCKED", "stop_locked.status")
        assert_equal(crs["last_rev"], None, "stop_locked.last_rev")
        assert_equal(crs["recorded_max_rev"], None, "stop_locked.recorded_max_rev")
        assert_equal(posts_val, 0, "outbound_posts")
        assert_equal(len(diff), 0, "stop_locked.storage_diff_after_browser")
        assert_true(
            sl["owner_still_lists"]["revision_healthy"],
            "stop_locked.owner_still_lists.revision_healthy is False",
        )
        return {"status": "STORAGE_LOCKED", "outbound_posts": 0}

    gate.run_required(
        "p11.stop_locked_chromium",
        "STORAGE_LOCKED 停止画面の実 Chromium 無変更（POST 0 件・差分ゼロ）",
        check_stop_locked,
    )

    # 26. Cross-evidence consistency check across raw files
    def check_cross_consistency() -> dict[str, Any]:
        if not all(k in summary_cache for k in ("cm_after", "dev_fault", "browser", "stop_missing", "stop_locked")):
            raise EvidenceSchemaError("prerequisite raw evidence missing for cross-evidence consistency check")
        cm_traced = require_int(summary_cache["cm_after"].get("traced_operations"), "cm_after.traced_operations")
        vps = require_dict(summary_cache["dev_fault"].get("volatile_power_loss_simulation"), "dev_fault.vps")
        fault_traced = require_int(
            vps.get("total_persistence_syscalls_traced"), "dev_fault.vps.total_persistence_syscalls_traced"
        )
        assert_equal(
            cm_traced,
            fault_traced,
            "cross-file traced persistence operations (crash_model_audit vs cp1_fault_injection_harness)",
        )
        b_main = require_str(summary_cache["browser"].get("browser"), "browser.browser")
        b_miss = require_str(get_path(summary_cache["stop_missing"], ("browser", "browser"), "stop_missing"), "b_miss")
        b_lock = require_str(
            get_path(summary_cache["stop_locked"], ("stop_cjs_stdout", "browser"), "stop_locked"), "b_lock"
        )
        assert_equal(b_main, b_miss, "cross-file Chromium version (7-scenario vs stop_missing)")
        assert_equal(b_main, b_lock, "cross-file Chromium version (7-scenario vs stop_locked)")
        return {"traced_persistence_operations": cm_traced, "chromium": b_main}

    gate.run_required(
        "p11.cross_evidence_consistency",
        "生証拠ファイル間の追跡システムコール数・ブラウザ版整合",
        check_cross_consistency,
    )

    # Optional / required static & CLI test-suite JSON (never fabricated if absent!)
    static_summary: dict[str, Any]
    if store.has_file("ext4-static-and-tests.json") or require_static_tests:

        def check_static_tests() -> dict[str, Any]:
            st = store.load("ext4-static-and-tests.json")
            require_dict(
                st,
                "static",
                required_keys=(
                    "wheel_sha256",
                    "wheel_sha256_matches_pin",
                    "installed_wheel_files_verified",
                    "frozen_boundaries_zero_diff",
                    "backend_pytest_total_passed",
                    "frontend_vitest_passed",
                    "frontend_build",
                    "pip_check",
                    "ruff_backend_and_audit",
                    "node_version",
                ),
                optional_keys=(
                    "research_code_runtime_contamination",
                    "backend_pytest_slice1_passed",
                    "backend_pytest_slice2_passed",
                ),
            )
            assert_equal(require_str(st["wheel_sha256"], "static.wheel_sha256"), EXPECTED_WHEEL_SHA256, "wheel_sha")
            assert_true(require_bool(st["wheel_sha256_matches_pin"], "static.wheel_pin"), "wheel_pin is False")
            assert_equal(
                require_int(st["installed_wheel_files_verified"], "static.wheel_files"),
                EXPECTED_WHEEL_FILES_COUNT,
                "static.installed_wheel_files_verified",
            )
            assert_true(
                require_bool(st["frozen_boundaries_zero_diff"], "static.frozen_boundaries_zero_diff"),
                "static.frozen_boundaries_zero_diff is False",
            )
            if "research_code_runtime_contamination" in st:
                assert_equal(
                    require_bool(st["research_code_runtime_contamination"], "static.contamination"),
                    False,
                    "static.research_code_runtime_contamination",
                )
            bp = require_int(st["backend_pytest_total_passed"], "static.backend_pytest_total_passed", min_value=0)
            assert_true(bp >= 146, f"static.backend_pytest_total_passed expected >= 146, got {bp}")
            if "backend_pytest_slice1_passed" in st or "backend_pytest_slice2_passed" in st:
                s1 = require_int(st.get("backend_pytest_slice1_passed"), "static.slice1", min_value=0)
                s2 = require_int(st.get("backend_pytest_slice2_passed"), "static.slice2", min_value=0)
                assert_equal(s1 + s2, bp, "static.slice1 + slice2 == total")
            fv = require_int(st["frontend_vitest_passed"], "static.frontend_vitest_passed")
            assert_equal(fv, 7, "static.frontend_vitest_passed")
            assert_equal(require_str(st["frontend_build"], "static.frontend_build"), "passed", "frontend_build")
            pip_c = require_str(st["pip_check"], "static.pip_check")
            assert_true("No broken requirements" in pip_c, f"pip_check unexpected: {pip_c!r}")
            ruff_c = require_str(st["ruff_backend_and_audit"], "static.ruff_backend_and_audit")
            assert_true("All checks passed" in ruff_c, f"ruff unexpected: {ruff_c!r}")
            require_str(st["node_version"], "static.node_version")
            summary_cache["static_tests"] = st
            return {"backend_pytest_total_passed": bp, "frontend_vitest_passed": fv}

        gate.run_required(
            "p11.static_and_cli_test_suites",
            "静的境界・pytest・vitest・本番ビルド・ruff・pip check 生記録検証",
            check_static_tests,
        )
        if "static_tests" in summary_cache:
            st = summary_cache["static_tests"]
            static_summary = {
                "recorded_in_raw_json": True,
                "backend_pytest_total_passed": st["backend_pytest_total_passed"],
                "frontend_vitest_passed": st["frontend_vitest_passed"],
                "frontend_production_build": st["frontend_build"],
                "ruff": st["ruff_backend_and_audit"],
                "pip_check": st["pip_check"],
            }
        else:
            static_summary = {"recorded_in_raw_json": False}
    else:
        gate.add_unexecuted(
            "p11.static_and_cli_test_suites_raw_json",
            "CLI 静的試験スイート（pytest / vitest / build / ruff / pip check）の生 JSON 記録",
            (
                "既存 PR #21 の raw/ には ext4-static-and-tests.json が含まれないため、"
                "ハードコード合格文字列を生成せず raw 証拠外として分離（--require-static-tests 指定時は必須化）"
            ),
            required=False,
        )
        static_summary = {
            "recorded_in_raw_json": False,
            "note": (
                "Not present in raw_dir (ext4-static-and-tests.json absent); "
                "omitted from derived claims rather than hard-coded."
            ),
        }

    # Optional host route-eligibility metadata in raw_dir (NEVER treated as completed Optimized audit!)
    opt_host_eligible = False
    opt_route_selected = False
    opt_selected_paths = {"core": "Standard", "phase2": "Standard"}
    if store.has_file("qa_d3_execution_routes.json"):
        d3_state = gate.run_required(
            "p11.host_route_eligibility_probe",
            "監査ホストの CPU 適格性・execution_info 経路選択検査（独立監査完了とは分離）",
            lambda: _validate_d3_host_routes_doc(store.load("qa_d3_execution_routes.json"), "p11.d3"),
        )
        if d3_state.status == "PASS":
            opt_host_eligible = bool(d3_state.metrics["host_cpu_eligible"])
            opt_route_selected = bool(d3_state.metrics["route_selection_verified_without_fallback"])
            opt_selected_paths = dict(d3_state.metrics["selected_execution_paths"])

    # Independent real-Optimized mandatory audit suite (ONLY when --optimized-raw-dir is provided)
    opt_audit_completed = False
    if optimized_raw_dir is not None:
        opt_resolved = optimized_raw_dir.resolve()
        opt_store = RawEvidenceStore(opt_resolved)

        def check_opt_provenance_and_eligibility() -> dict[str, Any]:
            if not opt_resolved.is_dir():
                raise EvidenceSchemaError(f"optimized_raw_dir does not exist or is not a directory: {opt_resolved}")
            forbidden_roots = (
                raw_dir.resolve(),
                dev_opt_dir.resolve(),
                (REPO / "docs/qa/control-p1-1").resolve(),
                (REPO / "docs/qa/control-p2").resolve(),
            )
            for froot in forbidden_roots:
                if opt_resolved == froot or froot in opt_resolved.parents:
                    raise EvidenceFailureError(
                        f"optimized_raw_dir {opt_resolved} aliases Standard or developer directory {froot}"
                    )
            dev_hashes: set[str] = set()
            if "dev_opt" in summary_cache:
                dev_hashes.add(summary_cache["dev_opt"]["rel_sha256"])
                dev_hashes.add(summary_cache["dev_opt"]["cr_sha256"])
            for candidate_json in sorted(opt_resolved.glob("*.json")):
                if sha256_path(candidate_json) in dev_hashes:
                    raise EvidenceFailureError(
                        f"optimized_raw_dir file {candidate_json.name} reuses developer-submitted Optimized record"
                    )
            d3_opt = _validate_d3_host_routes_doc(opt_store.load("qa_d3_execution_routes.json"), "p11.opt.d3")
            assert_true(
                d3_opt["host_cpu_eligible"] and d3_opt["route_selection_verified_without_fallback"],
                "optimized_raw_dir host is not eligible for genuine Optimized execution",
            )
            return d3_opt

        prov_out = gate.run_required(
            "p11.opt.provenance_and_eligibility",
            "実 Optimized 独立監査ディレクトリの非別名性・非開発者流用・適格 CPU 経路選択確認",
            check_opt_provenance_and_eligibility,
        )
        if prov_out.status == "PASS":
            opt_host_eligible = True
            opt_route_selected = True
            opt_selected_paths = {"core": "Optimized", "phase2": "Optimized"}

        opt_checks = [
            gate.run_required(
                "p11.opt.independent_suites_abc",
                "実 Optimized 独立敵対的 Suite A/B/C（ext4-independent-p11-Optimized.json）",
                lambda: {
                    **check_suite_a(opt_store, "Optimized"),
                    **check_suite_b(opt_store, "Optimized"),
                    **check_suite_c(opt_store, "Optimized"),
                },
            ),
            gate.run_required(
                "p11.opt.candidate_crashmodel",
                "実 Optimized 揮発電源断モデル 1,653 像・違反 0",
                lambda: _check_crashmodel_doc(
                    opt_store.load("ext4-crashmodel-after-de811a4-Optimized.json"),
                    "opt.cm_after",
                    expected_unhealthy_total=0,
                    expected_total_images=1653,
                    require_pass_flag=True,
                    expected_route="Optimized",
                ),
            ),
            gate.run_required(
                "p11.opt.dev_probe_reexecution",
                "実 Optimized での control_p11_probe 50/50 独立再実行",
                lambda: _check_control_p11_probe_doc(
                    opt_store.load("ext4-dev-control-p11-Optimized.json"),
                    "opt.dev_p11",
                    expected_route="Optimized",
                ),
            ),
            gate.run_required(
                "p11.opt.d33_and_cp1_harnesses",
                "実 Optimized での D-33 R01〜R03・rootmove・PR #15〜#17・CP1 障害注入／排他",
                lambda: {
                    **_check_r01_doc(opt_store.load("ext4-r01-Optimized.json"), "opt.r01", expected_route="Optimized"),
                    **_check_r02_doc(opt_store.load("ext4-r02-Optimized.json"), "opt.r02", expected_route="Optimized"),
                    **_check_r03_doc(opt_store.load("ext4-r03-Optimized.json"), "opt.r03", expected_route="Optimized"),
                    **_check_rootmove_doc(
                        opt_store.load("ext4-rootmove-Optimized.json"), "opt.rootmove", expected_route="Optimized"
                    ),
                    **(
                        _check_pr_three_case_probe(
                            opt_store.load("ext4-pr15-Optimized.json"),
                            "opt.pr15",
                            (
                                "retry_unsynced_ancestor",
                                "interrupted_auto_rotation",
                                "unsynced_publication_after_process_death",
                            ),
                            expected_route="Optimized",
                        )
                        or {}
                    ),
                    **(
                        _check_pr_three_case_probe(
                            opt_store.load("ext4-pr16-Optimized.json"),
                            "opt.pr16",
                            (
                                "nested_parent_creation",
                                "cold_restart_after_root_parent_error",
                                "contender_during_unresolved_publication",
                            ),
                            expected_route="Optimized",
                        )
                        or {}
                    ),
                    **(
                        _check_pr_three_case_probe(
                            opt_store.load("ext4-pr17-Optimized.json"),
                            "opt.pr17",
                            (
                                "contend_at_catalog_commit",
                                "alias_after_failed_root_parent",
                                "healthy_alias_immediate_restore",
                            ),
                            expected_route="Optimized",
                        )
                        or {}
                    ),
                    **_check_cp1_fault_doc(
                        opt_store.load("ext4-cp1-fault-Optimized.json"), "opt.cp1_fault", expected_route="Optimized"
                    ),
                    **_check_cp1_conc_doc(
                        opt_store.load("ext4-cp1-conc-Optimized.json"), "opt.cp1_conc", expected_route="Optimized"
                    ),
                },
            ),
            gate.run_required(
                "p11.opt.state_concurrent_oracle_and_browser",
                "実 Optimized 状態機械 130 遷移・並行公開・数値オラクル 92,445・実 Chromium 7 シナリオ＋停止画面",
                lambda: {
                    **_check_state_scan_doc(
                        opt_store.load("ext4-state-Optimized.json"), "opt.state", expected_route="Optimized"
                    ),
                    **check_concurrent_pub(opt_store, "Optimized"),
                    **_check_matrix_doc(
                        opt_store.load("ext4-matrix-Optimized.json"), "opt.matrix", expected_route="Optimized"
                    ),
                    **_check_browser_doc(
                        opt_store.load("ext4-browser-Optimized.json"), "opt.browser", expected_route="Optimized"
                    ),
                    **check_stop_missing(opt_store, "Optimized"),
                    **check_stop_locked(opt_store, "Optimized"),
                },
            ),
        ]
        opt_audit_completed = prov_out.status == "PASS" and all(c.status == "PASS" for c in opt_checks)
    else:
        opt_reason = (
            "監査ホスト CPU は実 Optimized 適格かつ execution_info 経路選択は確認済だが、"
            "独立した実 Optimized 必須試験スイートの完了証拠（--optimized-raw-dir）が未提出のため未承認"
            "（開発者提出記録は独立監査として扱わない）"
            if opt_host_eligible
            else (
                "監査ホスト Intel Xeon は実 Optimized 非適格のため未実行"
                "（Standard フォールバックは合格不計上；開発者提出 AMD EPYC 9V74 記録の内部整合のみ確認）"
            )
        )
        gate.add_unexecuted(
            "p11.real_optimized_route",
            "実 Optimized 演算経路の監査ホスト上での独立再実行",
            opt_reason,
            required=("Optimized" in required_routes),
        )

    gate.add_unexecuted(
        "p11.physical_power_loss",
        "物理電源断およびストレージデバイスの揮発ライトキャッシュ偽装耐性試験",
        (
            "クラウド VM 環境では物理電源断を実施できないため未実施"
            "（揮発電源断モデル 1,653 像と実 ext4／カーネル tmpfs ENOSPC のみ検証）"
        ),
        required=False,
    )
    gate.add_unexecuted(
        "p11.non_ext4_tmpfs_filesystems",
        "ext4 / tmpfs 以外のファイルシステム（XFS, Btrfs, NFS 等）および dm-flakey 等のブロック層 I/O 障害注入",
        "本監査環境では /dev/vda 実 ext4 と mount-namespace カーネル tmpfs のみ実施",
        required=False,
    )

    gate.add_out_of_scope(
        "p11.scope_alibaba_real_data",
        "Alibaba 実データ統合・オフライン配備カタログ（Control-P2 対象）",
        "Control-P1.1 は永続化・排他制御の差分修正を対象とし、実データ統合は Control-P2 の対象範囲",
    )
    gate.add_out_of_scope(
        "p11.scope_uncooperative_same_uid_tampering",
        "POSIX flock を無視して直接ファイルを書き換える同一 UID 非協調プロセスの防止",
        "信頼境界仕様により、協調的バックエンド間の排他保証と非協調外部主体の改ざん後のフェイルクローズ検出を区別",
    )
    gate.add_out_of_scope(
        "p11.scope_nsad_math_core",
        "NSAD 本体の数学的観測原理・アルゴリズム・閾値の変更または実設備検出性能保証",
        "固定 wheel（v5.2.3 / cc892877）は凍結対象であり変更対象外",
    )

    findings = findings_override or {
        "critical": [],
        "major": [],
        "minor": [],
        "observations": list(DEFAULT_OBSERVATIONS),
    }

    approved_routes = ["Standard", "Optimized"] if opt_audit_completed else ["Standard"]
    route_scope_label = (
        "Standard／実 Optimized 両演算経路"
        if opt_audit_completed
        else "Standard 演算経路"
    )
    opt_exclusion_label = "" if opt_audit_completed else "実 Optimized 独立実行・"
    approved_scope = (
        f"Control-P1.1 永続化・排他差分（{route_scope_label} ＋ 実 ext4（/dev/vda）＋ カーネル tmpfs 実 ENOSPC；"
        f"{opt_exclusion_label}物理電源断を除く"
        + ("" if static_summary.get("recorded_in_raw_json") else "・raw JSON 記録済の 21 プローブ＋固定 wheel 照合範囲")
        + "）"
    )
    go_summary = (
        "必須監査ゲート全件の合格に基づき GO を導出した。"
        "D33-A02（公開ビューの一方向派生 I-16）および D33-A03（3段階初回発番 I-17）の両所見が、"
        "既存の I-1〜I-15・CP1-R02 公開バリア・旧版の曖昧像に対するフェイルクローズ・"
        "版間互換性を損なうことなく解消されていることを、実 ext4 上の独立敵対的プローブおよび非回帰スイートで確認した。"
    )

    verdict, exit_code = gate.derive_verdict(
        findings=findings,
        approved_scope_when_go=approved_scope,
        approved_routes=approved_routes,
        go_summary=go_summary,
    )

    vb = summary_cache.get("view_before")
    va = summary_cache.get("view_after")
    cmb = summary_cache.get("cm_before")
    cma = summary_cache.get("cm_after")
    indep = summary_cache.get("indep_p11")
    dp = summary_cache.get("dev_p11")
    dev_opt = summary_cache.get("dev_opt")
    wheel_info = summary_cache.get("wheel")

    evidence: dict[str, Any] = {
        "target": {
            "repository": "miosync-masa/NSAD-Control",
            "pr": 20,
            "branch": "fix/control-p1-1-residual-findings",
            "head": "de811a4192c8b9db0f8009186dd2221f33f10d3f",
            "product_commit": "e4e64bb4752ee5a524336312ff00f2ede8c18c32",
            "base_main": "6bd3a3f52739d72f617eeafafa5f40465130935c",
            "d33_product_baseline": "d609614a666305d7f912461951403375fcf63312",
            "mvp_frozen_baseline": "2f2470f9cd8113cdccaec636a54439d9c13c711f",
            "implementer": "Codex",
            "auditor": "Antigravity (独立差分監査)",
            "nsad_source": EXPECTED_NSAD_SOURCE_COMMIT,
            "wheel_sha256": EXPECTED_WHEEL_SHA256,
            "wheel_sha256_matches_pin": wheel_info["wheel_sha256_matches_pin"] if wheel_info else False,
            "installed_wheel_files_verified": wheel_info["installed_wheel_files_verified"] if wheel_info else 0,
        },
        "environment": {
            "chromium": summary_cache["browser"].get("browser") if "browser" in summary_cache else None,
            "filesystems": {
                "real_ext4": "/dev/vda mounted on /var/lib/disk-mounts (ext4, used for all independent audit runs)",
                "kernel_tmpfs": "Linux mount-namespace size-bounded tmpfs via unshare -Ur -m (real kernel ENOSPC)",
                "root_overlay": "overlayfs on /",
            },
            "routes": {
                "Standard": {
                    "core": "Standard",
                    "phase2": "Standard",
                    "independent_audit_completed": "matrix" in summary_cache and "state_scan" in summary_cache,
                    "independently_executed": "matrix" in summary_cache and "state_scan" in summary_cache,
                },
                "Optimized_requested_on_this_host": {
                    "core": opt_selected_paths["core"],
                    "phase2": opt_selected_paths["phase2"],
                    "host_cpu_eligible": opt_host_eligible,
                    "route_selection_verified_without_fallback": opt_route_selected,
                    "independent_audit_completed": opt_audit_completed,
                    "independently_executed": opt_audit_completed,
                    "developer_epyc_9v74_record_consistency_verified": dev_opt is not None,
                    "note": (
                        "Independent real-Optimized mandatory audit suite completed and verified."
                        if opt_audit_completed
                        else (
                            "CPU eligibility, execution_info route selection, and developer Optimized records are "
                            "strictly separated from completed independent Optimized audit execution."
                        )
                    ),
                },
            },
        },
        "d33_a02_closure": {
            "unchanged_d33_probe_view_on_real_ext4": {
                "before_6bd3a3f": (
                    {
                        "V1_view_removed_offline_pass": vb["V1_view_removed_offline"]["pass"],
                        "V2_catalog_removed_offline_pass": vb["V2_catalog_removed_offline"]["pass"],
                        "V3_restore_old_http": vb["V3_view_removed_while_owner_runs"]["observation"][
                            "restore_old_http"
                        ],
                        "V3_catalog_count_after_new_save": len(
                            vb["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                        ),
                        "V3_view_count_after_new_save": len(
                            vb["V3_view_removed_while_owner_runs"]["observation"]["view_after_new_save"]
                        ),
                    }
                    if vb
                    else None
                ),
                "after_de811a4": (
                    {
                        "V1_view_removed_offline_pass": va["V1_view_removed_offline"]["pass"],
                        "V2_catalog_removed_offline_pass": va["V2_catalog_removed_offline"]["pass"],
                        "V3_restore_old_http": va["V3_view_removed_while_owner_runs"]["observation"][
                            "restore_old_http"
                        ],
                        "V3_catalog_count_after_new_save": len(
                            va["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                        ),
                        "V3_view_count_after_new_save": len(
                            va["V3_view_removed_while_owner_runs"]["observation"]["view_after_new_save"]
                        ),
                        "V3_catalog_equals_view": (
                            va["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                            == va["V3_view_removed_while_owner_runs"]["observation"]["view_after_new_save"]
                        ),
                    }
                    if va
                    else None
                ),
            },
            "independent_adversarial_suite_a_on_real_ext4": indep["suite_a_d33_a02"] if indep else None,
        },
        "d33_a03_closure": {
            "unchanged_d33_crash_model_on_real_ext4": {
                "before_6bd3a3f": (
                    {
                        "traced_operations": cmb["traced_operations"],
                        "total_images": sum(v["images"] for v in cmb["variants"].values()),
                        "unhealthy_uncommitted_total": sum(
                            v["unhealthy_uncommitted"] for v in cmb["variants"].values()
                        ),
                        "failures": len(cmb["failures"]),
                    }
                    if cmb
                    else None
                ),
                "after_de811a4": (
                    {
                        "traced_operations": cma["traced_operations"],
                        "total_images": sum(v["images"] for v in cma["variants"].values()),
                        "developer_key_unique_states": cma["developer_key_unique_states"],
                        "strict_key_unique_states_same_images": cma["strict_key_unique_states_same_images"],
                        "dedup_merged_distinct_states": cma["dedup_merged_distinct_states"],
                        "unhealthy_uncommitted_total": sum(
                            v["unhealthy_uncommitted"] for v in cma["variants"].values()
                        ),
                        "failures": len(cma["failures"]),
                    }
                    if cma
                    else None
                ),
            },
            "independent_adversarial_suite_b_on_real_ext4": indep["suite_b_d33_a03"] if indep else None,
        },
        "cross_version_compatibility_on_real_ext4": (
            indep["suite_c_cross_version_6bd3a3f_to_de811a4"] if indep else None
        ),
        "developer_p11_probe_reexecution": {
            "independent_standard_on_real_ext4": (
                {
                    "pass": dp["pass"],
                    "bootstrap_syscalls_total": len(dp["bootstrap_syscalls"]),
                    "bootstrap_syscalls_passed": sum(1 for x in dp["bootstrap_syscalls"] if x["pass"]),
                    "publication_sigkill_and_contender": dp["publication_sigkill_and_contender"],
                    "bootstrap_sigkill_and_contender": dp["bootstrap_sigkill_and_contender"],
                }
                if dp
                else None
            ),
            "developer_submitted_optimized_record_consistency_check": (
                {
                    "independently_executed_by_auditor": False,
                    "release_probe_sha256": dev_opt["rel_sha256"],
                    "crash_probe_sha256": dev_opt["cr_sha256"],
                    "recorded_execution_paths_pub": dev_opt["rel"]["publication_sigkill_and_contender"][
                        "execution_paths"
                    ],
                    "recorded_execution_paths_boot": dev_opt["rel"]["bootstrap_sigkill_and_contender"][
                        "execution_paths"
                    ],
                    "bootstrap_syscalls": (
                        f"{sum(1 for x in dev_opt['rel']['bootstrap_syscalls'] if x['pass'])}/"
                        f"{len(dev_opt['rel']['bootstrap_syscalls'])}"
                    ),
                    "crash_images_total": sum(v["images"] for v in dev_opt["cr"]["variants"].values()),
                    "crash_unhealthy_uncommitted": sum(
                        v["unhealthy_uncommitted"] for v in dev_opt["cr"]["variants"].values()
                    ),
                    "crash_failures": len(dev_opt["cr"]["failures"]),
                }
                if dev_opt
                else None
            ),
        },
        "non_regression_on_real_ext4": {
            "cli_static_test_suites": static_summary,
            "d33_probes": (
                {
                    "R01_alias_and_parent": summary_cache["r01"]["summary"],
                    "R02_publication_10_boundaries": summary_cache["r02"]["summary"],
                    "R03_alias_semantics": {
                        "pass": summary_cache["r03"]["pass"],
                        "same_as_real_path": summary_cache["r03"]["same_as_real_path"],
                    },
                    "D33_A01_rootmove_4_modes": {k: v["pass"] for k, v in summary_cache["rootmove"].items()},
                }
                if all(k in summary_cache for k in ("r01", "r02", "r03", "rootmove"))
                else None
            ),
            "fixed_historical_probes_unmodified": (
                {
                    "pr15_durability": summary_cache["pr15"]["all_passed"],
                    "pr16_commit_boundaries": summary_cache["pr16"]["all_passed"],
                    "pr17_durability_edges": summary_cache["pr17"]["all_passed"],
                }
                if all(k in summary_cache for k in ("pr15", "pr16", "pr17"))
                else None
            ),
            "state_machine_scan": (
                {
                    "counts": summary_cache["state_scan"]["counts"],
                    "failures": len(summary_cache["state_scan"]["failures"]),
                    "all_passed": len(summary_cache["state_scan"]["failures"]) == 0,
                }
                if "state_scan" in summary_cache
                else None
            ),
            "numeric_oracle": (
                {
                    "route": summary_cache["matrix"]["route"],
                    "scenarios": len(summary_cache["matrix"]["scenarios"]),
                    "comparisons_total": sum(
                        sum(v["candidate"]["checks"].values()) for v in summary_cache["matrix"]["scenarios"].values()
                    ),
                    "mismatches": sum(
                        sum((v[side]["mismatches"] or {}).values())
                        for v in summary_cache["matrix"]["scenarios"].values()
                        for side in ("baseline", "candidate")
                    ),
                    "stage2_retrospective_rows": len(summary_cache["matrix"]["stage2"]),
                }
                if "matrix" in summary_cache
                else None
            ),
        },
        "findings": findings,
        "unexecuted": [item["description"] + " — " + item.get("detail", "") for item in verdict["unexecuted_items"]],
        "out_of_scope": [
            item["description"] + " — " + item.get("detail", "") for item in verdict["out_of_scope_items"]
        ],
        "verdict": verdict,
    }
    return evidence, exit_code


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    required_routes = set(args.require_route or ["Standard"])

    findings_override = None
    if args.findings_json is not None:
        try:
            raw_findings = load_strict_json_object(args.findings_json.read_text(encoding="utf-8"), "findings_json")
            findings_override = validate_findings_payload(raw_findings, "findings_json")
        except (OSError, EvidenceSchemaError) as exc:
            dest = args.out_evidence_json.resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            err_doc = {
                "verdict": {
                    "overall": "INDETERMINATE",
                    "exit_code": EXIT_INDETERMINATE,
                    "derived_from_raw_evidence": True,
                    "scope": "承認なし（INDETERMINATE）",
                    "approved_routes": [],
                    "summary": f"findings-json の読込または再帰型検証に失敗: {exc}",
                }
            }
            dest.write_text(json.dumps(err_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(json.dumps({"written": str(dest), "verdict": "INDETERMINATE", "exit_code": EXIT_INDETERMINATE}))
            return EXIT_INDETERMINATE

    evidence, exit_code = evaluate_p11(
        args.raw_dir.resolve(),
        required_routes=required_routes,
        optimized_raw_dir=args.optimized_raw_dir.resolve() if args.optimized_raw_dir else None,
        require_static_tests=args.require_static_tests,
        dev_opt_dir=args.dev_opt_dir.resolve(),
        pin_file=args.pin_file.resolve() if args.pin_file else None,
        vendor_wheel=args.vendor_wheel.resolve() if args.vendor_wheel else None,
        findings_override=findings_override,
    )

    if args.compare_existing is not None:
        try:
            evidence["historical_comparison"] = compare_with_historical_evidence(
                evidence,
                args.compare_existing.resolve(),
            )
        except (OSError, EvidenceSchemaError) as exc:
            evidence["historical_comparison_error"] = str(exc)
            exit_code = max(exit_code, EXIT_INDETERMINATE)

    dest = args.out_evidence_json.resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "written": str(dest),
                "verdict": evidence["verdict"]["overall"],
                "exit_code": exit_code,
                "gate_counts": evidence["verdict"]["gate_counts"],
            },
            ensure_ascii=False,
        )
    )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
