#!/usr/bin/env python3
"""Aggregate raw audit JSON outputs into docs/qa/independent-control-p1-1/evidence.json.

Derives the overall verdict (GO / NO-GO / INDETERMINATE) and process exit code
(0 / 1 / 2) strictly from typed mandatory audit gates rather than hard-coding GO.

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
    EXPECTED_NSAD_SOURCE_COMMIT,
    EXPECTED_WHEEL_FILES_COUNT,
    EXPECTED_WHEEL_SHA256,
    AuditGateRunner,
    EvidenceSchemaError,
    RawEvidenceStore,
    assert_equal,
    assert_true,
    compare_with_historical_evidence,
    get_path,
    require_bool,
    require_dict,
    require_int,
    require_list,
    require_str,
    sha256_path,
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


def _check_view_case(view_obj: dict[str, Any], key: str, label: str) -> None:
    case = require_dict(view_obj.get(key), f"{label}.{key}")
    assert_true(require_bool(case.get("pass"), f"{label}.{key}.pass"), f"{label}.{key}.pass is False")
    checks = require_dict(case.get("checks"), f"{label}.{key}.checks", non_empty=True)
    for ck, cv in checks.items():
        assert_true(require_bool(cv, f"{label}.{key}.checks.{ck}"), f"{label}.{key}.checks.{ck} is False")


def _check_pr_three_case_probe(obj: dict[str, Any], label: str, expected_cases: tuple[str, ...]) -> None:
    assert_equal(require_str(obj.get("route"), f"{label}.route"), "Standard", f"{label}.route")
    assert_true(require_bool(obj.get("all_passed"), f"{label}.all_passed"), f"{label}.all_passed is False")
    cases = require_dict(obj.get("cases"), f"{label}.cases", non_empty=True)
    assert_equal(set(cases.keys()), set(expected_cases), f"{label}.cases keys")
    for ck in expected_cases:
        cdict = require_dict(cases.get(ck), f"{label}.cases.{ck}")
        assert_true(require_bool(cdict.get("pass"), f"{label}.cases.{ck}.pass"), f"{label}.cases.{ck}.pass is False")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path, help="Directory containing Control-P1.1 raw JSON outputs")
    parser.add_argument("out_evidence_json", type=Path, help="Destination path for aggregated evidence.json")
    parser.add_argument(
        "--require-route",
        action="append",
        choices=("Standard", "Optimized"),
        default=None,
        help="Require independent execution of the specified route(s) (default: Standard)",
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
        _check_view_case(vb, "V1_view_removed_offline", "view_before")
        _check_view_case(vb, "V2_catalog_removed_offline", "view_before")
        obs = require_dict(get_path(vb, ("V3_view_removed_while_owner_runs", "observation"), "view_before"), "V3.obs")
        old_http = require_int(obs.get("restore_old_http"), "view_before.V3.restore_old_http")
        cat = require_list(obs.get("catalog_after_new_save"), "view_before.V3.catalog_after_new_save")
        vw = require_list(obs.get("view_after_new_save"), "view_before.V3.view_after_new_save")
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
        _check_view_case(va, "V1_view_removed_offline", "view_after")
        _check_view_case(va, "V2_catalog_removed_offline", "view_after")
        v3 = require_dict(va.get("V3_view_removed_while_owner_runs"), "view_after.V3")
        assert_true(
            require_bool(v3.get("saves_survive_restart"), "view_after.V3.saves_survive_restart"),
            "view_after.V3.saves_survive_restart is False",
        )
        obs = require_dict(v3.get("observation"), "view_after.V3.observation")
        old_http = require_int(obs.get("restore_old_http"), "view_after.V3.restore_old_http")
        new_http = require_int(obs.get("new_save_http"), "view_after.V3.new_save_http")
        cat = require_list(obs.get("catalog_after_new_save"), "view_after.V3.catalog_after_new_save", non_empty=True)
        vw = require_list(obs.get("view_after_new_save"), "view_after.V3.view_after_new_save", non_empty=True)
        assert_equal(old_http, 200, "view_after.V3.restore_old_http")
        assert_equal(new_http, 200, "view_after.V3.new_save_http")
        assert_equal(len(cat), 3, "view_after.V3.catalog_after_new_save count")
        assert_equal(cat, vw, "view_after.V3.catalog_equals_view")
        summary_cache["view_after"] = va
        return {"V3_restore_old_http": old_http, "V3_catalog_count": len(cat)}

    gate.run_required("p11.d33_a02_candidate_view", "D33-A02 候補版（de811a4）での公開ビュー修復確認", check_view_after)

    # 4. D33-A02 independent Suite A (A1..A10)
    def check_suite_a() -> dict[str, Any]:
        indep = store.load("ext4-independent-p11-Standard.json")
        assert_equal(
            require_str(indep.get("filesystem_type"), "indep.filesystem_type"), "ext4", "indep.filesystem_type"
        )
        assert_true(require_bool(indep.get("pass"), "indep.pass"), "indep.pass is False")
        suite_a = require_dict(indep.get("suite_a_d33_a02"), "indep.suite_a_d33_a02", non_empty=True)
        assert_equal(set(suite_a.keys()), set(EXPECTED_SUITE_A_KEYS), "suite_a_d33_a02 case keys")
        for key in EXPECTED_SUITE_A_KEYS:
            item = require_dict(suite_a.get(key), f"suite_a.{key}")
            assert_true(require_bool(item.get("pass"), f"suite_a.{key}.pass"), f"suite_a.{key}.pass is False")
        assert_true(
            require_bool(
                suite_a["A1_delete_then_restore_then_save"].get("catalog_equals_view_equals_ui"),
                "suite_a.A1.catalog_equals_view_equals_ui",
            ),
            "suite_a.A1.catalog_equals_view_equals_ui is False",
        )
        assert_equal(
            require_int(suite_a["A3_live_view_corruption_matrix_14_cases"].get("cases"), "suite_a.A3.cases"),
            14,
            "suite_a.A3.cases",
        )
        assert_true(
            require_bool(
                suite_a["A6_observation_directory_at_view_fails_closed"].get("catalog_preserved"),
                "suite_a.A6.catalog_preserved",
            ),
            "suite_a.A6.catalog_preserved is False",
        )
        summary_cache["indep_p11"] = indep
        return {"cases_passed": len(EXPECTED_SUITE_A_KEYS)}

    gate.run_required(
        "p11.d33_a02_independent_suite_a", "D33-A02／I-16 実 ext4 独立敵対的 Suite A（A1〜A10）", check_suite_a
    )

    # 5. D33-A03 baseline crash model (6bd3a3f)
    def check_cm_before() -> dict[str, Any]:
        cmb = store.load("ext4-crashmodel-before-6bd3a3f-Standard.json")
        variants = require_dict(cmb.get("variants"), "cm_before.variants", non_empty=True)
        assert_equal(set(variants.keys()), set(EXPECTED_CRASH_VARIANTS), "cm_before.variants keys")
        unhealthy = sum(
            require_int(require_dict(v, f"cm_before.{k}").get("unhealthy_uncommitted"), f"cm_before.{k}.unhealthy")
            for k, v in variants.items()
        )
        failures = require_list(cmb.get("failures"), "cm_before.failures")
        assert_equal(unhealthy, 5, "cm_before unhealthy_uncommitted_total (baseline reproduction)")
        assert_equal(len(failures), 0, "cm_before failures")
        summary_cache["cm_before"] = cmb
        return {"unhealthy_uncommitted_total": unhealthy}

    gate.run_required(
        "p11.d33_a03_baseline_repro", "D33-A03 修正前基準版（6bd3a3f）での 5 像停止再現確認", check_cm_before
    )

    # 6. D33-A03 candidate crash model (de811a4)
    def check_cm_after() -> dict[str, Any]:
        cma = store.load("ext4-crashmodel-after-de811a4-Standard.json")
        assert_true(require_bool(cma.get("pass"), "cm_after.pass"), "cm_after.pass is False")
        assert_equal(
            require_bool(cma.get("dedup_merged_distinct_states"), "cm_after.dedup_merged_distinct_states"),
            False,
            "cm_after.dedup_merged_distinct_states",
        )
        dev_u = require_int(cma.get("developer_key_unique_states"), "cm_after.developer_key_unique_states", min_value=1)
        strict_u = require_int(
            cma.get("strict_key_unique_states_same_images"),
            "cm_after.strict_key_unique_states_same_images",
            min_value=1,
        )
        assert_equal(dev_u, strict_u, "cm_after developer vs strict unique state count")
        variants = require_dict(cma.get("variants"), "cm_after.variants", non_empty=True)
        assert_equal(set(variants.keys()), set(EXPECTED_CRASH_VARIANTS), "cm_after.variants keys")
        total_images = 0
        unhealthy_total = 0
        variant_failures = 0
        for k in EXPECTED_CRASH_VARIANTS:
            vd = require_dict(variants.get(k), f"cm_after.variants.{k}")
            total_images += require_int(vd.get("images"), f"cm_after.{k}.images", min_value=1)
            unhealthy_total += require_int(vd.get("unhealthy_uncommitted"), f"cm_after.{k}.unhealthy", min_value=0)
            variant_failures += require_int(vd.get("failures"), f"cm_after.{k}.failures", min_value=0)
        failures = require_list(cma.get("failures"), "cm_after.failures")
        assert_equal(total_images, 1653, "cm_after.total_images")
        assert_equal(unhealthy_total, 0, "cm_after.unhealthy_uncommitted_total")
        assert_equal(variant_failures, 0, "cm_after.variant_failures")
        assert_equal(len(failures), 0, "cm_after.failures count")
        summary_cache["cm_after"] = cma
        return {"total_images": total_images, "unhealthy_uncommitted_total": unhealthy_total}

    gate.run_required(
        "p11.d33_a03_candidate_crashmodel",
        "D33-A03／I-17 候補版（de811a4）揮発電源断モデル 1,653 像・違反 0",
        check_cm_after,
    )

    # 7. D33-A03 independent Suite B (B1..B5)
    def check_suite_b() -> dict[str, Any]:
        indep = store.load("ext4-independent-p11-Standard.json")
        suite_b = require_dict(indep.get("suite_b_d33_a03"), "indep.suite_b_d33_a03", non_empty=True)
        assert_equal(set(suite_b.keys()), set(EXPECTED_SUITE_B_KEYS), "suite_b_d33_a03 case keys")
        for key in EXPECTED_SUITE_B_KEYS:
            item = require_dict(suite_b.get(key), f"suite_b.{key}")
            assert_true(require_bool(item.get("pass"), f"suite_b.{key}.pass"), f"suite_b.{key}.pass is False")
        assert_equal(
            require_int(suite_b["B1_bootstrap_3stage_eio_enospc_sigkill_sweep"].get("cases"), "suite_b.B1.cases"),
            18,
            "suite_b.B1.cases",
        )
        assert_equal(
            require_int(suite_b["B2_provisional_floor_monotonicity_min_rev_5"].get("issued_rev"), "suite_b.B2.rev"),
            5,
            "suite_b.B2.issued_rev",
        )
        assert_equal(
            require_int(
                suite_b["B3_ambiguous_legacy_and_torn_markers_fail_closed_zero_diff"].get("cases"), "suite_b.B3.cases"
            ),
            7,
            "suite_b.B3.cases",
        )
        assert_equal(
            require_int(
                suite_b["B5_contradictory_pending_with_prior_history_stops_corrupted"].get("cases"), "suite_b.B5.cases"
            ),
            5,
            "suite_b.B5.cases",
        )
        return {"cases_passed": len(EXPECTED_SUITE_B_KEYS)}

    gate.run_required(
        "p11.d33_a03_independent_suite_b", "D33-A03／I-17 実 ext4 独立敵対的 Suite B（B1〜B5）", check_suite_b
    )

    # 8. Cross-version Suite C (6bd3a3f -> de811a4)
    def check_suite_c() -> dict[str, Any]:
        indep = store.load("ext4-independent-p11-Standard.json")
        sc = require_dict(indep.get("suite_c_cross_version_6bd3a3f_to_de811a4"), "indep.suite_c")
        assert_true(require_bool(sc.get("pass"), "suite_c.pass"), "suite_c.pass is False")
        assert_equal(
            require_str(sc.get("baseline_commit"), "suite_c.baseline_commit"),
            "6bd3a3f52739d72f617eeafafa5f40465130935c",
            "suite_c.baseline_commit",
        )
        assert_equal(require_int(sc.get("restored_scripted_360_rev"), "suite_c.rev1"), 1, "suite_c.rev1")
        assert_equal(require_int(sc.get("restored_manual_700_rev"), "suite_c.rev2"), 2, "suite_c.rev2")
        assert_true(
            require_bool(sc.get("stale_rev0_rejected_409"), "suite_c.stale_rev0_rejected_409"),
            "suite_c.stale_rev0_rejected_409 is False",
        )
        assert_true(
            require_bool(sc.get("seal_and_old_checkpoints_zero_diff"), "suite_c.seal_and_old_checkpoints_zero_diff"),
            "suite_c.seal_and_old_checkpoints_zero_diff is False",
        )
        assert_equal(require_int(sc.get("new_save_appended_total"), "suite_c.new_save_total"), 3, "suite_c.new_saves")
        ws = require_dict(sc.get("ws_resync_from_zero"), "suite_c.ws_resync_from_zero")
        assert_equal(require_str(ws.get("sync_event"), "suite_c.ws.sync_event"), "reset", "suite_c.ws.sync_event")
        assert_equal(require_int(ws.get("keep_until"), "suite_c.ws.keep_until"), 0, "suite_c.ws.keep_until")
        assert_equal(require_int(ws.get("records_start"), "suite_c.ws.records_start"), 0, "suite_c.ws.records_start")
        return {"new_save_appended_total": 3}

    gate.run_required(
        "p11.cross_version_suite_c", "旧版（6bd3a3f）→候補版（de811a4）別プロセス復元・版間互換性", check_suite_c
    )

    # 9. Developer P1.1 probe re-execution on real ext4 (Standard)
    def check_dev_p11() -> dict[str, Any]:
        dp = store.load("ext4-dev-control-p11-Standard.json")
        assert_equal(require_str(dp.get("requested_route"), "dev_p11.requested_route"), "Standard", "dev_p11.route")
        assert_true(require_bool(dp.get("pass"), "dev_p11.pass"), "dev_p11.pass is False")
        syscalls = require_list(dp.get("bootstrap_syscalls"), "dev_p11.bootstrap_syscalls", non_empty=True)
        assert_equal(len(syscalls), 50, "dev_p11.bootstrap_syscalls count")
        for idx, sc in enumerate(syscalls):
            sdict = require_dict(sc, f"dev_p11.bootstrap_syscalls[{idx}]")
            assert_true(
                require_bool(sdict.get("pass"), f"dev_p11.bootstrap_syscalls[{idx}].pass"),
                f"dev_p11.bootstrap_syscalls[{idx}] failed",
            )
        for sec in ("publication_sigkill_and_contender", "bootstrap_sigkill_and_contender"):
            blk = require_dict(dp.get(sec), f"dev_p11.{sec}")
            assert_true(require_bool(blk.get("pass"), f"dev_p11.{sec}.pass"), f"dev_p11.{sec}.pass is False")
            paths = require_dict(blk.get("execution_paths"), f"dev_p11.{sec}.execution_paths")
            assert_equal(paths, {"core": "Standard", "phase2": "Standard"}, f"dev_p11.{sec}.execution_paths")
            checks = require_dict(blk.get("checks"), f"dev_p11.{sec}.checks", non_empty=True)
            for ck, cv in checks.items():
                assert_true(require_bool(cv, f"dev_p11.{sec}.checks.{ck}"), f"dev_p11.{sec}.checks.{ck} is False")
        summary_cache["dev_p11"] = dp
        return {"bootstrap_syscalls_passed": 50}

    gate.run_required(
        "p11.dev_probe_standard", "開発者 control_p11_probe（Standard・実 ext4）50/50 境界再実行", check_dev_p11
    )

    # 10. Developer-submitted Optimized record internal consistency check (not counted as auditor Optimized run)
    def check_dev_opt_record() -> dict[str, Any]:
        rel_path = dev_opt_dir / "release-probe-Optimized.json"
        cr_path = dev_opt_dir / "crash-Optimized.json"
        rel = store.load_path(rel_path, label="release-probe-Optimized.json")
        cr = store.load_path(cr_path, label="crash-Optimized.json")
        assert_true(require_bool(rel.get("pass"), "dev_opt_release.pass"), "dev_opt_release.pass is False")
        syscalls = require_list(rel.get("bootstrap_syscalls"), "dev_opt_release.bootstrap_syscalls", non_empty=True)
        assert_equal(len(syscalls), 50, "dev_opt_release.bootstrap_syscalls count")
        for idx, sc in enumerate(syscalls):
            assert_true(
                require_bool(require_dict(sc, f"dev_opt_sc[{idx}]").get("pass"), f"dev_opt_sc[{idx}].pass"),
                f"dev_opt_release bootstrap_syscalls[{idx}] failed",
            )
        for sec in ("publication_sigkill_and_contender", "bootstrap_sigkill_and_contender"):
            blk = require_dict(rel.get(sec), f"dev_opt_release.{sec}")
            assert_true(require_bool(blk.get("pass"), f"dev_opt_release.{sec}.pass"), f"dev_opt_release.{sec} failed")
            assert_equal(
                require_dict(blk.get("execution_paths"), f"dev_opt_release.{sec}.paths"),
                {"core": "Optimized", "phase2": "Optimized"},
                f"dev_opt_release.{sec}.execution_paths",
            )
        variants = require_dict(cr.get("variants"), "dev_opt_crash.variants", non_empty=True)
        total_images = sum(
            require_int(require_dict(v, f"dev_opt_crash.{k}").get("images"), f"dev_opt_crash.{k}.images")
            for k, v in variants.items()
        )
        unhealthy = sum(
            require_int(
                require_dict(v, f"dev_opt_crash.{k}").get("unhealthy_uncommitted"), f"dev_opt_crash.{k}.unhealthy"
            )
            for k, v in variants.items()
        )
        failures = require_list(cr.get("failures"), "dev_opt_crash.failures")
        assert_equal(total_images, 1653, "dev_opt_crash.total_images")
        assert_equal(unhealthy, 0, "dev_opt_crash.unhealthy_uncommitted")
        assert_equal(len(failures), 0, "dev_opt_crash.failures")
        summary_cache["dev_opt"] = {
            "rel_path": rel_path,
            "cr_path": cr_path,
            "rel": rel,
            "cr": cr,
        }
        return {"bootstrap_syscalls": "50/50", "crash_images_total": total_images}

    gate.run_required(
        "p11.dev_optimized_record_consistency",
        "開発者提出 EPYC 実 Optimized 記録の内部整合確認（独立実行合格には不算入）",
        check_dev_opt_record,
    )

    # 11-14. D-33 probes: R01, R02, R03, D33-A01 rootmove
    def check_r01() -> dict[str, Any]:
        r01 = store.load("ext4-r01-Standard.json")
        s = require_dict(r01.get("summary"), "r01.summary")
        assert_equal(require_int(s.get("cases"), "r01.cases"), 4, "r01.summary.cases")
        assert_equal(require_int(s.get("passed"), "r01.passed"), 4, "r01.summary.passed")
        results = require_dict(r01.get("results"), "r01.results", non_empty=True)
        assert_equal(len(results), 4, "r01.results count")
        for ck, cv in results.items():
            cdict = require_dict(cv, f"r01.results.{ck}")
            assert_true(require_bool(cdict.get("pass"), f"r01.results.{ck}.pass"), f"r01.results.{ck} failed")
        summary_cache["r01"] = r01
        return {"passed": 4}

    gate.run_required("p11.d33_r01", "D-33 R01 実体の親 fsync EIO と別名付替え（4/4）", check_r01)

    def check_r02() -> dict[str, Any]:
        r02 = store.load("ext4-r02-Standard.json")
        s = require_dict(r02.get("summary"), "r02.summary")
        assert_equal(require_int(s.get("boundaries"), "r02.boundaries"), 10, "r02.summary.boundaries")
        assert_equal(require_int(s.get("passed"), "r02.passed"), 10, "r02.summary.passed")
        results = require_list(r02.get("results"), "r02.results", non_empty=True)
        assert_equal(len(results), 10, "r02.results count")
        for idx, item in enumerate(results):
            idict = require_dict(item, f"r02.results[{idx}]")
            jd = require_dict(idict.get("judgement"), f"r02.results[{idx}].judgement")
            assert_true(
                require_bool(jd.get("pass"), f"r02.results[{idx}].judgement.pass"),
                f"r02.results[{idx}] failed",
            )
            jchecks = require_dict(jd.get("checks"), f"r02.results[{idx}].judgement.checks", non_empty=True)
            for ck, cv in jchecks.items():
                assert_true(require_bool(cv, f"r02[{idx}].checks.{ck}"), f"r02[{idx}].checks.{ck} is False")
        summary_cache["r02"] = r02
        return {"passed": 10}

    gate.run_required("p11.d33_r02", "D-33 R02 公開 10 境界の未確定非表示と回復（10/10）", check_r02)

    def check_r03() -> dict[str, Any]:
        r03 = store.load("ext4-r03-Standard.json")
        assert_true(require_bool(r03.get("pass"), "r03.pass"), "r03.pass is False")
        same = require_dict(r03.get("same_as_real_path"), "r03.same_as_real_path", non_empty=True)
        modes = ("real", "alias_same_parent", "alias_other_parent")
        assert_equal(set(same.keys()), set(modes), "r03.same_as_real_path keys")
        for m in modes:
            assert_true(require_bool(same.get(m), f"r03.same_as_real_path.{m}"), f"r03.same_as_real_path.{m} is False")
        checks = require_dict(r03.get("checks"), "r03.checks", non_empty=True)
        for m in modes:
            mc = require_dict(checks.get(m), f"r03.checks.{m}", non_empty=True)
            for ck, cv in mc.items():
                assert_true(require_bool(cv, f"r03.checks.{m}.{ck}"), f"r03.checks.{m}.{ck} is False")
        summary_cache["r03"] = r03
        return {"modes_verified": 3}

    gate.run_required("p11.d33_r03", "D-33 R03 実体パス・同親別名・別親別名の意味論一致", check_r03)

    def check_rootmove() -> dict[str, Any]:
        rm = store.load("ext4-rootmove-Standard.json")
        modes = ("idle", "play", "seek", "seek_scripted")
        assert_equal(set(rm.keys()), set(modes), "rootmove modes")
        for m in modes:
            md = require_dict(rm.get(m), f"rootmove.{m}")
            assert_true(require_bool(md.get("pass"), f"rootmove.{m}.pass"), f"rootmove.{m}.pass is False")
            assert_equal(
                require_bool(md.get("configured_path_recreated"), f"rootmove.{m}.configured_path_recreated"),
                False,
                f"rootmove.{m}.configured_path_recreated",
            )
            assert_equal(
                len(require_list(md.get("writes_to_configured_path_after_move"), f"rootmove.{m}.writes_after_move")),
                0,
                f"rootmove.{m}.writes_to_configured_path_after_move",
            )
        summary_cache["rootmove"] = rm
        return {"modes_passed": 4}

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
        )
        summary_cache["pr17"] = p17
        return {"cases_passed": 3}

    gate.run_required("p11.historical_pr17", "PR #17 固定台帳耐久性プローブ（3/3）", check_pr17)

    # 18. CP1 fault injection harness (15/15 + real kernel tmpfs ENOSPC)
    def check_cp1_fault() -> dict[str, Any]:
        df = store.load("ext4-cp1-fault-Standard.json")
        bfs = require_str(df.get("backing_filesystem"), "cp1_fault.backing_filesystem")
        assert_true("ext4" in bfs, f"cp1_fault.backing_filesystem must be ext4, got {bfs!r}")
        assert_true(require_bool(df.get("all_passed"), "cp1_fault.all_passed"), "cp1_fault.all_passed is False")
        cases = require_list(df.get("boundary_fault_cases"), "cp1_fault.boundary_fault_cases", non_empty=True)
        assert_equal(len(cases), 15, "cp1_fault.boundary_fault_cases count")
        for idx, c in enumerate(cases):
            cd = require_dict(c, f"cp1_fault.boundary_fault_cases[{idx}]")
            assert_true(
                require_bool(cd.get("passed"), f"cp1_fault.boundary_fault_cases[{idx}].passed"),
                f"cp1_fault boundary case {cd.get('case', idx)} failed",
            )
        tmpfs = require_dict(df.get("real_kernel_tmpfs_enospc"), "cp1_fault.real_kernel_tmpfs_enospc")
        assert_true(require_bool(tmpfs.get("supported"), "cp1_fault.tmpfs.supported"), "tmpfs ENOSPC not supported")
        assert_true(require_bool(tmpfs.get("ok"), "cp1_fault.tmpfs.ok"), "tmpfs ENOSPC failed")
        assert_equal(require_int(tmpfs.get("enospc_status"), "cp1_fault.tmpfs.enospc_status"), 503, "tmpfs status")
        vps = require_dict(df.get("volatile_power_loss_simulation"), "cp1_fault.volatile_power_loss_simulation")
        assert_equal(
            require_int(vps.get("crash_images_evaluated"), "cp1_fault.vps.crash_images_evaluated"),
            644,
            "cp1_fault.vps.crash_images_evaluated",
        )
        assert_equal(
            require_int(vps.get("committed_milestones_verified"), "cp1_fault.vps.committed_milestones_verified"),
            3,
            "cp1_fault.vps.committed_milestones_verified",
        )
        summary_cache["dev_fault"] = df
        return {"boundary_cases": "15/15", "enospc_status": 503}

    gate.run_required(
        "p11.cp1_fault_injection", "Control-P1 障害注入ハーネス（15/15＋実カーネル tmpfs ENOSPC）", check_cp1_fault
    )

    # 19. CP1 concurrency harness (7/7)
    def check_cp1_conc() -> dict[str, Any]:
        dc = store.load("ext4-cp1-conc-Standard.json")
        bfs = require_str(dc.get("backing_filesystem"), "cp1_conc.backing_filesystem")
        assert_true("ext4" in bfs, f"cp1_conc.backing_filesystem must be ext4, got {bfs!r}")
        assert_true(require_bool(dc.get("all_passed"), "cp1_conc.all_passed"), "cp1_conc.all_passed is False")
        cases = require_list(dc.get("concurrency_cases"), "cp1_conc.concurrency_cases", non_empty=True)
        assert_equal(len(cases), 7, "cp1_conc.concurrency_cases count")
        for idx, c in enumerate(cases):
            cd = require_dict(c, f"cp1_conc.concurrency_cases[{idx}]")
            assert_true(
                require_bool(cd.get("passed"), f"cp1_conc.concurrency_cases[{idx}].passed"),
                f"cp1_conc case {cd.get('case', idx)} failed",
            )
        summary_cache["dev_conc"] = dc
        return {"concurrency_cases": "7/7"}

    gate.run_required("p11.cp1_concurrency", "Control-P1 プロセス間排他ハーネス（7/7）", check_cp1_conc)

    # 20. State machine scan (130 transitions, 0 failures)
    def check_state_scan() -> dict[str, Any]:
        ss = store.load("ext4-state-Standard.json")
        routes = require_dict(ss.get("routes"), "state_scan.routes")
        counts = require_dict(ss.get("counts"), "state_scan.counts")
        transitions = require_int(counts.get("transitions"), "state_scan.counts.transitions", min_value=0)
        neg = require_int(
            counts.get("negative_mutations_refused"), "state_scan.counts.negative_mutations_refused", min_value=0
        )
        fc = require_int(
            counts.get("revision_fail_closed_verified"), "state_scan.counts.revision_fail_closed_verified", min_value=0
        )
        failures = require_list(ss.get("failures"), "state_scan.failures")
        summary_cache["state_scan"] = ss
        assert_equal(routes, {"core": "Standard", "phase2": "Standard"}, "state_scan.routes")
        assert_equal(transitions, 130, "state_scan.counts.transitions")
        assert_equal(neg, 6, "state_scan.counts.negative_mutations_refused")
        assert_equal(fc, 4, "state_scan.counts.revision_fail_closed_verified")
        assert_equal(len(failures), 0, "state_scan.failures count")
        return {"transitions": transitions, "failures": len(failures)}

    gate.run_required("p11.state_machine_scan", "状態機械走査（130 遷移・失敗 0）", check_state_scan)

    # 21. Concurrent publication (forward_seek + play_batch)
    def check_concurrent_pub() -> dict[str, Any]:
        cp = store.load("ext4-concurrent-Standard.json")
        assert_equal(require_str(cp.get("route"), "concurrent.route"), "Standard", "concurrent.route")
        cases = require_dict(cp.get("cases"), "concurrent.cases", non_empty=True)
        assert_equal(set(cases.keys()), {"forward_seek", "play_batch"}, "concurrent.cases keys")
        for ck in ("forward_seek", "play_batch"):
            cd = require_dict(cases.get(ck), f"concurrent.cases.{ck}")
            assert_true(require_bool(cd.get("pass"), f"concurrent.cases.{ck}.pass"), f"concurrent.cases.{ck} failed")
            assert_equal(
                require_dict(cd.get("execution_paths"), f"concurrent.cases.{ck}.paths"),
                {"core": "Standard", "phase2": "Standard"},
                f"concurrent.cases.{ck}.execution_paths",
            )
        summary_cache["concurrent"] = cp
        return {"cases_passed": 2}

    gate.run_required(
        "p11.concurrent_publication", "並行公開アトミック性（forward_seek / play_batch）", check_concurrent_pub
    )

    # 22. Numeric oracle (7 scenarios, 92,445 checks, 0 mismatches)
    def check_matrix() -> dict[str, Any]:
        mx = store.load("ext4-matrix-Standard.json")
        assert_equal(require_str(mx.get("route"), "matrix.route"), "Standard", "matrix.route")
        scenarios = require_dict(mx.get("scenarios"), "matrix.scenarios", non_empty=True)
        assert_equal(set(scenarios.keys()), set(EXPECTED_SYNTHETIC_SCENARIOS), "matrix.scenarios keys")
        cand_total = 0
        base_total = 0
        mismatches_total = 0
        for sname, sbody in scenarios.items():
            sd = require_dict(sbody, f"matrix.scenarios.{sname}")
            for side in ("baseline", "candidate"):
                side_d = require_dict(sd.get(side), f"matrix.scenarios.{sname}.{side}")
                checks_d = require_dict(side_d.get("checks"), f"matrix.{sname}.{side}.checks", non_empty=True)
                side_checks = sum(
                    require_int(v, f"matrix.{sname}.{side}.checks.{k}", min_value=0) for k, v in checks_d.items()
                )
                if side == "candidate":
                    cand_total += side_checks
                else:
                    base_total += side_checks
                mm = require_dict(side_d.get("mismatches"), f"matrix.{sname}.{side}.mismatches")
                mismatches_total += sum(
                    require_int(v, f"matrix.{sname}.{side}.mm.{k}", min_value=0) for k, v in mm.items()
                )
        stage2 = require_list(mx.get("stage2"), "matrix.stage2", non_empty=True)
        summary_cache["matrix"] = mx
        assert_equal(cand_total, 92445, "matrix candidate comparisons_total")
        assert_equal(base_total, 92445, "matrix baseline comparisons_total")
        assert_equal(mismatches_total, 0, "matrix mismatches_total")
        assert_equal(len(stage2), 6, "matrix stage2 rows")
        return {"comparisons_total": cand_total, "mismatches": mismatches_total}

    gate.run_required("p11.numeric_oracle", "合成 7 シナリオ数値オラクル（92,445 比較・不一致 0）", check_matrix)

    # 23. Chromium 7 scenarios
    def check_browser() -> dict[str, Any]:
        br = store.load("ext4-browser-Standard.json")
        assert_equal(require_str(br.get("route"), "browser.route"), "Standard", "browser.route")
        bver = require_str(br.get("browser"), "browser.browser")
        scenarios = require_dict(br.get("scenarios"), "browser.scenarios", non_empty=True)
        assert_equal(set(scenarios.keys()), set(EXPECTED_SYNTHETIC_SCENARIOS), "browser.scenarios keys")
        for sname, sbody in scenarios.items():
            sd = require_dict(sbody, f"browser.scenarios.{sname}")
            assert_true(
                require_bool(sd.get("websocket_matches_rest"), f"browser.{sname}.websocket_matches_rest"),
                f"browser.{sname}.websocket_matches_rest is False",
            )
        errors = require_list(br.get("errors"), "browser.errors")
        stage2 = require_list(br.get("stage2"), "browser.stage2", non_empty=True)
        assert_equal(len(errors), 0, "browser.errors count")
        assert_equal(len(stage2), 6, "browser.stage2 rows")
        summary_cache["browser"] = br
        return {"browser": bver, "scenarios_passed": 7}

    gate.run_required(
        "p11.chromium_7_scenarios", "実 Chromium 7 シナリオ UI／WebSocket 照合（エラー 0）", check_browser
    )

    # 24-25. Stop screens (MISSING & STORAGE_LOCKED)
    def check_stop_missing() -> dict[str, Any]:
        sm = store.load("ext4-stop-missing-Standard.json")
        paths = require_dict(sm.get("actual_seed_paths"), "stop_missing.actual_seed_paths")
        assert_equal(paths, {"core": "Standard", "phase2": "Standard"}, "stop_missing.actual_seed_paths")
        st = require_dict(sm.get("status"), "stop_missing.status")
        assert_equal(require_bool(st.get("healthy"), "stop_missing.status.healthy"), False, "stop_missing.healthy")
        assert_equal(require_str(st.get("status"), "stop_missing.status.status"), "MISSING", "stop_missing.status")
        br = require_dict(sm.get("browser"), "stop_missing.browser")
        assert_equal(require_int(br.get("outbound_posts"), "stop_missing.browser.outbound_posts"), 0, "outbound_posts")
        assert_equal(require_str(br.get("role"), "stop_missing.browser.role"), "alert", "stop_missing.browser.role")
        assert_true(
            require_bool(sm.get("same_storage_tree_after_chromium"), "stop_missing.same_storage_tree_after_chromium"),
            "stop_missing.same_storage_tree_after_chromium is False",
        )
        summary_cache["stop_missing"] = sm
        return {"status": "MISSING", "outbound_posts": 0}

    gate.run_required(
        "p11.stop_missing_chromium", "MISSING 停止画面の実 Chromium 無変更（POST 0 件・差分ゼロ）", check_stop_missing
    )

    def check_stop_locked() -> dict[str, Any]:
        sl = store.load("ext4-stop-locked-Standard.json")
        assert_true(require_bool(sl.get("pass"), "stop_locked.pass"), "stop_locked.pass is False")
        assert_equal(require_int(sl.get("stop_cjs_exit"), "stop_locked.stop_cjs_exit"), 0, "stop_locked.stop_cjs_exit")
        crs = require_dict(sl.get("contender_revision_state"), "stop_locked.contender_revision_state")
        assert_equal(require_bool(crs.get("healthy"), "stop_locked.healthy"), False, "stop_locked.healthy")
        assert_equal(require_str(crs.get("status"), "stop_locked.status"), "STORAGE_LOCKED", "stop_locked.status")
        out = require_dict(sl.get("stop_cjs_stdout"), "stop_locked.stop_cjs_stdout")
        assert_equal(require_int(out.get("outbound_posts"), "stop_locked.outbound_posts"), 0, "outbound_posts")
        diff = require_list(sl.get("storage_diff_after_browser"), "stop_locked.storage_diff_after_browser")
        assert_equal(len(diff), 0, "stop_locked.storage_diff_after_browser")
        owner = require_dict(sl.get("owner_still_lists"), "stop_locked.owner_still_lists")
        assert_true(
            require_bool(owner.get("revision_healthy"), "stop_locked.owner_still_lists.revision_healthy"),
            "stop_locked.owner_still_lists.revision_healthy is False",
        )
        summary_cache["stop_locked"] = sl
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
            assert_equal(require_str(st.get("wheel_sha256"), "static.wheel_sha256"), EXPECTED_WHEEL_SHA256, "wheel_sha")
            assert_true(require_bool(st.get("wheel_sha256_matches_pin"), "static.wheel_pin"), "wheel_pin is False")
            assert_equal(
                require_int(st.get("installed_wheel_files_verified"), "static.wheel_files"),
                EXPECTED_WHEEL_FILES_COUNT,
                "static.installed_wheel_files_verified",
            )
            assert_true(
                require_bool(st.get("frozen_boundaries_zero_diff"), "static.frozen_boundaries_zero_diff"),
                "static.frozen_boundaries_zero_diff is False",
            )
            bp = require_int(st.get("backend_pytest_total_passed"), "static.backend_pytest_total_passed", min_value=0)
            assert_true(bp >= 146, f"static.backend_pytest_total_passed expected >= 146, got {bp}")
            fv = require_int(st.get("frontend_vitest_passed"), "static.frontend_vitest_passed")
            assert_equal(fv, 7, "static.frontend_vitest_passed")
            assert_equal(require_str(st.get("frontend_build"), "static.frontend_build"), "passed", "frontend_build")
            pip_c = require_str(st.get("pip_check"), "static.pip_check")
            assert_true("No broken requirements" in pip_c, f"pip_check unexpected: {pip_c!r}")
            ruff_c = require_str(st.get("ruff_backend_and_audit"), "static.ruff_backend_and_audit")
            assert_true("All checks passed" in ruff_c, f"ruff unexpected: {ruff_c!r}")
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

    # Route coverage & unexecuted / out-of-scope separation
    if "Standard" in required_routes and not all(
        c.status == "PASS" for c in gate.outcomes if c.check_id in {"p11.numeric_oracle", "p11.state_machine_scan"}
    ):
        # Already captured by individual required checks above.
        pass

    gate.add_unexecuted(
        "p11.real_optimized_route",
        "実 Optimized 演算経路の監査ホスト上での独立再実行",
        (
            "監査ホスト Intel Xeon は実 Optimized 非適格のため未実行"
            "（Standard フォールバックは合格不計上；開発者提出 AMD EPYC 9V74 記録の内部整合のみ確認）"
        ),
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

    approved_scope = (
        "Control-P1.1 永続化・排他差分（Standard 演算経路 ＋ 実 ext4（/dev/vda）＋ カーネル tmpfs 実 ENOSPC；"
        "実 Optimized 独立実行・物理電源断を除く"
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
        approved_routes=["Standard"],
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
                    "independently_executed": "matrix" in summary_cache and "state_scan" in summary_cache,
                },
                "Optimized_requested_on_this_host": {
                    "core": "Standard",
                    "phase2": "Standard",
                    "independently_executed": False,
                    "note": (
                        "Host Intel Xeon is ineligible for real Optimized; "
                        "fallback to Standard is NOT counted as Optimized pass."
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
                    "release_probe_sha256": sha256_path(dev_opt["rel_path"]),
                    "crash_probe_sha256": sha256_path(dev_opt["cr_path"]),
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
            raw_findings = json.loads(args.findings_json.read_text(encoding="utf-8"))
            findings_override = require_dict(raw_findings, "findings_json")
        except (OSError, json.JSONDecodeError, EvidenceSchemaError) as exc:
            dest = args.out_evidence_json.resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            err_doc = {
                "verdict": {
                    "overall": "INDETERMINATE",
                    "exit_code": 2,
                    "derived_from_raw_evidence": True,
                    "scope": "承認なし（INDETERMINATE）",
                    "approved_routes": [],
                    "summary": f"findings-json の読込または型検証に失敗: {exc}",
                }
            }
            dest.write_text(json.dumps(err_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(json.dumps({"written": str(dest), "verdict": "INDETERMINATE", "exit_code": 2}))
            return 2

    evidence, exit_code = evaluate_p11(
        args.raw_dir.resolve(),
        required_routes=required_routes,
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
        except (OSError, json.JSONDecodeError) as exc:
            evidence["historical_comparison_error"] = str(exc)
            exit_code = max(exit_code, 2)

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
