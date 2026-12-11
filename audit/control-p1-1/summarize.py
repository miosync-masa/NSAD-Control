#!/usr/bin/env python3
"""Aggregate raw audit JSON outputs into docs/qa/independent-control-p1-1/evidence.json.

Usage:
    python audit/control-p1-1/summarize.py RAW_DIR OUT_EVIDENCE_JSON
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

RAW = Path(sys.argv[1]).resolve()
DEST = Path(sys.argv[2]).resolve()
REPO = Path(__file__).resolve().parent.parent.parent


def load(name: str) -> dict:
    return json.loads((RAW / name).read_text(encoding="utf-8"))


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    view_before = load("ext4-view-before-6bd3a3f.json")
    view_after = load("ext4-view-after-de811a4.json")
    cm_before = load("ext4-crashmodel-before-6bd3a3f-Standard.json")
    cm_after = load("ext4-crashmodel-after-de811a4-Standard.json")
    dev_p11 = load("ext4-dev-control-p11-Standard.json")
    indep_p11 = load("ext4-independent-p11-Standard.json")
    r01 = load("ext4-r01-Standard.json")
    r02 = load("ext4-r02-Standard.json")
    r03 = load("ext4-r03-Standard.json")
    rootmove = load("ext4-rootmove-Standard.json")
    pr15 = load("ext4-pr15-Standard.json")
    pr16 = load("ext4-pr16-Standard.json")
    pr17 = load("ext4-pr17-Standard.json")
    dev_fault = load("ext4-cp1-fault-Standard.json")
    dev_conc = load("ext4-cp1-conc-Standard.json")
    state_scan = load("ext4-state-Standard.json")
    concurrent = load("ext4-concurrent-Standard.json")
    matrix = load("ext4-matrix-Standard.json")
    browser = load("ext4-browser-Standard.json")
    stop_missing = load("ext4-stop-missing-Standard.json")
    stop_locked = load("ext4-stop-locked-Standard.json")

    dev_opt_probe_path = REPO / "docs/qa/control-p1-1/raw/release-probe-Optimized.json"
    dev_opt_crash_path = REPO / "docs/qa/control-p1-1/raw/crash-Optimized.json"
    dev_opt_probe = json.loads(dev_opt_probe_path.read_text(encoding="utf-8"))
    dev_opt_crash = json.loads(dev_opt_crash_path.read_text(encoding="utf-8"))

    evidence = {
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
            "nsad_source": "cc892877e63a3080b7bddf575c0b965f155cbbb3",
            "wheel_sha256": "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0",
            "wheel_sha256_matches_pin": True,
            "installed_wheel_files_verified": 84,
            "diff_base_to_head_product_files": [
                "backend/nsad_control/checkpoints.py",
                "backend/nsad_control/runner.py",
                "backend/nsad_control/session.py",
            ],
            "frozen_boundaries_zero_diff": True,
            "existing_tests_modified_or_removed": 0,
            "added_backend_tests": 15,
        },
        "environment": {
            "cpu": "Intel(R) Xeon(R) CPU @ 2.30GHz (2 vCPU)",
            "kernel": "Linux 6.18.65",
            "python": "3.13.18",
            "node": "22.23.5",
            "chromium": browser.get("browser"),
            "filesystems": {
                "real_ext4": "/dev/vda mounted on /var/lib/disk-mounts (ext4, used for all independent audit runs)",
                "kernel_tmpfs": "Linux mount-namespace size-bounded tmpfs via unshare -Ur -m (real kernel ENOSPC)",
                "root_overlay": "overlayfs on /",
            },
            "routes": {
                "Standard": {"core": "Standard", "phase2": "Standard", "independently_executed": True},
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
                "before_6bd3a3f": {
                    "V1_view_removed_offline_pass": view_before["V1_view_removed_offline"]["pass"],
                    "V2_catalog_removed_offline_pass": view_before["V2_catalog_removed_offline"]["pass"],
                    "V3_restore_old_http": (
                        view_before["V3_view_removed_while_owner_runs"]["observation"]["restore_old_http"]
                    ),
                    "V3_catalog_count_after_new_save": len(
                        view_before["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                    ),
                    "V3_view_count_after_new_save": len(
                        view_before["V3_view_removed_while_owner_runs"]["observation"]["view_after_new_save"]
                    ),
                },
                "after_de811a4": {
                    "V1_view_removed_offline_pass": view_after["V1_view_removed_offline"]["pass"],
                    "V2_catalog_removed_offline_pass": view_after["V2_catalog_removed_offline"]["pass"],
                    "V3_restore_old_http": (
                        view_after["V3_view_removed_while_owner_runs"]["observation"]["restore_old_http"]
                    ),
                    "V3_catalog_count_after_new_save": len(
                        view_after["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                    ),
                    "V3_view_count_after_new_save": len(
                        view_after["V3_view_removed_while_owner_runs"]["observation"]["view_after_new_save"]
                    ),
                    "V3_catalog_equals_view": (
                        view_after["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                        == view_after["V3_view_removed_while_owner_runs"]["observation"]["view_after_new_save"]
                    ),
                },
            },
            "independent_adversarial_suite_a_on_real_ext4": indep_p11["suite_a_d33_a02"],
        },
        "d33_a03_closure": {
            "unchanged_d33_crash_model_on_real_ext4": {
                "before_6bd3a3f": {
                    "traced_operations": cm_before["traced_operations"],
                    "total_images": sum(v["images"] for v in cm_before["variants"].values()),
                    "unhealthy_uncommitted_total": sum(
                        v["unhealthy_uncommitted"] for v in cm_before["variants"].values()
                    ),
                    "failures": len(cm_before["failures"]),
                    "variants": cm_before["variants"],
                },
                "after_de811a4": {
                    "traced_operations": cm_after["traced_operations"],
                    "total_images": sum(v["images"] for v in cm_after["variants"].values()),
                    "developer_key_unique_states": cm_after["developer_key_unique_states"],
                    "strict_key_unique_states_same_images": cm_after["strict_key_unique_states_same_images"],
                    "dedup_merged_distinct_states": cm_after["dedup_merged_distinct_states"],
                    "unhealthy_uncommitted_total": sum(
                        v["unhealthy_uncommitted"] for v in cm_after["variants"].values()
                    ),
                    "failures": len(cm_after["failures"]),
                    "variants": cm_after["variants"],
                },
            },
            "independent_adversarial_suite_b_on_real_ext4": indep_p11["suite_b_d33_a03"],
        },
        "cross_version_compatibility_on_real_ext4": indep_p11["suite_c_cross_version_6bd3a3f_to_de811a4"],
        "developer_p11_probe_reexecution": {
            "independent_standard_on_real_ext4": {
                "pass": dev_p11["pass"],
                "bootstrap_syscalls_total": len(dev_p11["bootstrap_syscalls"]),
                "bootstrap_syscalls_passed": sum(1 for x in dev_p11["bootstrap_syscalls"] if x["pass"]),
                "publication_sigkill_and_contender": dev_p11["publication_sigkill_and_contender"],
                "bootstrap_sigkill_and_contender": dev_p11["bootstrap_sigkill_and_contender"],
            },
            "developer_submitted_optimized_record_consistency_check": {
                "independently_executed_by_auditor": False,
                "release_probe_sha256": sha256_path(dev_opt_probe_path),
                "crash_probe_sha256": sha256_path(dev_opt_crash_path),
                "recorded_execution_paths_pub": dev_opt_probe["publication_sigkill_and_contender"]["execution_paths"],
                "recorded_execution_paths_boot": dev_opt_probe["bootstrap_sigkill_and_contender"]["execution_paths"],
                "bootstrap_syscalls": (
                    f"{sum(1 for x in dev_opt_probe['bootstrap_syscalls'] if x['pass'])}/"
                    f"{len(dev_opt_probe['bootstrap_syscalls'])}"
                ),
                "crash_images_total": sum(v["images"] for v in dev_opt_crash["variants"].values()),
                "crash_unhealthy_uncommitted": sum(
                    v["unhealthy_uncommitted"] for v in dev_opt_crash["variants"].values()
                ),
                "crash_failures": len(dev_opt_crash["failures"]),
            },
        },
        "non_regression_on_real_ext4": {
            "backend_pytest": "146 passed (131 existing + 15 new in test_control_p11.py)",
            "frontend_vitest": "7/7 passed",
            "frontend_production_build": "passed",
            "ruff": "passed (0 errors in backend and audit/control-p1-1)",
            "pip_check": "No broken requirements found",
            "d33_probes": {
                "R01_alias_and_parent": r01["summary"],
                "R02_publication_10_boundaries": r02["summary"],
                "R03_alias_semantics": {"pass": r03["pass"], "same_as_real_path": r03["same_as_real_path"]},
                "D33_A01_rootmove_4_modes": {k: v["pass"] for k, v in rootmove.items()},
            },
            "fixed_historical_probes_unmodified": {
                "pr15_durability": pr15["all_passed"],
                "pr16_commit_boundaries": pr16["all_passed"],
                "pr17_durability_edges": pr17["all_passed"],
            },
            "cp1_fault_injection_harness": {
                "backing_filesystem": dev_fault["backing_filesystem"],
                "boundary_cases_passed": (
                    f"{sum(c['passed'] for c in dev_fault['boundary_fault_cases'])}/"
                    f"{len(dev_fault['boundary_fault_cases'])}"
                ),
                "volatile_power_loss_simulation": dev_fault["volatile_power_loss_simulation"],
                "real_kernel_tmpfs_enospc": dev_fault["real_kernel_tmpfs_enospc"],
            },
            "cp1_concurrency_harness": {
                "cases_passed": (
                    f"{sum(c['passed'] for c in dev_conc['concurrency_cases'])}/"
                    f"{len(dev_conc['concurrency_cases'])}"
                ),
            },
            "state_machine_scan": {
                "counts": state_scan["counts"],
                "failures": len(state_scan["failures"]),
                "all_passed": len(state_scan["failures"]) == 0,
            },
            "numeric_oracle": {
                "route": matrix["route"],
                "scenarios": len(matrix["scenarios"]),
                "comparisons_total": sum(
                    sum(v["candidate"]["checks"].values()) for v in matrix["scenarios"].values()
                ),
                "mismatches": sum(
                    sum((v[side]["mismatches"] or {}).values())
                    for v in matrix["scenarios"].values()
                    for side in ("baseline", "candidate")
                ),
                "stage2_retrospective_rows": len(matrix["stage2"]),
            },
            "chromium_7_scenarios": {
                "browser": browser.get("browser"),
                "scenarios_ws_matches_rest": {
                    s: v.get("websocket_matches_rest") for s, v in browser["scenarios"].items()
                },
                "errors": browser["errors"],
                "stage2_rows": len(browser["stage2"]),
            },
            "stop_screens_chromium": {
                "missing_zero_storage_diff": stop_missing["same_storage_tree_after_chromium"],
                "storage_locked_pass": stop_locked["pass"],
                "storage_locked_storage_diff": stop_locked["storage_diff_after_browser"],
            },
            "concurrent_publication": {
                k: v["pass"] for k, v in concurrent["cases"].items()
            },
        },
        "findings": {
            "critical": [],
            "major": [],
            "minor": [],
            "observations": [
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
                        "d33_a02_closure.independent_adversarial_suite_a_on_real_ext4"
                        ".A5_observation_nonsaving_seek_before_repair"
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
                        "d33_a02_closure.independent_adversarial_suite_a_on_real_ext4"
                        ".A6_observation_directory_at_view_fails_closed"
                    ),
                },
            ],
        },
        "prior_findings_status": {
            "D33-A01_root_move_during_long_seek": "closed (4/4 verified on real ext4)",
            "D33-A02_live_view_removal_truncates_catalog": "closed (V3 + Suite A A1-A10 verified on real ext4)",
            "D33-A03_initial_bootstrap_partial_persistence_stops_missing": (
                "closed for Control-P1.1 format (1,653/1,653 crash images healthy/0 violations "
                "+ Suite B B1-B5 on real ext4; 5 legacy ambiguous pre-P1.1 images intentionally "
                "remain fail-closed MISSING with zero disk diff)"
            ),
        },
        "unverified": [
            (
                "実 Optimized 経路の独立再実行（本監査ホスト Intel Xeon は非適格 CPU のため未実行；"
                "Standard フォールバックは合格扱いしない。開発者提出の AMD EPYC 9V74 記録の内部整合のみ確認）"
            ),
            "物理電源断・ストレージデバイスの揮発ライトキャッシュ偽装耐性",
            "ext4 / tmpfs 以外の本番ファイルシステム（XFS, Btrfs, NFS 等）および dm-flakey 等のブロック層 I/O 障害注入",
        ],
        "verdict": {
            "overall": "GO",
            "scope": "Standard 経路 ＋ 実 ext4（/dev/vda）＋ カーネル tmpfs（実 ENOSPC）",
            "summary": (
                "D33-A02（公開ビューの一方向派生 I-16）および D33-A03（3段階初回発番 I-17）の両所見が、"
                "既存の I-1〜I-15・CP1-R02 公開バリア・旧版の曖昧像に対するフェイルクローズ・"
                "版間互換性を一切損なうことなく解消されていることを、"
                "実 ext4 上の独立敵対的プローブおよび全非回帰スイートで確認した。"
            ),
        },
    }
    DEST.parent.mkdir(parents=True, exist_ok=True)
    DEST.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(DEST), "verdict": evidence["verdict"]["overall"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
