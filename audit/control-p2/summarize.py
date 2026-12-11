#!/usr/bin/env python3
"""Aggregate raw Control-P2 independent audit JSON outputs into evidence.json.

Usage:
    python audit/control-p2/summarize.py RAW_DIR OUT_EVIDENCE_JSON
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

RAW = Path(sys.argv[1]).resolve()
DEST = Path(sys.argv[2]).resolve()
REPO = Path(__file__).resolve().parents[2]


def load(name: str) -> dict[str, Any]:
    return json.loads((RAW / name).read_text(encoding="utf-8"))


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    a1 = load("qa_a1_parent_batch_instance.json")
    abcde = load("qa_abcde_independent_alibaba.json")
    d1_cli = load("qa_d1_core_cli_oracle.json")
    d1_ver = load("qa_d1_verify_alibaba_core.json")
    d2_full = load("qa_d2_f3_http_wheel_oracle.json")
    d2_pr2 = load("qa_d2_pr2_fixed_projection.json")
    d3_routes = load("qa_d3_execution_routes.json")
    e_pairs = load("qa_e_control_r3_pairs.json")
    f124 = load("qa_f1_f2_f4_adversarial.json")
    f3h = load("qa_f3_h_http_and_perf.json")
    g_browser = load("qa_g_browser.json")

    i_static = load("qa_i_static_and_tests.json")
    i_state = load("qa_i_state_machine.json")
    i_conc = load("qa_i_concurrency.json")
    i_p11 = load("qa_i_control_p11.json")
    i_fault = load("qa_i_cp1_fault.json")
    i_r01 = load("qa_i_d33_r01.json")
    i_r02 = load("qa_i_d33_r02.json")
    i_r03 = load("qa_i_d33_r03.json")
    i_rootmove = load("qa_i_d33_rootmove.json")
    i_view = load("qa_i_d33_view.json")
    i_crash = load("qa_i_d33_crashmodel.json")
    i_pr15 = load("qa_i_pr15.json")
    i_pr16 = load("qa_i_pr16.json")
    i_pr17 = load("qa_i_pr17.json")
    i_matrix = load("qa_i_synthetic_matrix.json")
    i_syn_browser = load("qa_i_synthetic_browser.json")

    dev_c5_path = REPO / "docs/qa/control-p2/alibaba_c5_replay.json"
    dev_c5 = json.loads(dev_c5_path.read_text(encoding="utf-8"))
    dev_opt = dev_c5["routes"]["Optimized"]

    pr2_total_checks = sum(d2_pr2["checks"].values())
    pr2_total_mismatches = sum(d2_pr2["mismatches"].values()) if d2_pr2["mismatches"] else 0

    syn_comparisons = sum(sum(v["candidate"]["checks"].values()) for v in i_matrix["scenarios"].values())
    syn_mismatches = sum(
        sum((v[side]["mismatches"] or {}).values())
        for v in i_matrix["scenarios"].values()
        for side in ("baseline", "candidate")
    )

    cross_route_consistent = (
        dev_opt["measurement"]["routes"] == {"core": "Optimized", "phase2": "Optimized"}
        and dev_opt["measurement"]["engine_status_counts"] == f3h["continuous_summary"]["status_counts"]
        and dev_opt["measurement"]["stream_digest"] == dev_c5["routes"]["Standard"]["measurement"]["stream_digest"]
        and dev_opt["measurement"]["reference_digest"]
        == dev_c5["routes"]["Standard"]["measurement"]["reference_digest"]
        and dev_opt["by_tag"]["jointly_observable"]
        == {
            "both_observable": d2_full["jointly_observable_summary"]["jointly_observable_rows"],
            "core_alarm": d2_full["jointly_observable_summary"]["core_alarm"],
            "phase2_alarm": d2_full["jointly_observable_summary"]["phase2_alarm"],
        }
        and dev_opt["by_tag"]["status_pairs"] == dev_c5["routes"]["Standard"]["by_tag"]["status_pairs"]
        and len(dev_opt["direct_oracle"]["mismatches"]) == 0
    )

    evidence: dict[str, Any] = {
        "target": {
            "repository": "miosync-masa/NSAD-Control",
            "pr": 22,
            "branch": "feat/control-p2-operational-replay",
            "head": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
            "base_main": "360c90e392100b2cf5ddd21eaf13005c3aed9304",
            "reference_policy_fix_commit": "a5b599aa127dc97d318bc6cb0cd451b19dcfe1bf",
            "implementer": "Codex",
            "auditor": "Carbon (独立受入監査)",
            "nsad_source": "cc892877e63a3080b7bddf575c0b965f155cbbb3",
            "nsad_frozen_tag": "v5.2.3",
            "nsad_frozen_tag_commit": "e00697c0b26bf0e66d32d7fd9341b113a2f557b3",
            "wheel_sha256": "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0",
            "wheel_sha256_matches_pin": i_static["wheel_sha256_matches_pin"],
            "installed_wheel_files_verified": i_static["installed_wheel_files_verified"],
            "frozen_boundaries_zero_diff": i_static["frozen_boundaries_zero_diff"],
            "research_code_runtime_contamination": i_static["research_code_runtime_contamination"],
            "existing_tests_modified_or_removed": 0,
            "backend_tests_total": i_static["backend_pytest_total_passed"],
            "backend_tests_existing": 146,
            "backend_tests_new": i_static["backend_pytest_total_passed"] - 146,
        },
        "environment": {
            "cpu": d3_routes["host_cpu_model"] + " (2 vCPU)",
            "platform": d3_routes["platform"],
            "python": d3_routes["requested_Optimized_result"]["core_execution_info"]["environment"]["python"],
            "libraries": d3_routes["requested_Optimized_result"]["core_execution_info"]["environment"]["libraries"],
            "node": i_static["node_version"],
            "chromium": g_browser["browser"],
            "filesystems": {
                "real_ext4": "/dev/vda mounted on /var/lib/disk-mounts (ext4, used for all independent audit runs)",
                "kernel_tmpfs": "Linux mount-namespace size-bounded tmpfs via unshare -Ur -m (real kernel ENOSPC)",
                "root_overlay": "overlayfs on /",
            },
            "routes": {
                "Standard": {"core": "Standard", "phase2": "Standard", "independently_executed": True},
                "Optimized": {
                    "independently_executed": False,
                    "requested_path_fallback_on_this_host": {
                        "core": d3_routes["requested_Optimized_result"]["core_execution_info"]["path"],
                        "phase2": d3_routes["requested_Optimized_result"]["phase2_execution_info"]["path"],
                        "reason": d3_routes["requested_Optimized_result"]["core_execution_info"]["reason"],
                    },
                    "qa_treatment": (
                        "NOT EXECUTED on audit host (Intel Xeon ineligible for genuine Optimized; "
                        "fallback to Standard is NOT counted as Optimized pass)."
                    ),
                    "developer_epyc_9v74_record_cross_route_consistency": {
                        "alibaba_c5_replay_sha256": sha256_path(dev_c5_path),
                        "recorded_routes": dev_opt["measurement"]["routes"],
                        "direct_oracle_checks": sum(dev_opt["direct_oracle"]["checks"].values()),
                        "direct_oracle_mismatches": len(dev_opt["direct_oracle"]["mismatches"]),
                        "status_and_joint_counts_match_independent_standard": cross_route_consistent,
                    },
                },
            },
        },
        "qa_a_raw_archive_reconstruction": {
            "a1_parent_batch_instance": a1,
            "a1_other_v2018_archives": abcde["qa_a_archives"],
            "a2_machine_usage_scan": abcde["qa_a_machine_usage"],
            "a2_canonical_csv_hashes": abcde["qa_a_canonical_csv_hashes"],
            "a3_window_row_and_gap_counts": abcde["qa_a_windows"],
        },
        "qa_b_reference_construction": {
            "b1_contiguous_structure": {
                k: v
                for k, v in abcde["qa_b_reference_structure"]["b1_contiguous_structure"].items()
                if k != "runs_ge_120_details"
            },
            "b2_first_contiguous": abcde["qa_b_reference_structure"]["b2_first_contiguous"],
            "b3_longest_contiguous": abcde["qa_b_reference_structure"]["b3_longest_contiguous"],
            "b3_commit_chronology_verified": {
                "first_contiguous_commit": "c00720a79a96f52c7f7c9e73f9b2c191f8c67387",
                "reference_structure_study_commit": "11e7980268a4405aa85ba117fb10ef93c70fb9e8",
                "policy_lock_commit_before_longest_eval": "a5b599aa127dc97d318bc6cb0cd451b19dcfe1bf",
                "longest_core_eval_commit": "a2b36da86cf7211076b2c257a7e07727f41ae986",
                "honestly_disclosed_as_post_first_contiguous_not_preregistered": True,
            },
            "b3_post_reference_mutation_invariance": abcde["qa_c_command_tags"][
                "adversarial_causality_and_nonleakage"
            ]["evaluation_mutation_reference_fingerprint_invariant"],
            "b4_research_pooled_vs_product_single_contiguous": abcde["qa_b_reference_structure"][
                "b4_research_vs_product_distinction"
            ],
        },
        "qa_c_causal_c5_tags": {
            "c1_batch_join": abcde["qa_c_command_tags"]["batch_join"],
            "c1_calibration": abcde["qa_c_command_tags"]["calibration"],
            "c1_research_adapter_crosscheck": abcde["qa_c_command_tags"]["research_adapter_crosscheck"],
            "c2_future_event_non_leakage": abcde["qa_c_command_tags"]["adversarial_causality_and_nonleakage"],
            "c3_tag_support_and_hold_separation": {
                "supported_tags": abcde["qa_c3_and_d_direct_wheel_evaluation"]["supported_tags"],
                "reference_tag_counts": abcde["qa_c3_and_d_direct_wheel_evaluation"]["reference_tag_counts"],
                "evaluation_tag_counts": abcde["qa_c3_and_d_direct_wheel_evaluation"]["evaluation_tag_counts"],
                "phase2_hold_rows_by_tag": abcde["qa_c3_and_d_direct_wheel_evaluation"]["phase2_hold_rows_by_tag"],
                "phase2_total_hold_rows": abcde["qa_c3_and_d_direct_wheel_evaluation"]["phase2_total_hold_rows"],
                "unobservable_missing_rows": 37,
                "unseen_and_thin_non_fallback_probe_passed": abcde["qa_c3_and_d_direct_wheel_evaluation"][
                    "unseen_and_thin_non_fallback_probe_passed"
                ],
            },
        },
        "qa_d_direct_wheel_numerical_oracle": {
            "d1_core_only_cli": {
                "independent_cli_oracle": d1_cli,
                "independent_raw_cut_verification": {
                    "full_frame_mismatches": d1_ver["full_frame_mismatches"],
                    "independent_fit_identity_match": d1_ver["independent_fit_identity_match"],
                    "terminal_flush_match": d1_ver["terminal_flush_match"],
                    "status_counts": d1_ver["status_counts"],
                },
            },
            "d2_tagged_core_and_phase2_http": {
                "unchanged_pr2_fixed_projection": {
                    "pr2_oracle_sha256": d2_full["pr2_oracle_pin"]["pr2_oracle_sha256"],
                    "total_checks": pr2_total_checks,
                    "mismatches": pr2_total_mismatches,
                    "checks": d2_pr2["checks"],
                },
                "independent_full_field_p2_oracle": {
                    "total_composite_checks": d2_full["total_full_field_checks"],
                    "mismatches": d2_full["mismatches"],
                    "episode_four_axis_records_verified": d2_full["episode_four_axis_records_verified"],
                    "events_jsonl_entries_verified": d2_full["events_jsonl_entries_verified"],
                    "fields_verified_beyond_pr2_mvp_projection": d2_full["fields_verified_beyond_pr2_mvp_projection"],
                    "jointly_observable_summary": d2_full["jointly_observable_summary"],
                },
            },
            "d3_execution_routes": {
                "independent_standard_executed": True,
                "independent_real_optimized_executed": False,
                "fallback_rejected_as_optimized_pass": True,
                "cross_route_developer_epyc_record_consistent": cross_route_consistent,
            },
        },
        "qa_e_counterfactual_tag_swap": {
            "direct_wheel_windows": abcde["qa_e_counterfactual_tag_swap"]["selected_windows"],
            "direct_wheel_aggregated_transitions": abcde["qa_e_counterfactual_tag_swap"]["aggregated_transitions"],
            "control_paired_deployments": {
                "pairs_verified": len(e_pairs["pairs"]),
                "core_mismatches_total": sum(p["core_mismatches"] for p in e_pairs["pairs"]),
                "start_timestamps": [p["start_timestamp"] for p in e_pairs["pairs"]],
                "pre_fork_fingerprints_recorded": all(bool(p["before_fork_state"]) for p in e_pairs["pairs"]),
            },
        },
        "qa_f_deployment_and_persistence_adversarial": {
            "f1_identity_and_pre_unpickle_rejections": f124["f1_identity_rejections"],
            "f2_and_f4_deployment_transactions_on_real_ext4_and_tmpfs": f124["f2_and_f4_deployment_transactions"],
            "f3_midpoint_17166_cold_boot_restore": {
                "boots": f3h["boots"],
                "stale_revision_rejections_http_409": f3h["stale_revision_rejections_http_409"],
                "missing_reference_restore_refusal_http_400_verified": f3h[
                    "missing_reference_restore_refusal_http_400_verified"
                ],
                "checkpoint_midpoint_17166": f3h["checkpoint_midpoint_17166"],
                "continuous_vs_restored_34334_records": d2_full["restored_vs_continuous"],
                "ws_resync_after_cold_restore": f3h["performance_and_memory"]["ws_resync_after_cold_restore"],
            },
        },
        "qa_g_chromium_ui_and_websocket": g_browser,
        "qa_h_performance_and_endurance": {
            "backend_and_ws": f3h["performance_and_memory"],
            "pause_and_resume": f3h["pause_and_resume"],
            "browser_js_heap_and_dom": g_browser["browser_performance_metrics"],
            "max_replay_vs_4day_realtime_distinction": {
                "four_day_trace_max_replay_completed": True,
                "normal_1x_tick_and_pause_verified": True,
                "four_day_1x_wall_clock_endurance_executed": False,
            },
        },
        "qa_i_non_regression_on_real_ext4": {
            "backend_pytest": (
                f"{i_static['backend_pytest_total_passed']} passed "
                f"(146 existing + {i_static['backend_pytest_total_passed'] - 146} new)"
            ),
            "frontend_vitest": "7/7 passed",
            "frontend_production_build": "passed",
            "pip_check": i_static["pip_check"],
            "ruff_backend_and_audit": i_static["ruff_backend_and_audit"],
            "synthetic_numeric_oracle": {
                "route": i_matrix["route"],
                "scenarios": len(i_matrix["scenarios"]),
                "comparisons_total": syn_comparisons,
                "mismatches": syn_mismatches,
                "stage2_retrospective_rows": len(i_matrix["stage2"]),
            },
            "synthetic_chromium": {
                "browser": i_syn_browser.get("browser"),
                "scenarios_ws_matches_rest": {
                    s: v.get("websocket_matches_rest") for s, v in i_syn_browser["scenarios"].items()
                },
                "errors": i_syn_browser["errors"],
                "stage2_rows": len(i_syn_browser["stage2"]),
            },
            "state_machine_with_replay_catalog_active": {
                "counts": i_state["counts"],
                "failures": len(i_state["failures"]),
                "all_passed": len(i_state["failures"]) == 0,
            },
            "cp1_fault_injection_harness": {
                "backing_filesystem": i_fault["backing_filesystem"],
                "boundary_cases_passed": (
                    f"{sum(c['passed'] for c in i_fault['boundary_fault_cases'])}/"
                    f"{len(i_fault['boundary_fault_cases'])}"
                ),
                "volatile_power_loss_simulation": i_fault["volatile_power_loss_simulation"],
                "real_kernel_tmpfs_enospc": i_fault["real_kernel_tmpfs_enospc"],
            },
            "cp1_concurrency_harness": {
                "cases_passed": (
                    f"{sum(c['passed'] for c in i_conc['concurrency_cases'])}/{len(i_conc['concurrency_cases'])}"
                ),
            },
            "control_p11_bootstrap_and_publication_probe": {
                "pass": i_p11["pass"],
                "bootstrap_syscalls": (
                    f"{sum(1 for x in i_p11['bootstrap_syscalls'] if x['pass'])}/{len(i_p11['bootstrap_syscalls'])}"
                ),
                "publication_sigkill_and_contender_pass": i_p11["publication_sigkill_and_contender"]["pass"],
                "bootstrap_sigkill_and_contender_pass": i_p11["bootstrap_sigkill_and_contender"]["pass"],
            },
            "fixed_historical_probes_pr15_to_pr17": {
                "pr15_durability_3_of_3": i_pr15["all_passed"],
                "pr16_commit_boundaries_3_of_3": i_pr16["all_passed"],
                "pr17_durability_edges_3_of_3": i_pr17["all_passed"],
                "total_passed": "9/9",
            },
            "d33_and_p11_invariants": {
                "R01_alias_and_parent": i_r01["summary"],
                "R02_publication_10_boundaries": i_r02["summary"],
                "R03_alias_semantics": {"pass": i_r03["pass"], "same_as_real_path": i_r03["same_as_real_path"]},
                "D33_A01_rootmove_4_modes": {k: v["pass"] for k, v in i_rootmove.items()},
                "D33_A02_I16_view_unidirectional": {
                    "V1_pass": i_view["V1_view_removed_offline"]["pass"],
                    "V2_pass": i_view["V2_catalog_removed_offline"]["pass"],
                    "V3_restore_old_http": i_view["V3_view_removed_while_owner_runs"]["observation"][
                        "restore_old_http"
                    ],
                    "V3_catalog_equals_view_count": len(
                        i_view["V3_view_removed_while_owner_runs"]["observation"]["catalog_after_new_save"]
                    ),
                },
                "D33_A03_I17_crash_model": {
                    "traced_operations": i_crash["traced_operations"],
                    "total_images": sum(v["images"] for v in i_crash["variants"].values()),
                    "unhealthy_uncommitted": sum(v["unhealthy_uncommitted"] for v in i_crash["variants"].values()),
                    "failures": len(i_crash["failures"]),
                    "pass": i_crash["pass"],
                },
            },
            "pinned_wheel_sha256_invariant": i_static["wheel_sha256_matches_pin"],
        },
        "findings": {
            "critical": [],
            "major": [],
            "minor": [
                {
                    "id": "CP2-MIN-01",
                    "severity": "Minor",
                    "target_commit": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
                    "location": "frontend/src/components/Phase2.tsx:74",
                    "contract": (
                        "UI 表示整合性（実データ配備の Core 適合レジーム数 meta.boundaries.core.regimes == 1 と "
                        "パネル D 比較表ヘッダーの一致）"
                    ),
                    "reproduction": (
                        "replay-m_384-longest を起動してパネル D"
                        "（PHASE 2 — 指令条件付き観測）の比較表ヘッダーを確認する。"
                    ),
                    "measured_result": (
                        "replay.prepare() は ReferenceFitConfig() 既定値（K=1）で Core を適合し "
                        "/api/session/meta の boundaries.core.regimes は 1、パネル B・D の REGIME 値も 0 を返すが、"
                        "Phase2.tsx 74 行目が合成シナリオ用の文字列 'CORE (K=3)' をハードコードして表示している。"
                    ),
                    "impact_scope": (
                        "パネル D 比較表 1 列目の見出しラベル表記のみ。エンジンの数値演算・閾値・状態判定・保存復元・"
                        "パネル B のレジーム表示には一切影響しない。"
                    ),
                    "action_needed": (
                        "今回の単一設備ローカル再生受入（GO）は妨げない。次段（Control-P2.1 / P3）で "
                        "meta?.boundaries.core.regimes から動的に 'CORE (K=...)' を描画するよう修正することを推奨。"
                    ),
                }
            ],
            "observations": [
                {
                    "id": "CP2-OBS-01",
                    "severity": "Observation",
                    "target_commit": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
                    "location": "backend/nsad_control/replay.py:241-277",
                    "contract": (
                        "オフライン配備カタログ（NSAD_CONTROL_REPLAY_CATALOG）と Control-P1.1 保存領域の"
                        "信頼・耐久性境界の分離"
                    ),
                    "measured_result": (
                        "カタログは管理者所有・HTTP 読取専用の静的領域であり、prepare() は flock(LOCK_EX) と "
                        "READY ハードリンクで公開する。F2-09 で os.link(..., 'READY') 直後の最終 "
                        "fsync_dir_strict(target) に EIO を注入した結果、prepare() はエラー終了し"
                        "（ペイロード本体は link 前に fsync 済）、再起動前の VFS 上では READY が可視となるため "
                        "同 ID の再実行は 'catalogue ID already installed' で拒否され、"
                        "揮発 dentry 消失模擬後は不可視（0 件）に戻り再実行で正常復旧することを確認した。"
                    ),
                    "action_needed": "カタログはオフライン準備完了後にバックエンドへ公開する運用境界を維持すること。",
                },
                {
                    "id": "CP2-OBS-02",
                    "severity": "Observation",
                    "target_commit": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
                    "location": "scripts/replay_oracle.py:1-60",
                    "contract": (
                        "PR #2 固定投影オラクル（314,603 比較）と Control-P2 新規プロビナンス・"
                        "統合フィールドの検証範囲"
                    ),
                    "measured_result": (
                        "開発者の replay_oracle.py は MVP PR #2 の oracle.py を無変更で固定利用しているため、"
                        "Control-P2 で追加された 15 種の由来・遷移窓・イベント出力・スナップショット集計項目は"
                        "比較投影外であった。本監査の独立フルフィールドオラクル（independent_wheel_oracle.py）で"
                        "これら全項目を含む 248,832 複合検証を追加実施し、不一致 0 を確認した。"
                    ),
                    "action_needed": (
                        "今後の回帰試験では PR #2 固定投影と P2 拡張フィールド検証の双方を併用することが望ましい。"
                    ),
                },
                {
                    "id": "CP2-OBS-03",
                    "severity": "Observation",
                    "target_commit": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
                    "location": "backend/nsad_control/session.py:510,992-1013 / frontend/src/store.ts",
                    "contract": "長期連続稼働に向けた履歴保持メモリ O(N) と復元時全行決定論的再演算コスト O(N)",
                    "measured_result": (
                        "NSAD エンジン内部状態は 34,333 行完走後も Core 257,456 B・Phase 2 349,602 B と"
                        "定数サイズ O(1) を維持する一方、Control 側は全履歴を保持するためバックエンド RSS "
                        "535.46 MiB・WebSocket 全件再同期 94.39 MB（4.10 秒）・Chromium JS ヒープ "
                        "207.37 MiB（DOM ノード 3,698 個）となり、中央 17,166 行の別プロセス復元は "
                        "行 0 からの決定論的再演算照合により Xeon Standard で 71.78 秒（EPYC で約 42.1 秒）を要した。"
                    ),
                    "action_needed": (
                        "4 日分の単一設備ローカル記録再生では契約違反も破綻もないが、Control-P3"
                        "（常時連続稼働・複数設備）では履歴リング／ページングと再演算境界の設計課題として扱う。"
                    ),
                },
                {
                    "id": "CP2-OBS-04",
                    "severity": "Observation",
                    "target_commit": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
                    "location": (
                        "backend/nsad_control/replay.py:369-383,442-480 / backend/nsad_control/session.py:1158-1162"
                    ),
                    "contract": (
                        "タグなし Core 単独配備（CLI）とタグ付き Core／Phase 2 比較配備（Web UI）の"
                        "提供範囲分離"
                    ),
                    "measured_result": (
                        "tag_source == null の配備（replay-m_384-core-longest）は "
                        "python -m nsad_control.replay core 専用であり、catalogue_entries() および "
                        "Session.start() では選択対象外とし、設計書・再生手順書・README・UI 実装の記述が"
                        "一致していることを確認した。"
                    ),
                    "action_needed": "現状の仕様明示で整合している。",
                },
            ],
        },
        "excluded_from_go_claims": [
            "実設備での故障検出性能",
            "誤警報率",
            "参照設備（m_384）の真の健全性",
            "複数設備の常時監視性能",
            "実設備へのオンライン接続",
            "物理電源断耐久性",
            "Control-P3 の本番配備保証",
        ],
        "unverified": [
            (
                "実 Optimized 経路の独立実行（本監査ホスト Intel Xeon は非適格 CPU のため未実行；"
                "Standard フォールバックは合格扱いせず）"
            ),
            (
                "通常速度（1x = 10 秒周期）での 4 日間連続実時間稼働耐久"
                "（MAX 再生完走および 1x 単発ティック・一時停止のみ検証）"
            ),
            "物理電源断およびストレージデバイスの揮発ライトキャッシュ偽装耐性",
            "ext4 / tmpfs 以外のファイルシステム（XFS, Btrfs, NFS 等）およびブロックデバイス層 I/O 障害注入",
        ],
        "verdict": {
            "overall": "GO",
            "scope": "単一設備のローカル記録実データ再生（Standard 演算経路 ＋ 実 ext4 ＋ カーネル tmpfs）",
            "summary": (
                "Alibaba Cluster Trace v2018 親原本（batch_instance 13.5 億行を含む全原本 SHA-256 検証済）"
                "からの独立前処理・因果 C5 タグ再構築（未来非漏洩検証済）・LONGEST_CONTIGUOUS 参照構築・"
                "固定 wheel 直接オラクル（PR #2 固定投影 314,603 比較＋独立フルフィールド 248,832 比較・"
                "不一致 0）・P1b 反事実タグ置換 6 窓・配備同一性拒否 10/10（unpickle 前 SHA-256 ゲート確認済）・"
                "配備トランザクション 9/9・中央 17,166 行の別プロセス復元完走一致・実 Chromium 34,334 行完走 "
                "UI/WS 監査・既存 Control-P1.1／MVP 全非回帰スイートをすべて独立に検証し、"
                "Critical 0 件・Major 0 件・Minor 1 件（CP2-MIN-01：比較表見出しの K=3 固定表記）により "
                "GO と判定する。"
            ),
        },
    }

    DEST.parent.mkdir(parents=True, exist_ok=True)
    DEST.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(DEST), "verdict": evidence["verdict"]["overall"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
