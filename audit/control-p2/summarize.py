#!/usr/bin/env python3
"""Aggregate raw Control-P2 independent audit JSON outputs into evidence.json.

Derives the overall verdict (GO / NO-GO / INDETERMINATE) and process exit code
(0 / 1 / 2) strictly from recursively type-checked mandatory audit gates across
all 27 raw JSON evidence files (+ developer EPYC cross-route record) rather than
hard-coding GO, and strictly separates host CPU eligibility, execution_info
route selection, developer Optimized records, and completed independent audit runs.

Usage:
    python audit/control-p2/summarize.py RAW_DIR OUT_EVIDENCE_JSON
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
EXPECTED_CRASH_VARIANTS = ("base", "dev_reorder", "writeback", "torn", "dir_subset")
EXPECTED_R01_KEYS = ("alias_after_real_parent_eio", "swap_idle", "swap_during_play", "swap_during_long_seek")
EXPECTED_R03_MODES = ("real", "alias_same_parent", "alias_other_parent")
EXPECTED_ROOTMOVE_MODES = ("idle", "play", "seek", "seek_scripted")
EXPECTED_CORE_STATUS_COUNTS = {
    "OBSERVED_NORMAL": 23161,
    "OBSERVED_ALARM": 11129,
    "OBSERVED_UNKNOWN_REGIME": 6,
    "UNOBSERVABLE_MISSING_VALUE": 37,
}
EXPECTED_PHASE2_STATUS_COUNTS = {
    "OBSERVED_NORMAL": 19221,
    "OBSERVED_ALARM": 14867,
    "OBSERVED_UNKNOWN_REGIME": 1,
    "CONTEXT_UNSEEN_OR_THIN_HOLD": 207,
    "UNOBSERVABLE_MISSING_VALUE": 37,
}
EXPECTED_JOINT_SUMMARY = {
    "jointly_observable_rows": 34089,
    "core_alarm": 11083,
    "phase2_alarm": 14867,
    "core_normal_to_phase2_alarm": 4011,
    "core_alarm_to_phase2_normal": 233,
}
EXPECTED_R3_START_TIMESTAMPS = [365740, 375480, 437520, 407780, 416230, 483310]
EXPECTED_CKPT_FILES = ("core.ckpt", "phase2.ckpt", "rates.pkl", "adapter.json", "timeline.jsonl", "control.jsonl")

DEFAULT_OBSERVATIONS = [
    {
        "id": "CP2-OBS-01",
        "severity": "Observation",
        "target_commit": "d758fc52aa07e136dc3edb52fc7281e8ea87be77",
        "location": "backend/nsad_control/replay.py:241-277",
        "contract": (
            "オフライン配備カタログ（NSAD_CONTROL_REPLAY_CATALOG）と Control-P1.1 保存領域の信頼・耐久性境界の分離"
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
        "contract": "PR #2 固定投影オラクル（314,603 比較）と Control-P2 新規プロビナンス・統合フィールドの検証範囲",
        "measured_result": (
            "開発者の replay_oracle.py は MVP PR #2 の oracle.py を無変更で固定利用しているため、"
            "Control-P2 で追加された 15 種の由来・遷移窓・イベント出力・スナップショット集計項目は"
            "比較投影外であった。本監査の独立フルフィールドオラクル（independent_wheel_oracle.py）で"
            "これら全項目を含む 248,832 複合検証を追加実施し、不一致 0 を確認した。"
        ),
        "action_needed": "今後の回帰試験では PR #2 固定投影と P2 拡張フィールド検証の双方を併用することが望ましい。",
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
        "location": "backend/nsad_control/replay.py:369-383,442-480 / backend/nsad_control/session.py:1158-1162",
        "contract": "タグなし Core 単独配備（CLI）とタグ付き Core／Phase 2 比較配備（Web UI）の提供範囲分離",
        "measured_result": (
            "tag_source == null の配備（replay-m_384-core-longest）は "
            "python -m nsad_control.replay core 専用であり、catalogue_entries() および "
            "Session.start() では選択対象外とし、設計書・再生手順書・README・UI 実装の記述が"
            "一致していることを確認した。"
        ),
        "action_needed": "現状の仕様明示で整合している。",
    },
]


def _validate_failure_entry(item: Any, label: str) -> Any:
    if type(item) is str:
        return require_str(item, label)
    return require_dict(item, label, non_empty=True)


def _validate_latency_stats(obj: Any, label: str) -> dict[str, Any]:
    lat = require_dict(obj, label, required_keys=("core", "phase2"))
    for side in ("core", "phase2"):
        sd = require_dict(lat[side], f"{label}.{side}", required_keys=("p50", "p95", "p99", "mean"))
        for mk in ("p50", "p95", "p99", "mean"):
            require_float(sd[mk], f"{label}.{side}.{mk}", min_value=0.0)
    return lat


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
        cd = require_dict(cases[ck], f"{label}.cases.{ck}", non_empty=True)
        if "pass" not in cd:
            raise EvidenceSchemaError(f"{label}.cases.{ck}: missing required key 'pass'")
        assert_true(require_bool(cd["pass"], f"{label}.cases.{ck}.pass"), f"{label}.cases.{ck}.pass is False")
        for pk, pv in cd.items():
            if pk.endswith("execution_paths"):
                assert_equal(require_dict(pv, f"{label}.cases.{ck}.{pk}"), expected_paths, f"{label}.cases.{ck}.{pk}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path, help="Directory containing Control-P2 Standard raw JSON outputs")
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
        help="Optional directory containing complete independent real-Optimized mandatory audit outputs",
    )
    parser.add_argument(
        "--dev-c5-json",
        type=Path,
        default=REPO / "docs/qa/control-p2/alibaba_c5_replay.json",
        help="Developer-submitted alibaba_c5_replay.json for EPYC Optimized cross-route consistency verification",
    )
    parser.add_argument("--pin-file", type=Path, default=None, help="Override path to deploy/nsad_pin.json")
    parser.add_argument("--vendor-wheel", type=Path, default=None, help="Override path to pinned NSAD wheel")
    parser.add_argument(
        "--findings-json",
        type=Path,
        default=None,
        help="Optional JSON file overriding findings {critical, major, minor, observations}",
    )
    parser.add_argument(
        "--compare-existing",
        type=Path,
        default=None,
        help="Optional path to an unmodified historical evidence.json for non-destructive verdict comparison",
    )
    return parser


def evaluate_p2(
    raw_dir: Path,
    *,
    required_routes: set[str],
    optimized_raw_dir: Path | None = None,
    dev_c5_path: Path = REPO / "docs/qa/control-p2/alibaba_c5_replay.json",
    pin_file: Path | None = None,
    vendor_wheel: Path | None = None,
    findings_override: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[dict[str, Any], int]:
    store = RawEvidenceStore(raw_dir)
    gate = AuditGateRunner()
    cache: dict[str, Any] = {}

    # 1. Static, frozen boundaries, wheel provenance, and test suites
    def check_static_and_wheel() -> dict[str, Any]:
        prov = verify_local_wheel_provenance(
            REPO,
            pin_path=pin_file,
            vendor_wheel_path=vendor_wheel,
        )
        st = store.load("qa_i_static_and_tests.json")
        require_dict(
            st,
            "static",
            required_keys=(
                "wheel_sha256",
                "wheel_sha256_matches_pin",
                "installed_wheel_files_verified",
                "frozen_boundaries_zero_diff",
                "research_code_runtime_contamination",
                "backend_pytest_total_passed",
                "frontend_vitest_passed",
                "frontend_build",
                "pip_check",
                "ruff_backend_and_audit",
                "node_version",
            ),
            optional_keys=("backend_pytest_slice1_passed", "backend_pytest_slice2_passed"),
        )
        assert_equal(require_str(st["wheel_sha256"], "static.wheel_sha256"), EXPECTED_WHEEL_SHA256, "wheel_sha256")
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
        assert_equal(
            require_bool(st["research_code_runtime_contamination"], "static.research_code_runtime_contamination"),
            False,
            "static.research_code_runtime_contamination",
        )
        bp = require_int(st["backend_pytest_total_passed"], "static.backend_pytest_total_passed", min_value=0)
        assert_true(bp >= 161, f"static.backend_pytest_total_passed must be >= 161, got {bp}")
        if "backend_pytest_slice1_passed" in st or "backend_pytest_slice2_passed" in st:
            s1 = require_int(st.get("backend_pytest_slice1_passed"), "static.slice1", min_value=0)
            s2 = require_int(st.get("backend_pytest_slice2_passed"), "static.slice2", min_value=0)
            assert_equal(s1 + s2, bp, "static.backend_pytest slice1 + slice2 == total")
        fv = require_int(st["frontend_vitest_passed"], "static.frontend_vitest_passed")
        assert_equal(fv, 7, "static.frontend_vitest_passed")
        assert_equal(require_str(st["frontend_build"], "static.frontend_build"), "passed", "static.frontend_build")
        pip_c = require_str(st["pip_check"], "static.pip_check")
        assert_true("No broken requirements" in pip_c, f"static.pip_check failed: {pip_c!r}")
        ruff_c = require_str(st["ruff_backend_and_audit"], "static.ruff_backend_and_audit")
        assert_true("All checks passed" in ruff_c, f"static.ruff failed: {ruff_c!r}")
        require_str(st["node_version"], "static.node_version")
        cache["wheel"] = prov
        cache["i_static"] = st
        return {"backend_pytest_total_passed": bp, "frontend_vitest_passed": fv}

    gate.run_required(
        "p2.static_and_frozen_assets",
        "固定 NSAD wheel（84 ファイル）・凍結境界ゼロ差分・研究コード非混入・pytest 161・vitest 7",
        check_static_and_wheel,
    )

    # 2. QA-A1: Parent batch_instance archive full 1.35B-row scan
    def check_qa_a1_parent() -> dict[str, Any]:
        a1 = store.load("qa_a1_parent_batch_instance.json")
        require_dict(
            a1,
            "a1",
            required_keys=(
                "parent_archive",
                "full_table_scan",
                "numbered_cut_integrity",
                "stage0_cohort_comparison",
            ),
        )
        pa = require_dict(
            a1["parent_archive"],
            "a1.parent_archive",
            required_keys=(
                "url",
                "expected_bytes",
                "actual_bytes",
                "expected_sha256",
                "actual_sha256",
                "sha256_verified",
                "matches_stage0_recorded_sha256",
                "tar_members",
                "hash_elapsed_sec",
                "temporary_archive_deleted_after_verification",
            ),
        )
        require_str(pa["url"], "a1.url")
        require_bool(pa["matches_stage0_recorded_sha256"], "a1.matches_stage0")
        require_typed_list(pa["tar_members"], "a1.tar_members", require_str, non_empty=True)
        require_float(pa["hash_elapsed_sec"], "a1.hash_elapsed_sec", min_value=0.0)
        require_bool(pa["temporary_archive_deleted_after_verification"], "a1.temp_deleted")
        assert_equal(require_int(pa["expected_bytes"], "a1.expected_bytes"), 21204654955, "a1.expected_bytes")
        assert_equal(require_int(pa["actual_bytes"], "a1.actual_bytes"), 21204654955, "a1.actual_bytes")
        exp_sha = "e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6"
        assert_equal(require_str(pa["expected_sha256"], "a1.expected_sha256"), exp_sha, "a1.expected_sha256")
        assert_equal(require_str(pa["actual_sha256"], "a1.actual_sha256"), exp_sha, "a1.actual_sha256")
        assert_true(require_bool(pa["sha256_verified"], "a1.sha256_verified"), "a1.sha256_verified is False")

        fts = require_dict(
            a1["full_table_scan"],
            "a1.full_table_scan",
            required_keys=(
                "target_machine",
                "total_rows",
                "malformed_rows",
                "first_malformed_nr",
                "matched_rows",
                "usable_rows",
                "nonpositive_start_rows",
                "inverted_end_rows",
                "first_matched_nr",
                "last_matched_nr",
                "scan_elapsed_sec",
                "decompressor",
            ),
        )
        require_int(fts["first_matched_nr"], "a1.first_matched_nr", min_value=1)
        require_int(fts["last_matched_nr"], "a1.last_matched_nr", min_value=1)
        require_float(fts["scan_elapsed_sec"], "a1.scan_elapsed_sec", min_value=0.0)
        require_str(fts["decompressor"], "a1.decompressor")
        assert_equal(require_str(fts["target_machine"], "a1.target_machine"), "m_384", "a1.target_machine")
        assert_equal(require_int(fts["total_rows"], "a1.total_rows"), 1351255775, "a1.total_rows")
        assert_equal(require_int(fts["malformed_rows"], "a1.malformed_rows"), 0, "a1.malformed_rows")
        assert_equal(require_int(fts["matched_rows"], "a1.matched_rows"), 352562, "a1.matched_rows")
        assert_equal(require_int(fts["usable_rows"], "a1.usable_rows"), 352562, "a1.usable_rows")
        assert_equal(require_int(fts["nonpositive_start_rows"], "a1.nonpos"), 0, "a1.nonpositive_start_rows")
        assert_equal(require_int(fts["inverted_end_rows"], "a1.inverted"), 0, "a1.inverted_end_rows")

        nci = require_dict(
            a1["numbered_cut_integrity"],
            "a1.numbered_cut_integrity",
            required_keys=(
                "numbered_rows",
                "strictly_monotonic_nr",
                "bad_width_rows",
                "foreign_machine_rows",
                "first_sample_summary",
                "last_sample_summary",
                "numbered_15col_csv_bytes",
                "numbered_15col_csv_sha256",
                "raw_14col_csv_bytes",
                "raw_14col_csv_sha256",
                "recompressed_gzip_mtime0_bytes",
                "recompressed_gzip_mtime0_sha256",
                "codex_operator_cut_gzip_bytes",
                "codex_operator_cut_gzip_sha256",
                "gzip_representation_note",
            ),
        )
        assert_equal(require_int(nci["numbered_rows"], "a1.numbered_rows"), 352562, "a1.numbered_rows")
        assert_true(require_bool(nci["strictly_monotonic_nr"], "a1.monotonic_nr"), "a1.strictly_monotonic_nr False")
        assert_equal(require_int(nci["bad_width_rows"], "a1.bad_width_rows"), 0, "a1.bad_width_rows")
        assert_equal(require_int(nci["foreign_machine_rows"], "a1.foreign_rows"), 0, "a1.foreign_machine_rows")

        s0 = require_dict(
            a1["stage0_cohort_comparison"],
            "a1.stage0_cohort_comparison",
            required_keys=(
                "available",
                "stage0_cohort_path",
                "stage0_m384_rows",
                "stage0_m384_raw14_sha256",
                "parent_m384_raw14_sha256",
                "exact_byte_match",
            ),
        )
        if require_bool(s0["available"], "a1.stage0.available"):
            require_str(s0["stage0_cohort_path"], "a1.stage0.path")
            require_str(s0["stage0_m384_raw14_sha256"], "a1.stage0.sha")
            require_str(s0["parent_m384_raw14_sha256"], "a1.parent.sha")
            assert_equal(require_int(s0["stage0_m384_rows"], "a1.stage0.rows"), 352562, "a1.stage0_m384_rows")
            assert_true(require_bool(s0["exact_byte_match"], "a1.stage0.match"), "a1.stage0.exact_byte_match False")
        cache["a1"] = a1
        return {"total_rows_scanned": 1351255775, "m384_rows": 352562}

    gate.run_required(
        "p2.qa_a1_parent_batch_instance",
        "QA-A1 親 batch_instance 原本 SHA-256 と 13.5 億行完全抽出",
        check_qa_a1_parent,
    )

    # 3. QA-A1..A3: Other v2018 archives, independent preprocessing, and window counts
    def check_qa_a_preprocessing() -> dict[str, Any]:
        ab = store.load("qa_abcde_independent_alibaba.json")
        require_dict(
            ab,
            "abcde",
            required_keys=(
                "machine_id",
                "elapsed_sec",
                "qa_a_archives",
                "qa_a_machine_usage",
                "qa_a_canonical_csv_hashes",
                "qa_a_windows",
                "qa_b_reference_structure",
                "qa_c_command_tags",
                "qa_c3_and_d_direct_wheel_evaluation",
                "qa_e_counterfactual_tag_swap",
            ),
        )
        require_float(ab["elapsed_sec"], "abcde.elapsed_sec", min_value=0.0)
        assert_equal(require_str(ab["machine_id"], "abcde.machine_id"), "m_384", "abcde.machine_id")
        arcs = require_dict(
            ab["qa_a_archives"],
            "abcde.qa_a_archives",
            required_keys=("machine_usage", "batch_task", "machine_meta", "container_meta"),
        )
        for tname in ("machine_usage", "batch_task", "machine_meta", "container_meta"):
            td = require_dict(
                arcs[tname],
                f"qa_a_archives.{tname}",
                required_keys=("bytes", "sha256", "matches_official_v2018"),
            )
            require_int(td["bytes"], f"qa_a_archives.{tname}.bytes", min_value=1)
            require_str(td["sha256"], f"qa_a_archives.{tname}.sha256")
            assert_true(
                require_bool(td["matches_official_v2018"], f"qa_a_archives.{tname}.matches_official_v2018"),
                f"qa_a_archives.{tname} failed official SHA-256 check",
            )
        mu = require_dict(
            ab["qa_a_machine_usage"],
            "abcde.qa_a_machine_usage",
            required_keys=(
                "total_machine_usage_rows_scanned",
                "machine_rows",
                "raw_archive_order_inversions_before_sort",
                "duplicate_timestamps",
                "gaps_over_35s_full_trace",
                "top_non_10s_dt_counts",
                "numbered_10col_cut_sha256",
                "raw_9col_cut_sha256",
                "min_timestamp",
                "max_timestamp",
            ),
        )
        require_int(mu["total_machine_usage_rows_scanned"], "mu.total_rows", min_value=1)
        require_int(mu["raw_archive_order_inversions_before_sort"], "mu.inversions", min_value=0)
        require_int(mu["gaps_over_35s_full_trace"], "mu.gaps_full", min_value=0)
        require_typed_map(
            mu["top_non_10s_dt_counts"],
            "mu.top_non_10s_dt_counts",
            lambda v, lbl: require_int(v, lbl, min_value=1),
            non_empty=True,
        )
        require_str(mu["numbered_10col_cut_sha256"], "mu.numbered_10col_cut_sha256")
        require_str(mu["raw_9col_cut_sha256"], "mu.raw_9col_cut_sha256")
        require_int(mu["min_timestamp"], "mu.min_timestamp", min_value=0)
        require_int(mu["max_timestamp"], "mu.max_timestamp", min_value=1)
        assert_equal(require_int(mu["machine_rows"], "mu.machine_rows"), 60539, "mu.machine_rows")
        assert_equal(require_int(mu["duplicate_timestamps"], "mu.dup_ts"), 0, "mu.duplicate_timestamps")

        ch = require_dict(
            ab["qa_a_canonical_csv_hashes"],
            "abcde.qa_a_canonical_csv_hashes",
            required_keys=(
                "tagless_core_csv_sha256",
                "expected_codex_core_csv_sha256",
                "tagless_matches_codex",
                "tagged_c5_csv_sha256",
                "expected_codex_c5_csv_sha256",
                "tagged_matches_codex",
            ),
        )
        require_str(ch["tagless_core_csv_sha256"], "ch.tagless_sha")
        require_str(ch["expected_codex_core_csv_sha256"], "ch.exp_core_sha")
        require_str(ch["expected_codex_c5_csv_sha256"], "ch.exp_c5_sha")
        assert_true(require_bool(ch["tagless_matches_codex"], "ch.tagless"), "tagless_matches_codex is False")
        assert_true(require_bool(ch["tagged_matches_codex"], "ch.tagged"), "tagged_matches_codex is False")
        assert_equal(
            require_str(ch["tagged_c5_csv_sha256"], "ch.c5_sha"),
            "b6428aa52594b410ceee30f5b724d3fbda9c7e7baf0f64e7c59e9df6c4545019",
            "tagged_c5_csv_sha256",
        )

        win = require_dict(
            ab["qa_a_windows"],
            "abcde.qa_a_windows",
            required_keys=("reference", "buffer", "evaluation"),
        )
        win_req_keys = (
            "window",
            "input_rows",
            "valid_rate5d_rows",
            "unobservable_rows",
            "raw_nonfinite_rows",
            "comm_loss_gap_events",
            "dt_over_35s_transitions",
            "counter_reset_rows",
            "step_vs_chunk_bit_identical",
            "unobservable_reason_breakdown",
            "quality_flag_breakdown",
        )
        ref_w = require_dict(win["reference"], "qa_a_windows.reference", required_keys=win_req_keys)
        buf_w = require_dict(win["buffer"], "qa_a_windows.buffer", required_keys=win_req_keys)
        ev_w = require_dict(win["evaluation"], "qa_a_windows.evaluation", required_keys=win_req_keys)
        for wname, wd in (("reference", ref_w), ("buffer", buf_w), ("evaluation", ev_w)):
            for ik in (
                "input_rows",
                "valid_rate5d_rows",
                "unobservable_rows",
                "raw_nonfinite_rows",
                "comm_loss_gap_events",
                "dt_over_35s_transitions",
                "counter_reset_rows",
            ):
                require_int(wd[ik], f"{wname}.{ik}", min_value=0)
            require_typed_map(
                wd["unobservable_reason_breakdown"],
                f"{wname}.unobservable_reason_breakdown",
                lambda v, lbl: require_int(v, lbl, min_value=0),
            )
            require_typed_map(
                wd["quality_flag_breakdown"],
                f"{wname}.quality_flag_breakdown",
                lambda v, lbl: require_int(v, lbl, min_value=0),
            )
            assert_true(
                require_bool(wd["step_vs_chunk_bit_identical"], f"{wname}.step_vs_chunk"),
                f"{wname}.step_vs_chunk_bit_identical is False",
            )
        cache["abcde"] = ab
        assert_equal(ref_w["window"], [0, 259200], "ref.window")
        assert_equal(ref_w["input_rows"], 17593, "ref.input_rows")
        assert_equal(ref_w["valid_rate5d_rows"], 17558, "ref.valid_rate5d_rows")
        assert_equal(buf_w["window"], [259200, 345600], "buf.window")
        assert_equal(ev_w["window"], [345600, 691200], "eval.window")
        assert_equal(ev_w["input_rows"], 34333, "eval.input_rows")
        assert_equal(ev_w["valid_rate5d_rows"], 34296, "eval.valid_rate5d_rows")
        assert_equal(ev_w["unobservable_rows"], 37, "eval.unobservable_rows")
        assert_equal(ev_w["comm_loss_gap_events"], 24, "eval.comm_loss_gap_events")
        cache["abcde"] = ab
        return {"machine_rows": 60539, "eval_rows": 34333, "eval_gaps": 24}

    gate.run_required(
        "p2.qa_a2_a3_preprocessing",
        "QA-A2..A3 独立前処理（Raw-5D／Rate-5D）・期間別行数・24 ギャップ",
        check_qa_a_preprocessing,
    )

    # 4. QA-B1..B4: Contiguous runs, FIRST_CONTIGUOUS HOLD, LONGEST_CONTIGUOUS, non-leakage
    def check_qa_b_reference() -> dict[str, Any]:
        ab = store.load("qa_abcde_independent_alibaba.json")
        qb = require_dict(
            ab.get("qa_b_reference_structure"),
            "abcde.qa_b_reference_structure",
            required_keys=(
                "b1_contiguous_structure",
                "b2_first_contiguous",
                "b3_longest_contiguous",
                "b4_research_vs_product_distinction",
            ),
        )
        b1 = require_dict(
            qb["b1_contiguous_structure"],
            "qb.b1",
            required_keys=(
                "total_contiguous_runs",
                "runs_ge_120_rows",
                "core_sufficient_runs",
                "hold_runs_ge_120",
                "sufficient_run_numbers_1based",
                "runs_ge_120_details",
                "equal_length_tie_breaker_earliest_verified",
            ),
        )
        require_typed_list(
            b1["sufficient_run_numbers_1based"],
            "b1.sufficient_runs",
            lambda v, lbl: require_int(v, lbl, min_value=1),
            non_empty=True,
        )
        require_typed_list(
            b1["runs_ge_120_details"],
            "b1.runs_ge_120_details",
            lambda v, lbl: require_dict(v, lbl, non_empty=True),
            non_empty=True,
        )
        assert_equal(require_int(b1["total_contiguous_runs"], "b1.total_runs"), 34, "b1.total_contiguous_runs")
        assert_equal(require_int(b1["runs_ge_120_rows"], "b1.runs_ge_120"), 21, "b1.runs_ge_120_rows")
        assert_equal(require_int(b1["core_sufficient_runs"], "b1.sufficient"), 9, "b1.core_sufficient_runs")
        assert_equal(require_int(b1["hold_runs_ge_120"], "b1.hold_runs"), 12, "b1.hold_runs_ge_120")
        assert_true(
            require_bool(b1["equal_length_tie_breaker_earliest_verified"], "b1.tie_breaker"),
            "b1.equal_length_tie_breaker_earliest_verified is False",
        )

        b2 = require_dict(
            qb["b2_first_contiguous"],
            "qb.b2",
            required_keys=(
                "selected_run_1based",
                "rows",
                "first_timestamp",
                "last_timestamp",
                "effective_spatial_windows",
                "required_spatial_windows",
                "reference_sufficient",
                "reference_hold_reason",
                "evaluation_status_counts",
            ),
        )
        require_int(b2["selected_run_1based"], "b2.selected_run_1based", min_value=1)
        require_str(b2["reference_hold_reason"], "b2.reference_hold_reason")
        assert_equal(require_int(b2["rows"], "b2.rows"), 185, "b2.rows")
        assert_equal(require_int(b2["first_timestamp"], "b2.first_ts"), 10, "b2.first_timestamp")
        assert_equal(require_int(b2["last_timestamp"], "b2.last_ts"), 1890, "b2.last_timestamp")
        assert_equal(require_int(b2["effective_spatial_windows"], "b2.eff_win"), 1, "b2.effective_spatial_windows")
        assert_equal(require_int(b2["required_spatial_windows"], "b2.req_win"), 30, "b2.required_spatial_windows")
        assert_equal(require_bool(b2["reference_sufficient"], "b2.ref_suff"), False, "b2.reference_sufficient")
        assert_equal(
            b2["evaluation_status_counts"],
            {"UNOBSERVABLE_MISSING_VALUE": 37, "REFERENCE_INSUFFICIENT_HOLD": 34296},
            "b2.evaluation_status_counts",
        )

        b3 = require_dict(
            qb["b3_longest_contiguous"],
            "qb.b3",
            required_keys=(
                "selected_run_1based",
                "slice_in_reference",
                "rows",
                "first_timestamp",
                "last_timestamp",
                "first_source_id",
                "last_source_id",
                "effective_spatial_windows",
                "required_spatial_windows",
                "evaluation_status_counts",
                "operational_summary",
                "flush_realtime_episodes",
                "flush_retrospective_episodes",
            ),
        )
        require_typed_list(
            b3["slice_in_reference"], "b3.slice", lambda v, lbl: require_int(v, lbl, min_value=0), expected_len=2
        )
        require_str(b3["first_source_id"], "b3.first_source_id")
        require_str(b3["last_source_id"], "b3.last_source_id")
        require_int(b3["required_spatial_windows"], "b3.req_win", min_value=1)
        require_typed_map(
            b3["evaluation_status_counts"],
            "b3.eval_counts",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        require_int(b3["flush_realtime_episodes"], "b3.flush_rt", min_value=0)
        require_int(b3["flush_retrospective_episodes"], "b3.flush_retro", min_value=0)
        assert_equal(require_int(b3["selected_run_1based"], "b3.run"), 31, "b3.selected_run_1based")
        assert_equal(require_int(b3["rows"], "b3.rows"), 5581, "b3.rows")
        assert_equal(require_int(b3["first_timestamp"], "b3.first_ts"), 160600, "b3.first_timestamp")
        assert_equal(require_int(b3["last_timestamp"], "b3.last_ts"), 217010, "b3.last_timestamp")
        assert_equal(require_int(b3["effective_spatial_windows"], "b3.eff_win"), 200, "b3.effective_windows")
        b3_op = require_dict(b3["operational_summary"], "b3.operational_summary", non_empty=True)
        assert_true(require_bool(b3_op.get("reference_sufficient"), "b3.ref_suff"), "b3.reference_sufficient is False")
        b3_op_sc = require_typed_map(
            b3_op.get("operational_status_counts"),
            "b3.op_status_counts",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        assert_equal(b3_op_sc.get("REFERENCE_INSUFFICIENT_HOLD"), 0, "b3.REFERENCE_INSUFFICIENT_HOLD")

        b4 = require_dict(
            qb["b4_research_vs_product_distinction"],
            "qb.b4",
            required_keys=(
                "research_pooled_valid_rows",
                "product_single_contiguous_rows",
                "cross_gap_concatenation_avoided_in_product",
                "research_pooled_eval_status_counts",
                "product_longest_eval_status_counts",
            ),
        )
        require_int(b4["research_pooled_valid_rows"], "b4.research_rows", min_value=1)
        require_int(b4["product_single_contiguous_rows"], "b4.product_rows", min_value=1)
        require_typed_map(
            b4["research_pooled_eval_status_counts"],
            "b4.research_counts",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        require_typed_map(
            b4["product_longest_eval_status_counts"],
            "b4.product_counts",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        assert_true(
            require_bool(b4["cross_gap_concatenation_avoided_in_product"], "b4.avoided"),
            "b4.cross_gap_concatenation_avoided_in_product is False",
        )
        non_leak = require_bool(
            get_path(
                ab,
                (
                    "qa_c_command_tags",
                    "adversarial_causality_and_nonleakage",
                    "evaluation_mutation_reference_fingerprint_invariant",
                ),
                "abcde",
            ),
            "b3.eval_mutation_invariance",
        )
        assert_true(non_leak, "evaluation_mutation_reference_fingerprint_invariant is False")
        return {"longest_run": 31, "longest_rows": 5581}

    gate.run_required(
        "p2.qa_b_reference_construction",
        "QA-B1..B4 連続参照 34 区間・FIRST_CONTIGUOUS HOLD・LONGEST_CONTIGUOUS（5,581 行）・非漏洩",
        check_qa_b_reference,
    )

    # 5. QA-C1..C3: Causal C5 tags, future-event non-leakage, support & HOLD separation
    def check_qa_c_tags() -> dict[str, Any]:
        ab = store.load("qa_abcde_independent_alibaba.json")
        qc = require_dict(
            ab.get("qa_c_command_tags"),
            "abcde.qa_c_command_tags",
            required_keys=(
                "batch_join",
                "calibration",
                "research_adapter_crosscheck",
                "adversarial_causality_and_nonleakage",
            ),
        )
        bj = require_typed_map(
            qc["batch_join"],
            "qc.batch_join",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            exact_keys=(
                "raw_instance_rows",
                "usable_instance_rows",
                "unique_instance_task_keys",
                "matched_task_keys",
                "unmatched_task_keys",
                "batch_task_rows_scanned",
            ),
        )
        assert_equal(bj["unique_instance_task_keys"], 221359, "unique_instance_task_keys")
        assert_equal(bj["matched_task_keys"], 221359, "matched_task_keys")
        assert_equal(bj["unmatched_task_keys"], 0, "unmatched_task_keys")

        cal = require_dict(
            qc["calibration"],
            "qc.calibration",
            required_keys=(
                "lease_seconds",
                "p50",
                "p85",
                "reference_completed_durations_count",
                "reference_active_frames_count",
            ),
        )
        require_int(cal["reference_completed_durations_count"], "cal.completed_count", min_value=1)
        require_int(cal["reference_active_frames_count"], "cal.active_count", min_value=1)
        assert_equal(require_int(cal["lease_seconds"], "cal.lease_seconds"), 2062, "cal.lease_seconds")
        assert_equal(require_float(cal["p50"], "cal.p50"), 2275.0, "cal.p50")
        assert_equal(require_float(cal["p85"], "cal.p85"), 3650.0, "cal.p85")

        rc = require_dict(
            qc["research_adapter_crosscheck"],
            "qc.research_adapter_crosscheck",
            required_keys=("nsad_research_commit", "total_compared", "tag_mismatches", "research_quantiles"),
        )
        require_str(rc["nsad_research_commit"], "rc.nsad_research_commit")
        require_dict(rc["research_quantiles"], "rc.research_quantiles", non_empty=True)
        assert_equal(require_int(rc["total_compared"], "rc.total_compared"), 60539, "rc.total_compared")
        assert_equal(require_int(rc["tag_mismatches"], "rc.tag_mismatches"), 0, "rc.tag_mismatches")

        adv = require_dict(
            qc["adversarial_causality_and_nonleakage"],
            "qc.adversarial",
            required_keys=(
                "evaluation_mutation_reference_fingerprint_invariant",
                "post_reference_cut_timestamps_tested",
                "adversarial_future_variants_verified",
                "coincident_start_and_end_timestamps_included",
                "simultaneous_edge_boundary_contract_verified",
                "ex_post_columns_excluded_by_construction",
            ),
        )
        require_bool(adv["evaluation_mutation_reference_fingerprint_invariant"], "adv.eval_inv")
        require_int(adv["post_reference_cut_timestamps_tested"], "adv.cut_ts", min_value=1)
        require_int(adv["coincident_start_and_end_timestamps_included"], "adv.coincident", min_value=0)
        require_typed_list(adv["ex_post_columns_excluded_by_construction"], "adv.ex_post", require_str, non_empty=True)
        variants = require_int(adv["adversarial_future_variants_verified"], "adv.variants", min_value=0)
        assert_true(variants >= 44, f"adversarial_future_variants_verified expected >= 44, got {variants}")
        assert_true(
            require_bool(adv["simultaneous_edge_boundary_contract_verified"], "adv.edge_contract"),
            "simultaneous_edge_boundary_contract_verified is False",
        )

        c3 = require_dict(
            ab.get("qa_c3_and_d_direct_wheel_evaluation"),
            "abcde.qa_c3_and_d",
            required_keys=(
                "supported_tags",
                "reference_tag_counts",
                "evaluation_tag_counts",
                "phase2_hold_rows_by_tag",
                "phase2_total_hold_rows",
                "unseen_and_thin_non_fallback_probe_passed",
                "core_status_counts",
                "phase2_status_counts",
                "jointly_observable_rows",
                "joint_comparison",
                "core_operational_summary",
                "phase2_operational_summary",
                "core_flush_realtime_episodes",
                "phase2_flush_realtime_episodes",
            ),
        )
        require_typed_list(c3["supported_tags"], "c3.supported_tags", require_str, non_empty=True)
        require_dict(c3["core_operational_summary"], "c3.core_op_summary", non_empty=True)
        require_dict(c3["phase2_operational_summary"], "c3.phase2_op_summary", non_empty=True)
        require_int(c3["core_flush_realtime_episodes"], "c3.core_flush_rt", min_value=0)
        require_int(c3["phase2_flush_realtime_episodes"], "c3.p2_flush_rt", min_value=0)
        assert_equal(
            c3["reference_tag_counts"],
            {
                "tier1_std_batch|onset_0_30s": 1888,
                "tier2_high_batch|onset_0_30s": 3690,
                "tier1_std_batch|steady_active": 3,
            },
            "c3.reference_tag_counts",
        )
        assert_equal(
            c3["evaluation_tag_counts"],
            {
                "tier1_std_batch|onset_0_30s": 18124,
                "tier2_high_batch|onset_0_30s": 16002,
                "tier1_std_batch|steady_active": 194,
                "tier2_high_batch|steady_active": 13,
            },
            "c3.evaluation_tag_counts",
        )
        assert_equal(
            c3["phase2_hold_rows_by_tag"],
            {"tier1_std_batch|steady_active": 194, "tier2_high_batch|steady_active": 13},
            "c3.phase2_hold_rows_by_tag",
        )
        assert_equal(require_int(c3["phase2_total_hold_rows"], "c3.total_hold"), 207, "c3.phase2_total_hold_rows")
        assert_true(
            require_bool(c3["unseen_and_thin_non_fallback_probe_passed"], "c3.no_fallback"),
            "unseen_and_thin_non_fallback_probe_passed is False",
        )
        return {"tags_compared": 60539, "phase2_hold_rows": 207}

    gate.run_required(
        "p2.qa_c_causal_c5_tags", "QA-C1..C3 因果 C5 タグ再構築・未来非漏洩・未支持 207 行 HOLD", check_qa_c_tags
    )

    # 6. QA-D1: Core-only CLI & raw-cut verification
    def check_qa_d1(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        d1c = target_store.load("qa_d1_core_cli_oracle.json")
        d1v = target_store.load("qa_d1_verify_alibaba_core.json")
        require_dict(
            d1c,
            "d1c",
            required_keys=(
                "deployment_id",
                "rows_verified",
                "execution_path",
                "status_counts",
                "total_checks",
                "mismatches",
                "checks_by_category",
                "first_examples",
            ),
        )
        require_str(d1c["deployment_id"], "d1c.deployment_id")
        require_int(d1c["total_checks"], "d1c.total_checks", min_value=1)
        require_typed_map(
            d1c["checks_by_category"],
            "d1c.checks_by_category",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        require_typed_list(d1c["first_examples"], "d1c.first_examples", _validate_failure_entry)
        assert_equal(require_str(d1c["execution_path"], "d1c.execution_path"), expected_route, "d1c.execution_path")
        assert_equal(require_int(d1c["rows_verified"], "d1c.rows_verified"), 34333, "d1c.rows_verified")
        assert_equal(require_int(d1c["mismatches"], "d1c.mismatches"), 0, "d1c.mismatches")
        assert_equal(d1c["status_counts"], EXPECTED_CORE_STATUS_COUNTS, "d1c.status_counts")

        require_dict(
            d1v,
            "d1v",
            required_keys=(
                "route",
                "reference_policy",
                "independent_raw_cut_sha256",
                "total_rows",
                "reference_input_rows",
                "reference_fit_rows",
                "reference_fit_time_inclusive",
                "evaluation_rows",
                "evaluation_time_inclusive",
                "full_frame_mismatches",
                "independent_fit_identity_match",
                "terminal_flush_match",
                "operational_summary",
                "status_counts",
                "missing_value_counts",
                "counter_resets",
                "gap_events",
            ),
        )
        require_str(d1v["independent_raw_cut_sha256"], "d1v.independent_raw_cut_sha256")
        require_int(d1v["total_rows"], "d1v.total_rows", min_value=1)
        require_int(d1v["reference_input_rows"], "d1v.ref_in_rows", min_value=1)
        require_int(d1v["reference_fit_rows"], "d1v.ref_fit_rows", min_value=1)
        require_typed_list(
            d1v["reference_fit_time_inclusive"],
            "d1v.ref_fit_time",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            expected_len=2,
        )
        require_int(d1v["evaluation_rows"], "d1v.eval_rows", min_value=1)
        require_typed_list(
            d1v["evaluation_time_inclusive"],
            "d1v.eval_time",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            expected_len=2,
        )
        require_dict(d1v["operational_summary"], "d1v.operational_summary", non_empty=True)
        require_typed_map(
            d1v["missing_value_counts"], "d1v.missing_value_counts", lambda v, lbl: require_int(v, lbl, min_value=0)
        )
        require_typed_map(d1v["counter_resets"], "d1v.counter_resets", lambda v, lbl: require_int(v, lbl, min_value=0))
        assert_equal(require_str(d1v["route"], "d1v.route"), expected_route, "d1v.route")
        assert_equal(require_str(d1v["reference_policy"], "d1v.policy"), "LONGEST_CONTIGUOUS", "d1v.policy")
        assert_equal(require_int(d1v["full_frame_mismatches"], "d1v.mismatches"), 0, "d1v.full_frame_mismatches")
        assert_true(
            require_bool(d1v["independent_fit_identity_match"], "d1v.fit_id"),
            "d1v.independent_fit_identity_match is False",
        )
        assert_true(require_bool(d1v["terminal_flush_match"], "d1v.flush"), "d1v.terminal_flush_match is False")
        assert_equal(require_int(d1v["gap_events"], "d1v.gap_events"), 24, "d1v.gap_events")
        assert_equal(d1v["status_counts"], EXPECTED_CORE_STATUS_COUNTS, "d1v.status_counts")
        if expected_route == "Standard":
            cache["d1_cli"] = d1c
            cache["d1_ver"] = d1v
        return {"rows_verified": 34333, "mismatches": 0}

    gate.run_required(
        "p2.qa_d1_core_only_oracles", "QA-D1 Core 単独配備 34,333 行＋終端 flush オラクル一致", check_qa_d1
    )

    # 7. QA-D2: Tagged Core/Phase 2 PR #2 fixed projection (314,603) + independent full-field oracle (248,832)
    def check_qa_d2(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        d2p = target_store.load("qa_d2_pr2_fixed_projection.json")
        d2f = target_store.load("qa_d2_f3_http_wheel_oracle.json")
        expected_paths = {"core": expected_route, "phase2": expected_route}
        require_dict(d2p, "d2p", required_keys=("rows", "routes", "checks", "mismatches", "first_mismatch"))
        assert_equal(require_int(d2p["rows"], "d2p.rows"), 34333, "d2p.rows")
        assert_equal(d2p["routes"], expected_paths, "d2p.routes")
        if d2p["first_mismatch"] is not None:
            require_dict(d2p["first_mismatch"], "d2p.first_mismatch")
        checks_d = require_typed_map(
            d2p["checks"], "d2p.checks", lambda v, lbl: require_int(v, lbl, min_value=0), non_empty=True
        )
        pr2_total = sum(checks_d.values())
        mm_d = require_typed_map(d2p["mismatches"], "d2p.mismatches", lambda v, lbl: require_int(v, lbl, min_value=0))
        pr2_mm = sum(mm_d.values())
        assert_equal(pr2_total, 314603, "d2p.total_checks")
        assert_equal(pr2_mm, 0, "d2p.mismatches")

        require_dict(
            d2f,
            "d2f",
            required_keys=(
                "deployment_id",
                "route",
                "actual_engine_routes",
                "rows_verified",
                "terminal_verified",
                "total_full_field_checks",
                "mismatches",
                "checks_by_category",
                "episode_four_axis_records_verified",
                "events_jsonl_entries_verified",
                "snapshot_summaries_and_fingerprints_verified",
                "jointly_observable_summary",
                "fields_verified_beyond_pr2_mvp_projection",
                "pr2_oracle_pin",
                "restored_vs_continuous",
                "first_examples",
            ),
        )
        require_str(d2f["deployment_id"], "d2f.deployment_id")
        require_typed_map(
            d2f["checks_by_category"],
            "d2f.checks_by_category",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        require_int(d2f["episode_four_axis_records_verified"], "d2f.episode_records", min_value=0)
        require_int(d2f["events_jsonl_entries_verified"], "d2f.events_entries", min_value=0)
        require_typed_list(
            d2f["fields_verified_beyond_pr2_mvp_projection"],
            "d2f.fields_beyond_pr2",
            require_str,
            non_empty=True,
        )
        require_typed_list(d2f["first_examples"], "d2f.first_examples", _validate_failure_entry)
        assert_equal(require_str(d2f["route"], "d2f.route"), expected_route, "d2f.route")
        assert_equal(d2f["actual_engine_routes"], expected_paths, "d2f.actual_engine_routes")
        assert_equal(require_int(d2f["rows_verified"], "d2f.rows_verified"), 34333, "d2f.rows_verified")
        assert_true(require_bool(d2f["terminal_verified"], "d2f.terminal_verified"), "d2f.terminal_verified False")
        full_checks = require_int(d2f["total_full_field_checks"], "d2f.total_full_field_checks", min_value=1)
        assert_true(full_checks >= 248832, f"d2f.total_full_field_checks expected >= 248832, got {full_checks}")
        assert_equal(require_int(d2f["mismatches"], "d2f.mismatches"), 0, "d2f.mismatches")
        assert_true(
            require_bool(d2f["snapshot_summaries_and_fingerprints_verified"], "d2f.snapshot_verified"),
            "d2f.snapshot_summaries_and_fingerprints_verified is False",
        )
        pin_d = require_dict(
            d2f["pr2_oracle_pin"], "d2f.pr2_oracle_pin", required_keys=("pr2_oracle_sha256", "verified_hash")
        )
        require_str(pin_d["pr2_oracle_sha256"], "d2f.pin.sha")
        assert_true(require_bool(pin_d["verified_hash"], "d2f.pin.verified_hash"), "pr2_oracle_pin hash failed")
        assert_equal(d2f["jointly_observable_summary"], EXPECTED_JOINT_SUMMARY, "d2f.jointly_observable_summary")
        if expected_route == "Standard":
            cache["d2_pr2"] = d2p
            cache["d2_full"] = d2f
        else:
            cache["opt_d2_full"] = d2f
        return {"pr2_checks": pr2_total, "full_field_checks": full_checks, "mismatches": 0}

    gate.run_required(
        "p2.qa_d2_tagged_wheel_oracles",
        "QA-D2 タグ付き Core／Phase 2 直接 wheel オラクル（PR #2 投影 314,603＋独立フルフィールド 248,832・不一致 0）",
        check_qa_d2,
    )

    # 8. QA-D3: Execution route verification & fallback non-counting guard
    #    (Strictly separates host CPU eligibility & execution_info selection from completed independent audit!)
    def check_qa_d3() -> dict[str, Any]:
        d3 = store.load("qa_d3_execution_routes.json")
        require_dict(
            d3,
            "d3",
            required_keys=(
                "host_cpu_model",
                "platform",
                "requested_Optimized_result",
                "developer_submitted_epyc_optimized_record_consistency",
            ),
        )
        require_str(d3["host_cpu_model"], "d3.host_cpu_model")
        require_str(d3["platform"], "d3.platform")
        req_opt = require_dict(
            d3["requested_Optimized_result"],
            "d3.requested_Optimized_result",
            required_keys=(
                "core_execution_info",
                "phase2_execution_info",
                "genuine_optimized_eligible",
                "qa_verdict_for_optimized_on_this_host",
            ),
            optional_keys=("route_selected_without_fallback", "independent_optimized_audit_completed"),
        )
        core_info = validate_execution_info(req_opt["core_execution_info"], "d3.core_execution_info")
        p2_info = validate_execution_info(req_opt["phase2_execution_info"], "d3.phase2_execution_info")
        c_path = core_info["path"]
        p_path = p2_info["path"]
        eligible = require_bool(req_opt["genuine_optimized_eligible"], "d3.genuine_optimized_eligible")
        qa_v = require_str(req_opt["qa_verdict_for_optimized_on_this_host"], "d3.qa_verdict")
        if "route_selected_without_fallback" in req_opt:
            sel_flag = require_bool(req_opt["route_selected_without_fallback"], "d3.route_selected_without_fallback")
            assert_equal(sel_flag, eligible, "d3.route_selected_without_fallback")
        if "independent_optimized_audit_completed" in req_opt:
            require_bool(req_opt["independent_optimized_audit_completed"], "d3.independent_optimized_audit_completed")

        # Guard against falsely claiming Optimized passed when execution fell back to Standard!
        if eligible:
            assert_equal(c_path, "Optimized", "d3.core_execution_info.path when eligible=True")
            assert_equal(p_path, "Optimized", "d3.phase2_execution_info.path when eligible=True")
        else:
            assert_equal(c_path, "Standard", "d3.core_execution_info.path when eligible=False")
            assert_equal(p_path, "Standard", "d3.phase2_execution_info.path when eligible=False")
            assert_true(
                "NOT_EXECUTED" in qa_v or "FALLBACK_NOT_COUNTED" in qa_v,
                f"Ineligible host must not claim Optimized pass, got {qa_v!r}",
            )

        dev_rec = require_dict(
            d3["developer_submitted_epyc_optimized_record_consistency"],
            "d3.developer_submitted_epyc_optimized_record_consistency",
            required_keys=("submitted_optimized_keys", "submitted_optimized_summary", "submitted_standard_summary"),
        )
        require_typed_list(dev_rec["submitted_optimized_keys"], "d3.submitted_optimized_keys", require_str)
        require_dict(dev_rec["submitted_optimized_summary"], "d3.submitted_optimized_summary")
        require_dict(dev_rec["submitted_standard_summary"], "d3.submitted_standard_summary")

        # Developer EPYC record consistency check (NEVER treated as independent Optimized audit!)
        dev_c5 = store.load_path(dev_c5_path, label="alibaba_c5_replay.json")
        require_dict(
            dev_c5,
            "dev_c5",
            required_keys=(
                "equipment",
                "policy",
                "source_evidence",
                "normal_speed_scope",
                "host",
                "acquisition_seconds_approx",
                "acquisition_timing_basis",
                "independent_acceptance",
                "routes",
                "cross_route",
            ),
        )
        routes_blk = require_dict(dev_c5["routes"], "dev_c5.routes", required_keys=("Standard", "Optimized"))
        dev_opt = require_dict(routes_blk["Optimized"], "dev_c5.routes.Optimized", non_empty=True)
        dev_std = require_dict(routes_blk["Standard"], "dev_c5.routes.Standard", non_empty=True)
        assert_equal(
            get_path(dev_opt, ("measurement", "routes"), "dev_opt"),
            {"core": "Optimized", "phase2": "Optimized"},
            "dev_opt.measurement.routes",
        )
        opt_checks = require_typed_map(
            get_path(dev_opt, ("direct_oracle", "checks"), "dev_opt"),
            "dev_opt.checks",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        assert_equal(sum(opt_checks.values()), 314603, "dev_opt.direct_oracle.checks total")
        opt_mm = require_typed_map(
            get_path(dev_opt, ("direct_oracle", "mismatches"), "dev_opt"),
            "dev_opt.mm",
            lambda v, lbl: require_int(v, lbl, min_value=0),
        )
        assert_equal(sum(opt_mm.values()), 0, "dev_opt.direct_oracle.mismatches")
        assert_equal(
            require_str(get_path(dev_opt, ("measurement", "stream_digest"), "dev_opt"), "dev_opt.stream_digest"),
            require_str(get_path(dev_std, ("measurement", "stream_digest"), "dev_std"), "dev_std.stream_digest"),
            "dev_opt vs dev_std stream_digest",
        )
        assert_equal(
            require_str(get_path(dev_opt, ("measurement", "reference_digest"), "dev_opt"), "dev_opt.ref_digest"),
            require_str(get_path(dev_std, ("measurement", "reference_digest"), "dev_std"), "dev_std.ref_digest"),
            "dev_opt vs dev_std reference_digest",
        )
        opt_sp = require_typed_map(
            get_path(dev_opt, ("by_tag", "status_pairs"), "dev_opt"),
            "dev_opt.status_pairs",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        std_sp = require_typed_map(
            get_path(dev_std, ("by_tag", "status_pairs"), "dev_std"),
            "dev_std.status_pairs",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        assert_equal(opt_sp, std_sp, "dev_opt vs dev_std by_tag.status_pairs")
        cross_r = require_dict(
            dev_c5["cross_route"],
            "dev_c5.cross_route",
            required_keys=("rows_with_terminal", "mismatches", "excluded"),
        )
        assert_equal(require_int(cross_r["rows_with_terminal"], "dev_c5.cross_route.rows"), 34334, "cross_route.rows")
        assert_equal(require_int(cross_r["mismatches"], "dev_c5.cross_route.mm"), 0, "cross_route.mismatches")
        require_typed_list(cross_r["excluded"], "dev_c5.cross_route.excluded", require_str)

        route_selected = eligible and c_path == "Optimized" and p_path == "Optimized"
        cache["d3_routes"] = d3
        cache["dev_c5"] = dev_c5
        cache["dev_c5_sha256"] = sha256_path(dev_c5_path)
        cache["opt_host_cpu_eligible"] = eligible
        cache["opt_route_selected_without_fallback"] = route_selected
        cache["opt_selected_execution_paths"] = {"core": c_path, "phase2": p_path}
        return {
            "host_cpu_eligible_for_optimized": eligible,
            "route_selected_without_fallback": route_selected,
            "independent_optimized_audit_completed_by_d3_probe": False,
        }

    gate.run_required("p2.qa_d3_execution_routes", "QA-D3 実行経路検証・フォールバック合格誤認防止ガード", check_qa_d3)

    # 9. QA-E: Counterfactual tag-swap 6 windows (direct wheel + Control paired deployments)
    def check_qa_e(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        ab = store.load("qa_abcde_independent_alibaba.json")
        ep = target_store.load("qa_e_control_r3_pairs.json")
        require_dict(ep, "qa_e_control_r3_pairs", required_keys=("pairs",))
        qe = require_dict(
            ab.get("qa_e_counterfactual_tag_swap"),
            "abcde.qa_e",
            required_keys=("selected_windows", "aggregated_transitions"),
        )

        def _validate_window(w_val: Any, w_lbl: str) -> dict[str, Any]:
            w = require_dict(
                w_val,
                w_lbl,
                required_keys=(
                    "side",
                    "window_index",
                    "eval_rel_start",
                    "warmup_first_timestamp",
                    "eval_first_timestamp",
                    "eval_last_timestamp",
                    "observed_tag",
                    "counterfactual_tag",
                    "pre_fork_core_ckpt_sha256",
                    "pre_fork_phase2_ckpt_sha256",
                    "physical_input_mismatches",
                    "core_output_mismatches",
                    "phase2_differing_rows",
                    "phase2_status_pairs",
                    "phase2_ledger_delta_observed",
                    "phase2_ledger_delta_counterfactual",
                ),
            )
            for sk in (
                "side",
                "observed_tag",
                "counterfactual_tag",
                "pre_fork_core_ckpt_sha256",
                "pre_fork_phase2_ckpt_sha256",
            ):
                require_str(w[sk], f"{w_lbl}.{sk}")
            for ik in (
                "window_index",
                "eval_rel_start",
                "warmup_first_timestamp",
                "eval_first_timestamp",
                "eval_last_timestamp",
                "physical_input_mismatches",
                "core_output_mismatches",
                "phase2_differing_rows",
            ):
                require_int(w[ik], f"{w_lbl}.{ik}", min_value=0)
            require_float(w["phase2_ledger_delta_observed"], f"{w_lbl}.ledger_obs", min_value=0.0)
            require_float(w["phase2_ledger_delta_counterfactual"], f"{w_lbl}.ledger_cf", min_value=0.0)
            require_typed_map(
                w["phase2_status_pairs"],
                f"{w_lbl}.phase2_status_pairs",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                non_empty=True,
            )
            return w

        def _validate_pair(p_val: Any, p_lbl: str) -> dict[str, Any]:
            p = require_dict(
                p_val,
                p_lbl,
                required_keys=(
                    "warmup_rows",
                    "before_fork_state",
                    "paired_observations",
                    "observed_tag",
                    "counterfactual_tag",
                    "start_timestamp",
                    "phase2_status",
                    "phase2_status_pairs",
                    "core_mismatches",
                    "phase2_differing_rows",
                    "paths",
                ),
            )
            require_str(p["observed_tag"], f"{p_lbl}.observed_tag")
            require_str(p["counterfactual_tag"], f"{p_lbl}.counterfactual_tag")
            require_dict(p["phase2_status"], f"{p_lbl}.phase2_status", non_empty=True)
            require_int(p["phase2_differing_rows"], f"{p_lbl}.phase2_differing_rows", min_value=0)
            require_typed_map(
                p["phase2_status_pairs"],
                f"{p_lbl}.phase2_status_pairs",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                non_empty=True,
            )
            require_typed_map(
                p["before_fork_state"],
                f"{p_lbl}.before_fork_state",
                require_str,
                exact_keys=("core", "phase2", "rates", "adapter"),
            )
            assert_equal(p["paths"], {"core": expected_route, "phase2": expected_route}, f"{p_lbl}.paths")
            return p

        wins = require_typed_list(qe["selected_windows"], "qa_e.selected_windows", _validate_window, non_empty=True)
        pairs = require_typed_list(ep["pairs"], "qa_e_control_r3_pairs.pairs", _validate_pair, non_empty=True)
        assert_equal(len(wins), 6, "qa_e.selected_windows count")
        assert_equal(len(pairs), 6, "qa_e_control_r3_pairs.pairs count")

        win_starts = [w["eval_first_timestamp"] for w in wins]
        pair_starts = [require_int(p["start_timestamp"], f"pair[{i}].ts") for i, p in enumerate(pairs)]
        assert_equal(win_starts, EXPECTED_R3_START_TIMESTAMPS, "qa_e direct-wheel start timestamps")
        assert_equal(pair_starts, EXPECTED_R3_START_TIMESTAMPS, "qa_e Control pair start timestamps")

        for idx, (w, p) in enumerate(zip(wins, pairs, strict=True)):
            assert_equal(w["physical_input_mismatches"], 0, f"win[{idx}].phys_mm")
            assert_equal(w["core_output_mismatches"], 0, f"win[{idx}].core_mm")
            assert_equal(require_int(p["warmup_rows"], f"pair[{idx}].warmup"), 256, f"pair[{idx}].warmup_rows")
            assert_equal(require_int(p["paired_observations"], f"pair[{idx}].obs"), 60, f"pair[{idx}].paired_obs")
            assert_equal(require_int(p["core_mismatches"], f"pair[{idx}].core_mm"), 0, f"pair[{idx}].core_mismatches")
            assert_equal(
                w["phase2_status_pairs"],
                p["phase2_status_pairs"],
                f"window[{idx}] direct-wheel vs Control phase2_status_pairs",
            )

        agg = require_dict(
            qe["aggregated_transitions"], "qa_e.aggregated_transitions", required_keys=("high_to_std", "std_to_high")
        )
        for dir_key, expected_counts in (
            (
                "high_to_std",
                {
                    "compared_rows": 180,
                    "normal_to_alarm": 68,
                    "alarm_to_normal": 1,
                    "both_normal": 104,
                    "both_alarm": 7,
                },
            ),
            (
                "std_to_high",
                {
                    "compared_rows": 180,
                    "normal_to_alarm": 1,
                    "alarm_to_normal": 40,
                    "both_normal": 117,
                    "both_alarm": 22,
                },
            ),
        ):
            dir_d = require_dict(
                agg[dir_key],
                f"qa_e.{dir_key}",
                required_keys=(
                    "compared_rows",
                    "normal_to_alarm",
                    "alarm_to_normal",
                    "both_normal",
                    "both_alarm",
                    "all_pairs",
                ),
            )
            require_typed_map(
                dir_d["all_pairs"],
                f"qa_e.{dir_key}.all_pairs",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                non_empty=True,
            )
            assert_equal(
                {k: dir_d[k] for k in expected_counts},
                expected_counts,
                f"qa_e.{dir_key} counts",
            )
        if expected_route == "Standard":
            cache["e_pairs"] = ep
        return {"windows_verified": 6}

    gate.run_required(
        "p2.qa_e_counterfactual_tag_swap", "QA-E P1b 反事実タグ置換 6 窓（Core 差 0・遷移一致）", check_qa_e
    )

    # 10. QA-F1, F2, F4: Deployment identity rejections & transactions
    def check_qa_f124() -> dict[str, Any]:
        f = store.load("qa_f1_f2_f4_adversarial.json")
        require_dict(
            f,
            "f",
            required_keys=(
                "elapsed_sec",
                "work_dir",
                "filesystem_block_size",
                "f1_identity_rejections",
                "f2_and_f4_deployment_transactions",
            ),
        )
        require_float(f["elapsed_sec"], "f.elapsed_sec", min_value=0.0)
        require_str(f["work_dir"], "f.work_dir")
        require_int(f["filesystem_block_size"], "f.filesystem_block_size", min_value=1)

        def _validate_adv_probe(pr: Any, pr_lbl: str) -> dict[str, Any]:
            pd = require_dict(pr, pr_lbl, required_keys=("id", "case", "passed"), optional_keys=("detail", "details"))
            require_str(pd["id"], f"{pr_lbl}.id")
            require_str(pd["case"], f"{pr_lbl}.case")
            require_bool(pd["passed"], f"{pr_lbl}.passed")
            if "detail" in pd:
                if type(pd["detail"]) is dict:
                    require_dict(pd["detail"], f"{pr_lbl}.detail")
                elif type(pd["detail"]) is list:
                    require_typed_list(pd["detail"], f"{pr_lbl}.detail", _validate_failure_entry)
                else:
                    require_str(pd["detail"], f"{pr_lbl}.detail", non_empty=False)
            if "details" in pd:
                require_dict(pd["details"], f"{pr_lbl}.details")
            return pd

        f1 = require_dict(
            f["f1_identity_rejections"],
            "f.f1_identity_rejections",
            required_keys=("total", "passed", "all_passed", "probes"),
        )
        assert_equal(require_int(f1["total"], "f1.total"), 10, "f1.total")
        assert_equal(require_int(f1["passed"], "f1.passed"), 10, "f1.passed")
        assert_true(require_bool(f1["all_passed"], "f1.all_passed"), "f1.all_passed is False")
        p1 = require_typed_list(f1["probes"], "f1.probes", _validate_adv_probe, non_empty=True)
        assert_equal(len(p1), 10, "f1.probes count")
        for idx, pd in enumerate(p1):
            assert_true(pd["passed"], f"f1.probes[{idx}] failed")

        f2 = require_dict(
            f["f2_and_f4_deployment_transactions"],
            "f.f2_and_f4",
            required_keys=("total", "passed", "all_passed", "probes", "boundary_observations"),
        )
        require_typed_list(
            f2["boundary_observations"], "f2.boundary_obs", lambda v, lbl: require_dict(v, lbl, non_empty=True)
        )
        assert_equal(require_int(f2["total"], "f2.total"), 9, "f2.total")
        assert_equal(require_int(f2["passed"], "f2.passed"), 9, "f2.passed")
        assert_true(require_bool(f2["all_passed"], "f2.all_passed"), "f2.all_passed is False")
        p2_list = require_typed_list(f2["probes"], "f2.probes", _validate_adv_probe, non_empty=True)
        assert_equal(len(p2_list), 9, "f2.probes count")
        for idx, pd in enumerate(p2_list):
            assert_true(pd["passed"], f"f2.probes[{idx}] failed")
        cache["f124"] = f
        return {"f1_passed": 10, "f2_f4_passed": 9}

    gate.run_required(
        "p2.qa_f1_f2_f4_adversarial",
        "QA-F1/F2/F4 配備同一性拒否（10/10）＋実 ext4／カーネル tmpfs 配備トランザクション（9/9）",
        check_qa_f124,
    )

    # 11. QA-F3 & QA-H: Midpoint 17,166 cold-boot restore & 34,334 continuation parity
    def check_qa_f3_h(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        fh = target_store.load("qa_f3_h_http_and_perf.json")
        d2f = target_store.load("qa_d2_f3_http_wheel_oracle.json")
        require_dict(
            fh,
            "f3h",
            required_keys=(
                "replay_id",
                "route",
                "boots",
                "pause_and_resume",
                "stale_revision_rejections_http_409",
                "missing_reference_restore_refusal_http_400_verified",
                "checkpoint_midpoint_17166",
                "performance_and_memory",
                "continuous_export_dir",
                "restored_export_dir",
                "continuous_summary",
                "restored_summary",
            ),
        )
        assert_equal(require_str(fh["replay_id"], "f3h.replay_id"), "replay-m_384-longest", "f3h.replay_id")
        assert_equal(require_str(fh["route"], "f3h.route"), expected_route, "f3h.route")
        require_str(fh["continuous_export_dir"], "f3h.continuous_export_dir")
        require_str(fh["restored_export_dir"], "f3h.restored_export_dir")

        boots = require_dict(
            fh["boots"],
            "f3h.boots",
            required_keys=("process_1_boot_id", "process_2_boot_id", "distinct_os_processes"),
        )
        b1 = require_str(boots["process_1_boot_id"], "f3h.boot1")
        b2 = require_str(boots["process_2_boot_id"], "f3h.boot2")
        assert_true(b1 != b2, "f3h process_1_boot_id == process_2_boot_id")
        assert_true(require_bool(boots["distinct_os_processes"], "f3h.distinct_os_processes"), "distinct_os False")

        pr = require_dict(
            fh["pause_and_resume"],
            "f3h.pause_and_resume",
            required_keys=(
                "normal_1x_pause_head_stable",
                "normal_1x_paused_at_row",
                "mid_max_pause_and_resume_zero_loss_or_dup",
            ),
        )
        require_int(pr["normal_1x_paused_at_row"], "f3h.normal_1x_paused_at_row", min_value=0)
        assert_true(require_bool(pr["normal_1x_pause_head_stable"], "f3h.1x_pause"), "1x pause unstable")
        assert_true(
            require_bool(pr["mid_max_pause_and_resume_zero_loss_or_dup"], "f3h.mid_max_pause"),
            "mid_max_pause_and_resume_zero_loss_or_dup is False",
        )

        expected_stale = {
            "session/play": 409,
            "session/pause": 409,
            "session/speed": 409,
            "session/seek": 409,
            "session/comm-loss": 409,
            "checkpoints": 409,
            "cross_boot_stale_rev": 409,
        }
        assert_equal(fh["stale_revision_rejections_http_409"], expected_stale, "f3h.stale_revision_rejections_http_409")

        assert_true(
            require_bool(fh["missing_reference_restore_refusal_http_400_verified"], "f3h.missing_ref_400"),
            "missing_reference_restore_refusal_http_400_verified is False",
        )

        ckpt = require_dict(
            fh["checkpoint_midpoint_17166"],
            "f3h.checkpoint_midpoint_17166",
            required_keys=(
                "checkpoint_id",
                "base_row",
                "seek_seconds",
                "backward_seek_seconds",
                "save_seconds",
                "member_bytes",
                "files",
                "cold_restore_seconds_with_full_deterministic_replay",
                "restored_from",
            ),
        )
        require_str(ckpt["checkpoint_id"], "f3h.ckpt.checkpoint_id")
        assert_equal(require_int(ckpt["base_row"], "f3h.ckpt.base_row"), 17166, "f3h.ckpt.base_row")
        require_float(ckpt["seek_seconds"], "f3h.ckpt.seek_seconds", min_value=0.0)
        require_float(ckpt["backward_seek_seconds"], "f3h.ckpt.backward_seek_seconds", min_value=0.0)
        require_float(ckpt["save_seconds"], "f3h.ckpt.save_seconds", min_value=0.0)
        require_int(ckpt["member_bytes"], "f3h.ckpt.member_bytes", min_value=1)
        require_float(ckpt["cold_restore_seconds_with_full_deterministic_replay"], "f3h.ckpt.cold_sec", min_value=0.0)
        ckpt_files = require_dict(ckpt["files"], "f3h.ckpt.files", required_keys=EXPECTED_CKPT_FILES)
        for cfn in EXPECTED_CKPT_FILES:
            opt_k = ("nsad_payload_sha256",) if cfn in ("core.ckpt", "phase2.ckpt") else ()
            cfd = require_dict(
                ckpt_files[cfn],
                f"f3h.ckpt.files.{cfn}",
                required_keys=("sha256", "bytes"),
                optional_keys=opt_k,
            )
            require_str(cfd["sha256"], f"f3h.ckpt.files.{cfn}.sha256")
            require_int(cfd["bytes"], f"f3h.ckpt.files.{cfn}.bytes", min_value=1)
            if "nsad_payload_sha256" in cfd:
                require_str(cfd["nsad_payload_sha256"], f"f3h.ckpt.files.{cfn}.nsad_payload_sha256")

        rf = require_dict(
            ckpt["restored_from"],
            "f3h.ckpt.restored_from",
            required_keys=(
                "checkpoint_id",
                "kind",
                "saved_utc",
                "restored_utc",
                "next_row",
                "identity_match",
                "phase2_ledger_bit_identical",
                "wheel_sha256_match",
                "accepted_after",
            ),
        )
        require_str(rf["checkpoint_id"], "f3h.rf.checkpoint_id")
        require_str(rf["kind"], "f3h.rf.kind")
        require_str(rf["saved_utc"], "f3h.rf.saved_utc")
        require_str(rf["restored_utc"], "f3h.rf.restored_utc")
        assert_equal(require_int(rf["next_row"], "f3h.rf.next_row"), 17166, "f3h.rf.next_row")
        # Recursive strict container check: rejects {"core": 1, "phase2": 1} (Codex P2 counterexample)!
        assert_equal(rf["identity_match"], {"core": True, "phase2": True}, "f3h.rf.identity_match")
        assert_true(require_bool(rf["phase2_ledger_bit_identical"], "f3h.rf.ledger"), "ledger bit identity False")
        assert_true(require_bool(rf["wheel_sha256_match"], "f3h.rf.wheel"), "wheel_sha256_match False")
        require_typed_list(rf["accepted_after"], "f3h.rf.accepted_after", require_str, non_empty=True)

        rvc = require_dict(
            d2f.get("restored_vs_continuous"),
            "d2f.restored_vs_continuous",
            required_keys=(
                "continuous_records",
                "restored_records",
                "mismatches_excluding_wall_clock_and_latency",
                "first_diff",
            ),
        )
        assert_equal(require_int(rvc["continuous_records"], "rvc.cont"), 34334, "rvc.continuous_records")
        assert_equal(require_int(rvc["restored_records"], "rvc.rest"), 34334, "rvc.restored_records")
        assert_equal(
            require_int(rvc["mismatches_excluding_wall_clock_and_latency"], "rvc.mm"),
            0,
            "rvc.mismatches_excluding_wall_clock_and_latency",
        )
        assert_equal(rvc["first_diff"], None, "rvc.first_diff")

        pm = require_dict(
            fh["performance_and_memory"],
            "f3h.performance_and_memory",
            required_keys=(
                "session_start_seconds",
                "max_replay_seconds",
                "max_rows_per_second",
                "latency_ms",
                "idle_rss_kib",
                "rss_progression",
                "end_rss_mib",
                "engine_state_memory_bytes",
                "exported_records_jsonl_bytes",
                "exported_events_jsonl_bytes",
                "ws_resync_continuous",
                "ws_resync_after_cold_restore",
            ),
        )
        require_float(pm["session_start_seconds"], "f3h.pm.start_sec", min_value=0.0)
        require_float(pm["max_replay_seconds"], "f3h.pm.replay_sec", min_value=0.0)
        require_float(pm["max_rows_per_second"], "f3h.pm.rows_per_sec", min_value=0.0)
        _validate_latency_stats(pm["latency_ms"], "f3h.pm.latency_ms")
        require_int(pm["idle_rss_kib"], "f3h.pm.idle_rss_kib", min_value=1)
        require_float(pm["end_rss_mib"], "f3h.pm.end_rss_mib", min_value=0.0)
        require_typed_map(
            pm["engine_state_memory_bytes"],
            "f3h.pm.engine_state_memory_bytes",
            lambda v, lbl: require_int(v, lbl, min_value=1),
            exact_keys=("core", "phase2"),
        )
        require_int(pm["exported_records_jsonl_bytes"], "f3h.pm.rec_bytes", min_value=1)
        require_int(pm["exported_events_jsonl_bytes"], "f3h.pm.ev_bytes", min_value=1)

        def _validate_rss_point(pt: Any, pt_lbl: str) -> dict[str, Any]:
            pd = require_dict(pt, pt_lbl, required_keys=("milestone", "head", "rss_kib"))
            require_str(pd["milestone"], f"{pt_lbl}.milestone")
            require_int(pd["head"], f"{pt_lbl}.head", min_value=0)
            require_int(pd["rss_kib"], f"{pt_lbl}.rss_kib", min_value=1)
            return pd

        require_typed_list(pm["rss_progression"], "f3h.pm.rss_progression", _validate_rss_point, non_empty=True)
        for wsk in ("ws_resync_continuous", "ws_resync_after_cold_restore"):
            wsd = require_dict(
                pm[wsk],
                f"f3h.pm.{wsk}",
                required_keys=(
                    "received_rows",
                    "record_batches",
                    "control_entries",
                    "total_utf8_bytes",
                    "resync_seconds",
                ),
            )
            require_int(wsd["record_batches"], f"f3h.{wsk}.batches", min_value=1)
            require_int(wsd["control_entries"], f"f3h.{wsk}.ctrl", min_value=0)
            require_int(wsd["total_utf8_bytes"], f"f3h.{wsk}.bytes", min_value=1)
            require_float(wsd["resync_seconds"], f"f3h.{wsk}.sec", min_value=0.0)
            assert_equal(require_int(wsd["received_rows"], f"f3h.{wsk}.rows"), 34334, f"f3h.{wsk}.received_rows")

        for sum_k in ("continuous_summary", "restored_summary"):
            sd = require_dict(
                fh[sum_k],
                f"f3h.{sum_k}",
                required_keys=(
                    "exported_records",
                    "records_utf8_bytes",
                    "exported_events",
                    "events_utf8_bytes",
                    "status_counts",
                    "issue_counts",
                    "latency_ms",
                ),
            )
            assert_equal(require_int(sd["exported_records"], f"f3h.{sum_k}.records"), 34334, f"f3h.{sum_k}.records")
            require_int(sd["records_utf8_bytes"], f"f3h.{sum_k}.rec_bytes", min_value=1)
            require_int(sd["exported_events"], f"f3h.{sum_k}.events", min_value=1)
            require_int(sd["events_utf8_bytes"], f"f3h.{sum_k}.ev_bytes", min_value=1)
            require_typed_map(
                sd["status_counts"],
                f"f3h.{sum_k}.status_counts",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                non_empty=True,
            )
            require_typed_map(
                sd["issue_counts"],
                f"f3h.{sum_k}.issue_counts",
                lambda v, lbl: require_int(v, lbl, min_value=0),
                non_empty=True,
            )
            _validate_latency_stats(sd["latency_ms"], f"f3h.{sum_k}.latency_ms")

        if expected_route == "Standard":
            cache["f3h"] = fh
        else:
            cache["opt_f3h"] = fh
        return {"restored_records_compared": 34334, "mismatches": 0}

    gate.run_required(
        "p2.qa_f3_h_midpoint_restore_and_http",
        "QA-F3/H 実データ中央 17,166 行保存・別プロセス復元・全 34,334 記録完全一致",
        check_qa_f3_h,
    )

    # 12. QA-G: Real Chromium 34,334-row playback & UI contract
    def check_qa_g_browser(
        target_store: RawEvidenceStore = store,
        expected_route: str | None = None,
    ) -> dict[str, Any]:
        gb = target_store.load("qa_g_browser.json")
        require_dict(
            gb,
            "qa_g",
            required_keys=(
                "browser",
                "main_replay_id",
                "counterfactual_replay_id",
                "ws_delivery",
                "scenario_selector",
                "dom_contract",
                "inspect_and_clocks",
                "interactive_operations",
                "viewports",
                "browser_performance_metrics",
                "console_errors",
                "restart_window_expected_disconnect_logs",
                "page_errors",
            ),
            optional_keys=("route",),
        )
        if expected_route is not None:
            assert_equal(require_str(gb.get("route"), "qa_g.route"), expected_route, "qa_g.route")
        bver = require_str(gb["browser"], "qa_g.browser")
        require_str(gb["main_replay_id"], "qa_g.main_replay_id")
        require_str(gb["counterfactual_replay_id"], "qa_g.counterfactual_replay_id")
        require_int(gb["restart_window_expected_disconnect_logs"], "qa_g.disconnect_logs", min_value=0)

        ws = require_dict(
            gb["ws_delivery"],
            "qa_g.ws_delivery",
            required_keys=("rows_received", "batches_received", "utf8_bytes", "replay_wall_ms", "ws_errors"),
        )
        require_int(ws["batches_received"], "qa_g.ws.batches", min_value=1)
        require_int(ws["utf8_bytes"], "qa_g.ws.bytes", min_value=1)
        require_int(ws["replay_wall_ms"], "qa_g.ws.wall_ms", min_value=0)
        assert_equal(require_int(ws["rows_received"], "qa_g.ws.rows_received"), 34334, "qa_g.ws.rows_received")
        assert_equal(len(require_typed_list(ws["ws_errors"], "qa_g.ws.ws_errors", require_str)), 0, "qa_g.ws.ws_errors")

        sel = require_dict(
            gb["scenario_selector"],
            "qa_g.scenario_selector",
            required_keys=("total_options", "has_main_tagged_replay", "excludes_tagless_core_deployment"),
        )
        require_int(sel["total_options"], "qa_g.sel.total_options", min_value=1)
        assert_true(require_bool(sel["has_main_tagged_replay"], "qa_g.sel.main"), "has_main_tagged_replay False")
        assert_true(
            require_bool(sel["excludes_tagless_core_deployment"], "qa_g.sel.excludes_core"),
            "excludes_tagless_core_deployment False",
        )

        dom = require_dict(
            gb["dom_contract"],
            "qa_g.dom_contract",
            required_keys=(
                "mode_badges",
                "features_and_units",
                "gate1_six_scorers_separated_from_5_features",
                "source_timestamp_rendered_in_seconds_not_1970_utc",
                "compare_table_headers",
                "actual_core_regimes_in_meta",
                "ui_minor_observation_compare_header_hardcodes_k3",
            ),
        )
        require_typed_list(dom["mode_badges"], "qa_g.dom.mode_badges", require_str, non_empty=True)
        require_typed_list(
            dom["features_and_units"],
            "qa_g.dom.features_and_units",
            lambda v, lbl: require_typed_map(
                v, lbl, require_str, exact_keys=("name", "engine_unit", "sample_raw_label")
            ),
            expected_len=5,
        )
        require_typed_list(dom["compare_table_headers"], "qa_g.dom.compare_headers", require_str, non_empty=True)
        require_int(dom["actual_core_regimes_in_meta"], "qa_g.dom.regimes", min_value=1)
        require_bool(dom["ui_minor_observation_compare_header_hardcodes_k3"], "qa_g.dom.k3_minor")
        assert_true(
            require_bool(dom["gate1_six_scorers_separated_from_5_features"], "qa_g.dom.gate1_sep"),
            "gate1_six_scorers_separated_from_5_features False",
        )
        assert_true(
            require_bool(dom["source_timestamp_rendered_in_seconds_not_1970_utc"], "qa_g.dom.ts"),
            "source_timestamp_rendered_in_seconds_not_1970_utc False",
        )

        ic = require_dict(
            gb["inspect_and_clocks"],
            "qa_g.inspect_and_clocks",
            required_keys=(
                "phase2_hold_inspect",
                "episode_modal_three_clocks",
                "real_gap_vs_simulated_outage_distinguished",
                "counterfactual_tag_badge_verified",
            ),
        )
        require_dict(ic["phase2_hold_inspect"], "qa_g.ic.hold", non_empty=True)
        require_dict(ic["episode_modal_three_clocks"], "qa_g.ic.clocks", non_empty=True)
        assert_true(
            require_bool(ic["real_gap_vs_simulated_outage_distinguished"], "qa_g.ic.gap"),
            "real_gap_vs_simulated_outage_distinguished False",
        )
        assert_true(
            require_bool(ic["counterfactual_tag_badge_verified"], "qa_g.ic.cf_badge"),
            "counterfactual_tag_badge_verified False",
        )

        io_op = require_dict(
            gb["interactive_operations"],
            "qa_g.interactive_operations",
            required_keys=(
                "seek_target_rows_after_truncate",
                "boot_before_restart",
                "boot_after_restart",
                "ws_reconnect_after_backend_execv_verified",
                "ui_checkpoint_save_and_restore_banner",
                "fresh_tab_ws_full_resync_footer",
            ),
        )
        require_int(io_op["seek_target_rows_after_truncate"], "qa_g.io.seek_rows", min_value=0)
        require_str(io_op["ui_checkpoint_save_and_restore_banner"], "qa_g.io.banner")
        require_str(io_op["fresh_tab_ws_full_resync_footer"], "qa_g.io.footer")
        assert_true(
            require_bool(io_op["ws_reconnect_after_backend_execv_verified"], "qa_g.io.ws_reconnect"),
            "ws_reconnect_after_backend_execv_verified False",
        )
        assert_true(
            require_str(io_op["boot_before_restart"], "qa_g.boot_before")
            != require_str(io_op["boot_after_restart"], "qa_g.boot_after"),
            "qa_g boot_id did not change across backend restart",
        )

        vp = require_dict(
            gb["viewports"],
            "qa_g.viewports",
            required_keys=("verified_widths", "width_1280_layout", "screenshots"),
        )
        assert_equal(vp["verified_widths"], [1920, 1280], "qa_g.verified_widths")
        require_typed_list(vp["screenshots"], "qa_g.screenshots", require_str, non_empty=True)
        w1280 = require_dict(
            vp["width_1280_layout"],
            "qa_g.vp.width_1280_layout",
            required_keys=("innerWidth", "docScrollWidth", "panelsVisible"),
        )
        require_int(w1280["innerWidth"], "qa_g.w1280.innerWidth", min_value=1)
        assert_true(
            require_int(w1280["docScrollWidth"], "qa_g.w1280.scroll") <= 1280,
            "width_1280_layout horizontal overflow detected",
        )
        assert_equal(require_int(w1280["panelsVisible"], "qa_g.w1280.panels"), 8, "qa_g.w1280.panelsVisible")

        require_dict(
            gb["browser_performance_metrics"],
            "qa_g.perf_metrics",
            required_keys=("before_replay", "after_34334_rows"),
        )
        assert_equal(
            len(require_typed_list(gb["console_errors"], "qa_g.console_errors", require_str)), 0, "qa_g.console_errors"
        )
        assert_equal(
            len(require_typed_list(gb["page_errors"], "qa_g.page_errors", require_str)), 0, "qa_g.page_errors"
        )
        if expected_route is None:
            cache["g_browser"] = gb
        return {"browser": bver, "ws_rows_received": 34334}

    gate.run_required(
        "p2.qa_g_chromium_ui", "QA-G 実 Chromium 34,334 行完走・UI 契約・WS 自動再接続監査", check_qa_g_browser
    )

    # 13-20. QA-I Non-regression gates (covering all 14 remaining QA-I raw files)
    def check_i_syn_matrix(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        mx = target_store.load("qa_i_synthetic_matrix.json")
        require_dict(mx, "i_matrix", required_keys=("route", "scenarios", "stage2"))
        assert_equal(require_str(mx["route"], "i_matrix.route"), expected_route, "i_matrix.route")
        scenarios = require_dict(mx["scenarios"], "i_matrix.scenarios", required_keys=EXPECTED_SYNTHETIC_SCENARIOS)
        cand_total = 0
        mm_total = 0
        for sname in sorted(EXPECTED_SYNTHETIC_SCENARIOS):
            sd = require_dict(
                scenarios[sname],
                f"i_matrix.{sname}",
                required_keys=("baseline", "candidate", "m02_only_differences"),
            )
            require_dict(sd["m02_only_differences"], f"i_matrix.{sname}.m02")
            for side in ("baseline", "candidate"):
                side_d = require_dict(
                    sd[side],
                    f"i_matrix.{sname}.{side}",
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
                require_int(side_d["rows"], f"i_matrix.{sname}.{side}.rows", min_value=1)
                require_str(side_d["observations_sha256"], f"i_matrix.{sname}.{side}.sha")
                checks_d = require_typed_map(
                    side_d["checks"],
                    f"i_matrix.{sname}.{side}.checks",
                    lambda v, lbl: require_int(v, lbl, min_value=0),
                    non_empty=True,
                )
                sc = sum(checks_d.values())
                if side == "candidate":
                    cand_total += sc
                mm_d = require_typed_map(
                    side_d["mismatches"],
                    f"i_matrix.{sname}.{side}.mismatches",
                    lambda v, lbl: require_int(v, lbl, min_value=0),
                )
                mm_total += sum(mm_d.values())
        stage2 = require_typed_list(mx["stage2"], "i_matrix.stage2", _validate_matrix_stage2_row, non_empty=True)
        assert_equal(cand_total, 92445, "i_matrix.comparisons_total")
        assert_equal(mm_total, 0, "i_matrix.mismatches_total")
        assert_equal(len(stage2), 6, "i_matrix.stage2 rows")
        if expected_route == "Standard":
            cache["i_matrix"] = mx
        return {"comparisons_total": cand_total, "mismatches": mm_total}

    gate.run_required(
        "p2.qa_i_synthetic_matrix", "QA-I 合成 7 シナリオ数値オラクル（92,445 比較・不一致 0）", check_i_syn_matrix
    )

    def check_i_syn_browser(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        br = target_store.load("qa_i_synthetic_browser.json")
        require_dict(br, "i_syn_browser", required_keys=("browser", "route", "stage2", "scenarios", "errors"))
        assert_equal(require_str(br["route"], "i_syn_browser.route"), expected_route, "i_syn_browser.route")
        require_str(br["browser"], "i_syn_browser.browser")
        scenarios = require_dict(br["scenarios"], "i_syn_browser.scenarios", required_keys=EXPECTED_SYNTHETIC_SCENARIOS)
        for sname in sorted(EXPECTED_SYNTHETIC_SCENARIOS):
            sd = require_dict(scenarios[sname], f"i_syn_browser.{sname}", non_empty=True)
            if "rows" not in sd or "websocket_matches_rest" not in sd:
                raise EvidenceSchemaError(f"i_syn_browser.{sname}: missing 'rows' or 'websocket_matches_rest'")
            require_int(sd["rows"], f"i_syn_browser.{sname}.rows", min_value=1)
            assert_true(
                require_bool(sd["websocket_matches_rest"], f"i_syn_browser.{sname}.ws_matches"),
                f"i_syn_browser.{sname}.websocket_matches_rest is False",
            )
        assert_equal(
            len(require_typed_list(br["errors"], "i_syn_browser.errors", require_str)), 0, "i_syn_browser.errors"
        )
        assert_equal(
            len(require_typed_list(br["stage2"], "i_syn_browser.stage2", _validate_browser_stage2_row, non_empty=True)),
            6,
            "i_syn_browser.stage2",
        )
        if expected_route == "Standard":
            cache["i_syn_browser"] = br
        return {"scenarios_passed": 7}

    gate.run_required(
        "p2.qa_i_synthetic_browser", "QA-I 合成 7 シナリオ実 Chromium 非回帰（7/7・エラー 0）", check_i_syn_browser
    )

    def check_i_state(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        ss = target_store.load("qa_i_state_machine.json")
        require_dict(ss, "i_state", required_keys=("routes", "counts", "failures", "seconds"))
        require_float(ss["seconds"], "i_state.seconds", min_value=0.0)
        assert_equal(ss["routes"], {"core": expected_route, "phase2": expected_route}, "i_state.routes")
        counts = require_typed_map(
            ss["counts"],
            "i_state.counts",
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
        assert_equal(counts["transitions"], 130, "i_state.transitions")
        assert_equal(
            len(require_typed_list(ss["failures"], "i_state.failures", _validate_failure_entry)), 0, "i_state.failures"
        )
        if expected_route == "Standard":
            cache["i_state"] = ss
        return {"transitions": 130, "failures": 0}

    gate.run_required("p2.qa_i_state_machine", "QA-I カタログ有効下の状態機械走査（130 遷移・失敗 0）", check_i_state)

    def check_i_cp1_fault(
        target_store: RawEvidenceStore = store,
        expected_route: str | None = None,
    ) -> dict[str, Any]:
        df = target_store.load("qa_i_cp1_fault.json")
        require_dict(
            df,
            "i_fault",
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
            assert_equal(require_str(df.get("route"), "i_fault.route"), expected_route, "i_fault.route")
        require_str(df["suite"], "i_fault.suite")
        require_float(df["elapsed_seconds"], "i_fault.elapsed_seconds", min_value=0.0)
        assert_true("ext4" in require_str(df["backing_filesystem"], "i_fault.fs"), "i_fault fs must be ext4")
        assert_true(require_bool(df["all_passed"], "i_fault.all_passed"), "i_fault.all_passed is False")
        cases = require_typed_list(
            df["boundary_fault_cases"],
            "i_fault.cases",
            lambda c, lbl: (
                require_dict(c, lbl, required_keys=("case", "passed")),
                require_str(c["case"], f"{lbl}.case"),
                require_bool(c["passed"], f"{lbl}.passed"),
                c,
            )[-1],
            non_empty=True,
        )
        assert_equal(len(cases), 15, "i_fault.boundary_fault_cases count")
        for idx, c in enumerate(cases):
            assert_true(c["passed"], f"i_fault case {idx} failed")
        tmpfs = require_dict(
            df["real_kernel_tmpfs_enospc"],
            "i_fault.tmpfs",
            required_keys=("supported", "ok", "first_checkpoint", "enospc_status"),
        )
        require_str(tmpfs["first_checkpoint"], "i_fault.tmpfs.ckpt")
        assert_true(require_bool(tmpfs["supported"], "i_fault.tmpfs.supported"), "i_fault tmpfs unsupported")
        assert_true(require_bool(tmpfs["ok"], "i_fault.tmpfs.ok"), "i_fault tmpfs failed")
        assert_equal(require_int(tmpfs["enospc_status"], "i_fault.tmpfs.status"), 503, "i_fault tmpfs status")
        require_typed_map(
            df["volatile_power_loss_simulation"],
            "i_fault.vps",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            exact_keys=(
                "total_persistence_syscalls_traced",
                "crash_images_evaluated",
                "crash_images_booted_and_verified",
                "post_crash_checkpoint_restores_verified",
                "committed_milestones_verified",
            ),
        )
        if expected_route is None:
            cache["i_fault"] = df
        return {"boundary_cases": "15/15"}

    gate.run_required(
        "p2.qa_i_cp1_fault", "QA-I Control-P1 障害注入（15/15＋カーネル tmpfs ENOSPC）", check_i_cp1_fault
    )

    def check_i_conc(
        target_store: RawEvidenceStore = store,
        expected_route: str | None = None,
    ) -> dict[str, Any]:
        dc = target_store.load("qa_i_concurrency.json")
        require_dict(
            dc,
            "i_conc",
            required_keys=("suite", "backing_filesystem", "elapsed_seconds", "all_passed", "concurrency_cases"),
            optional_keys=("route",),
        )
        if expected_route is not None:
            assert_equal(require_str(dc.get("route"), "i_conc.route"), expected_route, "i_conc.route")
        require_str(dc["suite"], "i_conc.suite")
        require_float(dc["elapsed_seconds"], "i_conc.elapsed_seconds", min_value=0.0)
        assert_true("ext4" in require_str(dc["backing_filesystem"], "i_conc.fs"), "i_conc fs must be ext4")
        assert_true(require_bool(dc["all_passed"], "i_conc.all_passed"), "i_conc.all_passed is False")
        cases = require_typed_list(
            dc["concurrency_cases"],
            "i_conc.cases",
            lambda c, lbl: (
                require_dict(c, lbl, required_keys=("case", "passed")),
                require_str(c["case"], f"{lbl}.case"),
                require_bool(c["passed"], f"{lbl}.passed"),
                c,
            )[-1],
            non_empty=True,
        )
        assert_equal(len(cases), 7, "i_conc.concurrency_cases count")
        for idx, c in enumerate(cases):
            assert_true(c["passed"], f"i_conc case {idx} failed")
        if expected_route is None:
            cache["i_conc"] = dc
        return {"concurrency_cases": "7/7"}

    gate.run_required("p2.qa_i_concurrency", "QA-I プロセス間排他ハーネス（7/7）", check_i_conc)

    def check_i_p11(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        ip = target_store.load("qa_i_control_p11.json")
        require_dict(
            ip,
            "i_p11",
            required_keys=(
                "requested_route",
                "bootstrap_syscalls",
                "publication_sigkill_and_contender",
                "bootstrap_sigkill_and_contender",
                "pass",
                "seconds",
            ),
        )
        require_float(ip["seconds"], "i_p11.seconds", min_value=0.0)
        assert_equal(require_str(ip["requested_route"], "i_p11.route"), expected_route, "i_p11.requested_route")
        assert_true(require_bool(ip["pass"], "i_p11.pass"), "i_p11.pass is False")
        sc = require_typed_list(
            ip["bootstrap_syscalls"],
            "i_p11.bootstrap_syscalls",
            lambda item, lbl: (
                require_dict(
                    item,
                    lbl,
                    required_keys=("step", "phase", "fault", "interrupted", "cold", "again", "pass"),
                ),
                require_bool(item["pass"], f"{lbl}.pass"),
                item,
            )[-1],
            non_empty=True,
        )
        assert_equal(len(sc), 50, "i_p11.bootstrap_syscalls count")
        for idx, item in enumerate(sc):
            assert_true(item["pass"], f"i_p11 bootstrap_syscalls[{idx}] failed")
        for sec in ("publication_sigkill_and_contender", "bootstrap_sigkill_and_contender"):
            blk = require_dict(ip[sec], f"i_p11.{sec}", required_keys=("execution_paths", "checks", "pass"))
            assert_equal(
                blk["execution_paths"],
                {"core": expected_route, "phase2": expected_route},
                f"i_p11.{sec}.paths",
            )
            checks = require_typed_map(blk["checks"], f"i_p11.{sec}.checks", require_bool, non_empty=True)
            assert_true(require_bool(blk["pass"], f"i_p11.{sec}.pass"), f"i_p11.{sec} failed")
            for ck, cv in checks.items():
                assert_true(cv, f"i_p11.{sec}.checks.{ck} False")
        if expected_route == "Standard":
            cache["i_p11"] = ip
        return {"bootstrap_syscalls": "50/50"}

    gate.run_required("p2.qa_i_control_p11", "QA-I Control-P1.1 初回発番・公開境界（50/50）", check_i_p11)

    def check_i_pr15_17(
        target_store: RawEvidenceStore = store,
        expected_route: str = "Standard",
    ) -> dict[str, Any]:
        p15 = target_store.load("qa_i_pr15.json")
        p16 = target_store.load("qa_i_pr16.json")
        p17 = target_store.load("qa_i_pr17.json")
        _check_pr_three_case_probe(
            p15,
            "i_pr15",
            ("retry_unsynced_ancestor", "interrupted_auto_rotation", "unsynced_publication_after_process_death"),
            expected_route=expected_route,
        )
        _check_pr_three_case_probe(
            p16,
            "i_pr16",
            (
                "nested_parent_creation",
                "cold_restart_after_root_parent_error",
                "contender_during_unresolved_publication",
            ),
            expected_route=expected_route,
        )
        _check_pr_three_case_probe(
            p17,
            "i_pr17",
            ("contend_at_catalog_commit", "alias_after_failed_root_parent", "healthy_alias_immediate_restore"),
            expected_route=expected_route,
        )
        if expected_route == "Standard":
            cache["i_pr15"] = p15
            cache["i_pr16"] = p16
            cache["i_pr17"] = p17
        return {"historical_cases_passed": "9/9"}

    gate.run_required("p2.qa_i_historical_pr15_to_17", "QA-I PR #15〜#17 固定耐久性プローブ（9/9）", check_i_pr15_17)

    def check_i_d33_invariants(
        target_store: RawEvidenceStore = store,
        expected_route: str | None = None,
    ) -> dict[str, Any]:
        r01 = target_store.load("qa_i_d33_r01.json")
        r02 = target_store.load("qa_i_d33_r02.json")
        r03 = target_store.load("qa_i_d33_r03.json")
        rm = target_store.load("qa_i_d33_rootmove.json")
        vw = target_store.load("qa_i_d33_view.json")
        cr = target_store.load("qa_i_d33_crashmodel.json")

        for doc_obj, doc_lbl, req_k in (
            (r01, "i_r01", ("summary", "results")),
            (r02, "i_r02", ("summary", "results")),
            (r03, "i_r03", ("pass", "checks", "same_as_real_path", "results")),
            (rm, "i_rootmove", EXPECTED_ROOTMOVE_MODES),
            (
                vw,
                "i_view",
                ("V1_view_removed_offline", "V2_catalog_removed_offline", "V3_view_removed_while_owner_runs"),
            ),
            (
                cr,
                "i_crash",
                (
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
            ),
        ):
            require_dict(doc_obj, doc_lbl, required_keys=req_k, optional_keys=("route",))
            if expected_route is not None:
                assert_equal(require_str(doc_obj.get("route"), f"{doc_lbl}.route"), expected_route, f"{doc_lbl}.route")

        s1 = require_dict(r01["summary"], "i_r01.summary", required_keys=("cases", "passed"))
        assert_equal(require_int(s1["cases"], "i_r01.cases"), 4, "i_r01.cases")
        assert_equal(require_int(s1["passed"], "i_r01.passed"), 4, "i_r01.passed")
        r01_res = require_dict(r01["results"], "i_r01.results", required_keys=EXPECTED_R01_KEYS)
        for ck in EXPECTED_R01_KEYS:
            cv = require_dict(r01_res[ck], f"i_r01.{ck}", required_keys=("evidence", "checks", "pass"))
            require_typed_map(cv["checks"], f"i_r01.{ck}.checks", require_bool, non_empty=True)
            assert_true(require_bool(cv["pass"], f"i_r01.{ck}.pass"), f"i_r01.{ck}")

        s2 = require_dict(r02["summary"], "i_r02.summary", required_keys=("boundaries", "passed"))
        assert_equal(require_int(s2["boundaries"], "i_r02.boundaries"), 10, "i_r02.boundaries")
        assert_equal(require_int(s2["passed"], "i_r02.passed"), 10, "i_r02.passed")
        r02_items = require_typed_list(
            r02["results"], "i_r02.results", lambda v, lbl: require_dict(v, lbl, non_empty=True), non_empty=True
        )
        assert_equal(len(r02_items), 10, "i_r02.results count")
        for idx, item in enumerate(r02_items):
            jd = require_dict(
                item.get("judgement"),
                f"i_r02[{idx}].judgement",
                required_keys=("checks", "pass", "next_owner_publishes_id2", "next_owner_restore_id2_http"),
            )
            assert_true(require_bool(jd["pass"], f"i_r02[{idx}].judgement.pass"), f"i_r02[{idx}] failed")
            for ck, cv in require_typed_map(jd["checks"], f"i_r02[{idx}].checks", require_bool, non_empty=True).items():
                assert_true(cv, f"i_r02[{idx}].checks.{ck} False")

        assert_true(require_bool(r03["pass"], "i_r03.pass"), "i_r03.pass is False")
        r03_same = require_typed_map(
            r03["same_as_real_path"], "i_r03.same_as_real_path", require_bool, exact_keys=EXPECTED_R03_MODES
        )
        r03_checks = require_dict(r03["checks"], "i_r03.checks", required_keys=EXPECTED_R03_MODES)
        for m in EXPECTED_R03_MODES:
            assert_true(r03_same[m], f"i_r03.same_as_real_path.{m} is False")
            for ck, cv in require_typed_map(r03_checks[m], f"i_r03.checks.{m}", require_bool, non_empty=True).items():
                assert_true(cv, f"i_r03.checks.{m}.{ck} False")

        for m in EXPECTED_ROOTMOVE_MODES:
            md = require_dict(rm[m], f"i_rm.{m}", non_empty=True)
            assert_true(require_bool(md.get("pass"), f"i_rm.{m}.pass"), f"i_rootmove.{m} failed")

        for vk in ("V1_view_removed_offline", "V2_catalog_removed_offline"):
            vc = require_dict(vw[vk], f"i_view.{vk}", required_keys=("ids", "reader", "next_owner", "checks", "pass"))
            require_typed_list(vc["ids"], f"i_view.{vk}.ids", require_str, non_empty=True)
            require_typed_map(vc["checks"], f"i_view.{vk}.checks", require_bool, non_empty=True)
            assert_true(require_bool(vc["pass"], f"i_view.{vk}"), f"i_view.{vk} failed")
        v3 = require_dict(
            vw["V3_view_removed_while_owner_runs"],
            "i_view.V3",
            required_keys=("ids", "observation", "saves_survive_restart"),
        )
        assert_true(require_bool(v3["saves_survive_restart"], "i_view.V3.survive"), "i_view.V3.saves_survive False")
        v3_obs = require_dict(
            v3["observation"],
            "i_view.V3.obs",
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
        assert_equal(require_int(v3_obs["restore_old_http"], "i_view.V3.http"), 200, "i_view.V3.restore_old_http")
        cat3 = require_typed_list(v3_obs["catalog_after_new_save"], "i_view.V3.cat", require_str, non_empty=True)
        vw3 = require_typed_list(v3_obs["view_after_new_save"], "i_view.V3.view", require_str, non_empty=True)
        assert_equal(len(cat3), 3, "i_view.V3.catalog count")
        assert_equal(cat3, vw3, "i_view.V3.catalog == view")

        require_float(cr["seconds"], "i_crash.seconds", min_value=0.0)
        assert_true(require_bool(cr["pass"], "i_crash.pass"), "i_crash.pass is False")
        variants = require_dict(cr["variants"], "i_crash.variants", required_keys=EXPECTED_CRASH_VARIANTS)
        tot_img = 0
        unhealthy = 0
        for k in EXPECTED_CRASH_VARIANTS:
            vd = require_dict(
                variants[k],
                f"i_cr.{k}",
                required_keys=("images", "unique", "unhealthy_uncommitted", "failures"),
            )
            tot_img += require_int(vd["images"], f"i_cr.{k}.img", min_value=1)
            require_int(vd["unique"], f"i_cr.{k}.uniq", min_value=0)
            unhealthy += require_int(vd["unhealthy_uncommitted"], f"i_cr.{k}.unh", min_value=0)
            assert_equal(require_int(vd["failures"], f"i_cr.{k}.fail", min_value=0), 0, f"i_cr.{k}.failures")
        assert_equal(tot_img, 1653, "i_crash.total_images")
        assert_equal(unhealthy, 0, "i_crash.unhealthy_uncommitted")
        assert_equal(
            len(require_typed_list(cr["failures"], "i_crash.failures", _validate_failure_entry)), 0, "i_crash.failures"
        )

        if expected_route is None:
            cache.update({"i_r01": r01, "i_r02": r02, "i_r03": r03, "i_rootmove": rm, "i_view": vw, "i_crash": cr})
        return {"crash_images": tot_img, "r01": "4/4", "r02": "10/10"}

    gate.run_required(
        "p2.qa_i_d33_and_p11_invariants", "QA-I D-33 R01〜R03・D33-A01〜A03（I-1〜I-17）非回帰", check_i_d33_invariants
    )

    # 21. Cross-evidence consistency across all independent raw outputs
    def check_cross_evidence_consistency() -> dict[str, Any]:
        required_keys = ("abcde", "d1_cli", "d1_ver", "d2_full", "f3h")
        if not all(k in cache for k in required_keys):
            raise EvidenceSchemaError("prerequisite raw evidence missing for cross-evidence consistency check")
        ab = cache["abcde"]
        d1c = cache["d1_cli"]
        d1v = cache["d1_ver"]
        d2f = cache["d2_full"]
        fh = cache["f3h"]

        ab_raw_sha = require_str(get_path(ab, ("qa_a_machine_usage", "numbered_10col_cut_sha256"), "abcde"), "ab_sha")
        d1v_raw_sha = require_str(d1v.get("independent_raw_cut_sha256"), "d1v.independent_raw_cut_sha256")
        assert_equal(ab_raw_sha, d1v_raw_sha, "cross-file m_384 numbered raw cut SHA-256")

        ab_core_sc = get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "core_status_counts"), "abcde")
        assert_equal(ab_core_sc, d1c["status_counts"], "cross-file Core status counts (direct wheel vs CLI)")
        assert_equal(ab_core_sc, d1v["status_counts"], "cross-file Core status counts (direct wheel vs verify_core)")

        ab_p2_sc = get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "phase2_status_counts"), "abcde")
        assert_equal(ab_p2_sc, EXPECTED_PHASE2_STATUS_COUNTS, "direct-wheel Phase 2 status counts")

        expected_http_sc = {
            **{f"core:{sk}": cnt for sk, cnt in EXPECTED_CORE_STATUS_COUNTS.items()},
            **{f"phase2:{sk}": cnt for sk, cnt in EXPECTED_PHASE2_STATUS_COUNTS.items()},
        }
        http_sc = get_path(fh, ("continuous_summary", "status_counts"), "f3h")
        rest_sc = get_path(fh, ("restored_summary", "status_counts"), "f3h")
        assert_equal(http_sc, expected_http_sc, "cross-file HTTP continuous status_counts")
        assert_equal(http_sc, rest_sc, "cross-file continuous vs restored HTTP status_counts")

        ab_joint = require_dict(
            get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "joint_comparison"), "abcde"),
            "ab_joint",
            required_keys=(
                "core_alarm",
                "phase2_alarm",
                "core_normal_to_phase2_alarm",
                "core_alarm_to_phase2_normal",
                "status_pair_breakdown",
            ),
        )
        require_typed_map(
            ab_joint["status_pair_breakdown"],
            "ab_joint.status_pair_breakdown",
            lambda v, lbl: require_int(v, lbl, min_value=0),
            non_empty=True,
        )
        assert_equal(
            {
                "jointly_observable_rows": require_int(
                    get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "jointly_observable_rows"), "abcde"),
                    "ab.joint_rows",
                ),
                "core_alarm": require_int(ab_joint["core_alarm"], "ab_joint.core_alarm"),
                "phase2_alarm": require_int(ab_joint["phase2_alarm"], "ab_joint.phase2_alarm"),
                "core_normal_to_phase2_alarm": require_int(
                    ab_joint["core_normal_to_phase2_alarm"], "ab_joint.cn2a"
                ),
                "core_alarm_to_phase2_normal": require_int(
                    ab_joint["core_alarm_to_phase2_normal"], "ab_joint.ca2n"
                ),
            },
            d2f["jointly_observable_summary"],
            "cross-file jointly observable summary (direct wheel vs HTTP export)",
        )
        return {"verified_cross_links": 6}

    gate.run_required(
        "p2.cross_evidence_consistency",
        "28 生証拠ファイル間のハッシュ・状態件数・共同観測集計の相互整合",
        check_cross_evidence_consistency,
    )

    # Independent real-Optimized mandatory audit suite (ONLY when --optimized-raw-dir is provided)
    opt_host_eligible = bool(cache.get("opt_host_cpu_eligible", False))
    opt_route_selected = bool(cache.get("opt_route_selected_without_fallback", False))
    opt_selected_paths = dict(cache.get("opt_selected_execution_paths", {"core": "Standard", "phase2": "Standard"}))
    opt_audit_completed = False

    if optimized_raw_dir is not None:
        opt_resolved = optimized_raw_dir.resolve()
        opt_store = RawEvidenceStore(opt_resolved)

        def check_opt_provenance_and_eligibility() -> dict[str, Any]:
            if not opt_resolved.is_dir():
                raise EvidenceSchemaError(f"optimized_raw_dir does not exist or is not a directory: {opt_resolved}")
            forbidden_roots = (
                raw_dir.resolve(),
                dev_c5_path.resolve().parent,
                (REPO / "docs/qa/control-p2").resolve(),
                (REPO / "docs/qa/control-p1-1").resolve(),
            )
            for froot in forbidden_roots:
                if opt_resolved == froot or froot in opt_resolved.parents:
                    raise EvidenceFailureError(
                        f"optimized_raw_dir {opt_resolved} aliases Standard or developer directory {froot}"
                    )
            dev_sha = cache.get("dev_c5_sha256")
            if dev_sha:
                for candidate_json in sorted(opt_resolved.glob("*.json")):
                    if sha256_path(candidate_json) == dev_sha:
                        raise EvidenceFailureError(
                            f"optimized_raw_dir file {candidate_json.name} reuses developer Optimized record"
                        )
            opt_d3 = opt_store.load("qa_d3_execution_routes.json")
            req_opt = require_dict(opt_d3.get("requested_Optimized_result"), "opt_d3.requested_Optimized_result")
            c_info = validate_execution_info(req_opt.get("core_execution_info"), "opt_d3.core_execution_info")
            p_info = validate_execution_info(req_opt.get("phase2_execution_info"), "opt_d3.phase2_execution_info")
            elig = require_bool(req_opt.get("genuine_optimized_eligible"), "opt_d3.genuine_optimized_eligible")
            assert_true(
                elig and c_info["path"] == "Optimized" and p_info["path"] == "Optimized",
                "optimized_raw_dir host is not eligible or fell back to Standard",
            )
            return {"host_cpu_eligible": True, "route_selected_without_fallback": True}

        prov_out = gate.run_required(
            "p2.opt.provenance_and_eligibility",
            "実 Optimized 独立監査ディレクトリの非別名性・非開発者流用・適格 CPU 経路選択確認",
            check_opt_provenance_and_eligibility,
        )
        if prov_out.status == "PASS":
            opt_host_eligible = True
            opt_route_selected = True
            opt_selected_paths = {"core": "Optimized", "phase2": "Optimized"}

        def check_opt_cross_route() -> dict[str, Any]:
            if "opt_f3h" not in cache or "f3h" not in cache or "opt_d2_full" not in cache or "d2_full" not in cache:
                raise EvidenceSchemaError("prerequisite Standard/Optimized HTTP evidence missing for cross-route check")
            assert_equal(
                cache["opt_f3h"]["continuous_summary"]["status_counts"],
                cache["f3h"]["continuous_summary"]["status_counts"],
                "Optimized vs Standard HTTP continuous status_counts",
            )
            assert_equal(
                cache["opt_f3h"]["restored_summary"]["status_counts"],
                cache["f3h"]["restored_summary"]["status_counts"],
                "Optimized vs Standard HTTP restored status_counts",
            )
            assert_equal(
                cache["opt_d2_full"]["jointly_observable_summary"],
                cache["d2_full"]["jointly_observable_summary"],
                "Optimized vs Standard jointly_observable_summary",
            )
            return {"cross_route_status_parity": True}

        opt_outcomes = [
            gate.run_required(
                "p2.opt.qa_d1_core_only_oracles",
                "実 Optimized QA-D1 Core 単独配備 34,333 行オラクル一致",
                lambda: check_qa_d1(opt_store, "Optimized"),
            ),
            gate.run_required(
                "p2.opt.qa_d2_tagged_wheel_oracles",
                "実 Optimized QA-D2 タグ付き Core／Phase 2 直接 wheel オラクル（314,603＋248,832）",
                lambda: check_qa_d2(opt_store, "Optimized"),
            ),
            gate.run_required(
                "p2.opt.qa_e_counterfactual_tag_swap",
                "実 Optimized QA-E P1b 反事実タグ置換 6 窓配備比較",
                lambda: check_qa_e(opt_store, "Optimized"),
            ),
            gate.run_required(
                "p2.opt.qa_f3_h_midpoint_restore_and_http",
                "実 Optimized QA-F3/H 中央 17,166 行別プロセス復元・全 34,334 記録一致",
                lambda: check_qa_f3_h(opt_store, "Optimized"),
            ),
            gate.run_required(
                "p2.opt.qa_g_chromium_ui",
                "実 Optimized QA-G 実 Chromium 34,334 行完走・UI／WS 契約監査",
                lambda: check_qa_g_browser(opt_store, "Optimized"),
            ),
            gate.run_required(
                "p2.opt.qa_i_non_regression",
                "実 Optimized QA-I 全非回帰スイート（合成 7 シナリオ・状態機械・CP1・P1.1・D-33）",
                lambda: {
                    **check_i_syn_matrix(opt_store, "Optimized"),
                    **check_i_syn_browser(opt_store, "Optimized"),
                    **check_i_state(opt_store, "Optimized"),
                    **check_i_cp1_fault(opt_store, "Optimized"),
                    **check_i_conc(opt_store, "Optimized"),
                    **check_i_p11(opt_store, "Optimized"),
                    **check_i_pr15_17(opt_store, "Optimized"),
                    **check_i_d33_invariants(opt_store, "Optimized"),
                },
            ),
            gate.run_required(
                "p2.opt.cross_route_consistency",
                "実 Optimized 独立実行結果と Standard 独立実行結果の状態件数・共同観測完全一致",
                check_opt_cross_route,
            ),
        ]
        opt_audit_completed = prov_out.status == "PASS" and all(c.status == "PASS" for c in opt_outcomes)
    else:
        opt_unexec_reason = (
            "監査ホスト CPU は実 Optimized 適格かつ execution_info 経路選択は確認済だが、"
            "独立した実 Optimized 必須試験スイートの完了証拠（--optimized-raw-dir）が未提出のため未承認"
            "（CPU 適格性・execution_info 取得・開発者提出実測は独立監査完了として扱わない）"
            if opt_host_eligible
            else (
                "監査ホスト Intel Xeon は実 Optimized 非適格のため未実行"
                "（Standard フォールバックは合格不計上；開発者提出 AMD EPYC 9V74 記録との相互整合のみ確認）"
            )
        )
        gate.add_unexecuted(
            "p2.real_optimized_route",
            "実 Optimized 演算経路の監査ホスト上での独立実行",
            opt_unexec_reason,
            required=("Optimized" in required_routes),
        )

    gate.add_unexecuted(
        "p2.four_day_1x_realtime_endurance",
        "通常速度（1x = 10 秒周期）での 4 日間連続実時間稼働耐久試験",
        "MAX 再生完走（34,334 記録）および 1x 単発ティック・一時停止安定性のみ検証、96 時間壁時計連続運転は未実施",
        required=False,
    )
    gate.add_unexecuted(
        "p2.physical_power_loss",
        "物理電源断およびストレージデバイスの揮発ライトキャッシュ偽装耐性試験",
        (
            "クラウド VM 環境のため物理電源断は未実施"
            "（揮発電源断モデル 1,653 像＋実 ext4＋カーネル tmpfs 実 ENOSPC のみ実施）"
        ),
        required=False,
    )
    gate.add_unexecuted(
        "p2.non_ext4_tmpfs_filesystems",
        "ext4 / tmpfs 以外のファイルシステム（XFS, Btrfs, NFS 等）およびブロックデバイス層 I/O 障害注入",
        "本監査環境では /dev/vda 実 ext4 と mount-namespace カーネル tmpfs のみ実施",
        required=False,
    )

    for item_id, desc, rationale in (
        (
            "p2.scope_fault_detection_accuracy",
            "実設備での故障検出性能・誤警報率の保証",
            "Control-P2 は記録実データの観測再現・配備同一性・管制統合を対象とし、検出性能主張を含まない",
        ),
        (
            "p2.scope_m384_ground_truth_health",
            "参照設備（m_384）の物理的な真の健全性証明",
            "Alibaba 公開トレースには設備故障の真値ラベルが含まれないため対象外",
        ),
        (
            "p2.scope_multi_equipment_continuous",
            "複数設備の常時監視および有界履歴保持（Control-P3 対象）",
            "単一設備 4 日間ローカル記録再生が Control-P2 の対象範囲",
        ),
        (
            "p2.scope_live_online_plc_connection",
            "実設備・PLC・ヒストリアンへのオンライン直接接続",
            "ローカル配備カタログからのオフライン記録再生に限定",
        ),
    ):
        gate.add_out_of_scope(item_id, desc, rationale)

    # Derive minor UI finding from raw browser DOM contract check unless overridden
    if findings_override is not None:
        findings = findings_override
    else:
        minors: list[dict[str, Any]] = []
        gb = cache.get("g_browser")
        if gb and gb.get("dom_contract", {}).get("ui_minor_observation_compare_header_hardcodes_k3") is True:
            minors.append(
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
                        "今回の単一設備ローカル再生受入（GO）は妨げない。次段で "
                        "meta?.boundaries.core.regimes から動的に 'CORE (K=...)' を描画するよう修正することを推奨。"
                    ),
                }
            )
        findings = {
            "critical": [],
            "major": [],
            "minor": minors,
            "observations": list(DEFAULT_OBSERVATIONS),
        }

    approved_routes = ["Standard", "Optimized"] if opt_audit_completed else ["Standard"]
    route_label = (
        "Standard／実 Optimized 両経路"
        if opt_audit_completed
        else "Standard 演算経路（実 Optimized 独立実行を除く）"
    )
    approved_scope = (
        f"単一設備のローカル記録実データ再生（{route_label} ＋ 実 ext4 ＋ カーネル tmpfs 実 ENOSPC；"
        "4 日間 1x 実時間連続耐久・物理電源断を除く）"
    )
    go_summary = (
        "必須監査ゲート全件の合格に基づき GO を導出した。"
        "Alibaba Cluster Trace v2018 親原本（batch_instance 13.5 億行を含む全原本 SHA-256 検証済）"
        "からの独立前処理・因果 C5 タグ再構築（未来非漏洩検証済）・LONGEST_CONTIGUOUS 参照構築・"
        "固定 wheel 直接オラクル（PR #2 固定投影 314,603 比較＋独立フルフィールド 248,832 比較・不一致 0）・"
        "P1b 反事実タグ置換 6 窓・配備同一性拒否 10/10・配備トランザクション 9/9・"
        "中央 17,166 行別プロセス復元完走一致・実 Chromium 34,334 行完走 UI/WS 監査・"
        "Control-P1.1／MVP 全非回帰スイートの合格を確認した。"
    )

    verdict, exit_code = gate.derive_verdict(
        findings=findings,
        approved_scope_when_go=approved_scope,
        approved_routes=approved_routes,
        go_summary=go_summary,
    )

    st = cache.get("i_static")
    d3 = cache.get("d3_routes")
    gb = cache.get("g_browser")
    ab = cache.get("abcde")
    d2f = cache.get("d2_full")
    d2p = cache.get("d2_pr2")
    fh = cache.get("f3h")
    dev_c5 = cache.get("dev_c5")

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
            "nsad_source": EXPECTED_NSAD_SOURCE_COMMIT,
            "nsad_frozen_tag": "v5.2.3",
            "nsad_frozen_tag_commit": "e00697c0b26bf0e66d32d7fd9341b113a2f557b3",
            "wheel_sha256": EXPECTED_WHEEL_SHA256,
            "wheel_sha256_matches_pin": bool(st["wheel_sha256_matches_pin"]) if st else False,
            "installed_wheel_files_verified": st["installed_wheel_files_verified"] if st else 0,
            "frozen_boundaries_zero_diff": bool(st["frozen_boundaries_zero_diff"]) if st else False,
            "research_code_runtime_contamination": st["research_code_runtime_contamination"] if st else None,
            "backend_tests_total": st["backend_pytest_total_passed"] if st else None,
        },
        "environment": {
            "cpu": (d3["host_cpu_model"] + " (2 vCPU)") if d3 else None,
            "platform": d3["platform"] if d3 else None,
            "node": st["node_version"] if st else None,
            "chromium": gb["browser"] if gb else None,
            "filesystems": {
                "real_ext4": "/dev/vda mounted on /var/lib/disk-mounts (ext4, used for all independent audit runs)",
                "kernel_tmpfs": "Linux mount-namespace size-bounded tmpfs via unshare -Ur -m (real kernel ENOSPC)",
                "root_overlay": "overlayfs on /",
            },
            "routes": {
                "Standard": {
                    "core": "Standard",
                    "phase2": "Standard",
                    "independent_audit_completed": "d2_full" in cache and "f3h" in cache,
                    "independently_executed": "d2_full" in cache and "f3h" in cache,
                },
                "Optimized": {
                    "host_cpu_eligible": opt_host_eligible,
                    "selected_execution_paths": opt_selected_paths,
                    "route_selection_verified_without_fallback": opt_route_selected,
                    "independent_audit_completed": opt_audit_completed,
                    "independently_executed": opt_audit_completed,
                    "developer_epyc_9v74_record_consistency_verified": dev_c5 is not None,
                    "developer_epyc_9v74_record_sha256": cache.get("dev_c5_sha256") if dev_c5 else None,
                },
            },
        },
        "qa_a_raw_archive_reconstruction": (
            {
                "a1_parent_batch_instance": cache["a1"],
                "a1_other_v2018_archives": ab["qa_a_archives"],
                "a2_machine_usage_scan": ab["qa_a_machine_usage"],
                "a2_canonical_csv_hashes": ab["qa_a_canonical_csv_hashes"],
                "a3_window_row_and_gap_counts": ab["qa_a_windows"],
            }
            if ab and "a1" in cache
            else None
        ),
        "qa_b_reference_construction": ab["qa_b_reference_structure"] if ab else None,
        "qa_c_causal_c5_tags": ab["qa_c_command_tags"] if ab else None,
        "qa_d_direct_wheel_numerical_oracle": (
            {
                "d1_core_cli_mismatches": cache["d1_cli"]["mismatches"],
                "d1_verify_core_mismatches": cache["d1_ver"]["full_frame_mismatches"],
                "d2_pr2_projection_checks": sum(d2p["checks"].values()),
                "d2_pr2_projection_mismatches": sum(d2p["mismatches"].values()) if d2p["mismatches"] else 0,
                "d2_full_field_checks": d2f["total_full_field_checks"],
                "d2_full_field_mismatches": d2f["mismatches"],
                "jointly_observable_summary": d2f["jointly_observable_summary"],
            }
            if d2f and d2p and "d1_cli" in cache and "d1_ver" in cache
            else None
        ),
        "qa_e_counterfactual_tag_swap": (
            {
                "direct_wheel_aggregated_transitions": ab["qa_e_counterfactual_tag_swap"]["aggregated_transitions"],
                "control_pairs_verified": len(cache["e_pairs"]["pairs"]),
            }
            if ab and "e_pairs" in cache
            else None
        ),
        "qa_f_deployment_and_persistence_adversarial": (
            {
                "f1_identity_rejections": cache["f124"]["f1_identity_rejections"]["passed"],
                "f2_f4_transactions": cache["f124"]["f2_and_f4_deployment_transactions"]["passed"],
                "f3_midpoint_17166_restored_vs_continuous": d2f["restored_vs_continuous"],
            }
            if d2f and "f124" in cache and fh
            else None
        ),
        "qa_g_chromium_ui_and_websocket": gb,
        "findings": findings,
        "excluded_from_go_claims": [
            item["description"] + " — " + item.get("detail", "") for item in verdict["out_of_scope_items"]
        ],
        "unexecuted": [item["description"] + " — " + item.get("detail", "") for item in verdict["unexecuted_items"]],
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

    evidence, exit_code = evaluate_p2(
        args.raw_dir.resolve(),
        required_routes=required_routes,
        optimized_raw_dir=args.optimized_raw_dir.resolve() if args.optimized_raw_dir else None,
        dev_c5_path=args.dev_c5_json.resolve(),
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
    raise SystemExit(main())
