#!/usr/bin/env python3
"""Aggregate raw Control-P2 independent audit JSON outputs into evidence.json.

Derives the overall verdict (GO / NO-GO / INDETERMINATE) and process exit code
(0 / 1 / 2) strictly from typed mandatory audit gates across all 27 raw JSON
evidence files (+ developer EPYC cross-route record) rather than hard-coding GO.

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
    require_number,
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
EXPECTED_CRASH_VARIANTS = ("base", "dev_reorder", "writeback", "torn", "dir_subset")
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
        "contract": ("PR #2 固定投影オラクル（314,603 比較）と Control-P2 新規プロビナンス・統合フィールドの検証範囲"),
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


def _check_pr_three_case_probe(obj: dict[str, Any], label: str, expected_cases: tuple[str, ...]) -> None:
    assert_equal(require_str(obj.get("route"), f"{label}.route"), "Standard", f"{label}.route")
    assert_true(require_bool(obj.get("all_passed"), f"{label}.all_passed"), f"{label}.all_passed is False")
    cases = require_dict(obj.get("cases"), f"{label}.cases", non_empty=True)
    assert_equal(set(cases.keys()), set(expected_cases), f"{label}.cases keys")
    for ck in expected_cases:
        cd = require_dict(cases.get(ck), f"{label}.cases.{ck}")
        assert_true(require_bool(cd.get("pass"), f"{label}.cases.{ck}.pass"), f"{label}.cases.{ck}.pass is False")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_dir", type=Path, help="Directory containing Control-P2 raw JSON outputs")
    parser.add_argument("out_evidence_json", type=Path, help="Destination path for aggregated evidence.json")
    parser.add_argument(
        "--require-route",
        action="append",
        choices=("Standard", "Optimized"),
        default=None,
        help="Require independent execution of the specified route(s) (default: Standard)",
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
        assert_equal(require_str(st.get("wheel_sha256"), "static.wheel_sha256"), EXPECTED_WHEEL_SHA256, "wheel_sha256")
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
        assert_equal(
            require_bool(st.get("research_code_runtime_contamination"), "static.research_code_runtime_contamination"),
            False,
            "static.research_code_runtime_contamination",
        )
        bp = require_int(st.get("backend_pytest_total_passed"), "static.backend_pytest_total_passed", min_value=0)
        assert_true(bp >= 161, f"static.backend_pytest_total_passed must be >= 161, got {bp}")
        if "backend_pytest_slice1_passed" in st and "backend_pytest_slice2_passed" in st:
            s1 = require_int(st.get("backend_pytest_slice1_passed"), "static.slice1", min_value=0)
            s2 = require_int(st.get("backend_pytest_slice2_passed"), "static.slice2", min_value=0)
            assert_equal(s1 + s2, bp, "static.backend_pytest slice1 + slice2 == total")
        fv = require_int(st.get("frontend_vitest_passed"), "static.frontend_vitest_passed")
        assert_equal(fv, 7, "static.frontend_vitest_passed")
        assert_equal(require_str(st.get("frontend_build"), "static.frontend_build"), "passed", "static.frontend_build")
        pip_c = require_str(st.get("pip_check"), "static.pip_check")
        assert_true("No broken requirements" in pip_c, f"static.pip_check failed: {pip_c!r}")
        ruff_c = require_str(st.get("ruff_backend_and_audit"), "static.ruff_backend_and_audit")
        assert_true("All checks passed" in ruff_c, f"static.ruff failed: {ruff_c!r}")
        require_str(st.get("node_version"), "static.node_version")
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
        pa = require_dict(a1.get("parent_archive"), "a1.parent_archive")
        assert_equal(require_int(pa.get("expected_bytes"), "a1.expected_bytes"), 21204654955, "a1.expected_bytes")
        assert_equal(require_int(pa.get("actual_bytes"), "a1.actual_bytes"), 21204654955, "a1.actual_bytes")
        exp_sha = "e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6"
        assert_equal(require_str(pa.get("expected_sha256"), "a1.expected_sha256"), exp_sha, "a1.expected_sha256")
        assert_equal(require_str(pa.get("actual_sha256"), "a1.actual_sha256"), exp_sha, "a1.actual_sha256")
        assert_true(require_bool(pa.get("sha256_verified"), "a1.sha256_verified"), "a1.sha256_verified is False")

        fts = require_dict(a1.get("full_table_scan"), "a1.full_table_scan")
        assert_equal(require_str(fts.get("target_machine"), "a1.target_machine"), "m_384", "a1.target_machine")
        assert_equal(require_int(fts.get("total_rows"), "a1.total_rows"), 1351255775, "a1.total_rows")
        assert_equal(require_int(fts.get("malformed_rows"), "a1.malformed_rows"), 0, "a1.malformed_rows")
        assert_equal(require_int(fts.get("matched_rows"), "a1.matched_rows"), 352562, "a1.matched_rows")
        assert_equal(require_int(fts.get("usable_rows"), "a1.usable_rows"), 352562, "a1.usable_rows")
        assert_equal(require_int(fts.get("nonpositive_start_rows"), "a1.nonpos"), 0, "a1.nonpositive_start_rows")
        assert_equal(require_int(fts.get("inverted_end_rows"), "a1.inverted"), 0, "a1.inverted_end_rows")

        nci = require_dict(a1.get("numbered_cut_integrity"), "a1.numbered_cut_integrity")
        assert_equal(require_int(nci.get("numbered_rows"), "a1.numbered_rows"), 352562, "a1.numbered_rows")
        assert_true(require_bool(nci.get("strictly_monotonic_nr"), "a1.monotonic_nr"), "a1.strictly_monotonic_nr False")
        assert_equal(require_int(nci.get("bad_width_rows"), "a1.bad_width_rows"), 0, "a1.bad_width_rows")
        assert_equal(require_int(nci.get("foreign_machine_rows"), "a1.foreign_rows"), 0, "a1.foreign_machine_rows")

        s0 = require_dict(a1.get("stage0_cohort_comparison"), "a1.stage0_cohort_comparison")
        if require_bool(s0.get("available"), "a1.stage0.available"):
            assert_equal(require_int(s0.get("stage0_m384_rows"), "a1.stage0.rows"), 352562, "a1.stage0_m384_rows")
            assert_true(require_bool(s0.get("exact_byte_match"), "a1.stage0.match"), "a1.stage0.exact_byte_match False")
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
        assert_equal(require_str(ab.get("machine_id"), "abcde.machine_id"), "m_384", "abcde.machine_id")
        arcs = require_dict(ab.get("qa_a_archives"), "abcde.qa_a_archives", non_empty=True)
        for tname in ("machine_usage", "batch_task", "machine_meta", "container_meta"):
            td = require_dict(arcs.get(tname), f"qa_a_archives.{tname}")
            assert_true(
                require_bool(td.get("matches_official_v2018"), f"qa_a_archives.{tname}.matches_official_v2018"),
                f"qa_a_archives.{tname} failed official SHA-256 check",
            )
        mu = require_dict(ab.get("qa_a_machine_usage"), "abcde.qa_a_machine_usage")
        assert_equal(require_int(mu.get("machine_rows"), "mu.machine_rows"), 60539, "mu.machine_rows")
        assert_equal(require_int(mu.get("duplicate_timestamps"), "mu.dup_ts"), 0, "mu.duplicate_timestamps")

        ch = require_dict(ab.get("qa_a_canonical_csv_hashes"), "abcde.qa_a_canonical_csv_hashes")
        assert_true(require_bool(ch.get("tagless_matches_codex"), "ch.tagless"), "tagless_matches_codex is False")
        assert_true(require_bool(ch.get("tagged_matches_codex"), "ch.tagged"), "tagged_matches_codex is False")
        assert_equal(
            require_str(ch.get("tagged_c5_csv_sha256"), "ch.c5_sha"),
            "b6428aa52594b410ceee30f5b724d3fbda9c7e7baf0f64e7c59e9df6c4545019",
            "tagged_c5_csv_sha256",
        )

        win = require_dict(ab.get("qa_a_windows"), "abcde.qa_a_windows")
        ref_w = require_dict(win.get("reference"), "qa_a_windows.reference")
        buf_w = require_dict(win.get("buffer"), "qa_a_windows.buffer")
        ev_w = require_dict(win.get("evaluation"), "qa_a_windows.evaluation")
        assert_equal(require_list(ref_w.get("window"), "ref.window"), [0, 259200], "ref.window")
        assert_equal(require_int(ref_w.get("input_rows"), "ref.input_rows"), 17593, "ref.input_rows")
        assert_equal(require_int(ref_w.get("valid_rate5d_rows"), "ref.valid"), 17558, "ref.valid_rate5d_rows")
        assert_equal(require_list(buf_w.get("window"), "buf.window"), [259200, 345600], "buf.window")
        assert_equal(require_list(ev_w.get("window"), "eval.window"), [345600, 691200], "eval.window")
        assert_equal(require_int(ev_w.get("input_rows"), "eval.input_rows"), 34333, "eval.input_rows")
        assert_equal(require_int(ev_w.get("valid_rate5d_rows"), "eval.valid"), 34296, "eval.valid_rate5d_rows")
        assert_equal(require_int(ev_w.get("unobservable_rows"), "eval.unobs"), 37, "eval.unobservable_rows")
        assert_equal(require_int(ev_w.get("comm_loss_gap_events"), "eval.gaps"), 24, "eval.comm_loss_gap_events")
        for wname, wd in (("reference", ref_w), ("buffer", buf_w), ("evaluation", ev_w)):
            assert_true(
                require_bool(wd.get("step_vs_chunk_bit_identical"), f"{wname}.step_vs_chunk"),
                f"{wname}.step_vs_chunk_bit_identical is False",
            )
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
        qb = require_dict(ab.get("qa_b_reference_structure"), "abcde.qa_b_reference_structure")
        b1 = require_dict(qb.get("b1_contiguous_structure"), "qb.b1")
        assert_equal(require_int(b1.get("total_contiguous_runs"), "b1.total_runs"), 34, "b1.total_contiguous_runs")
        assert_equal(require_int(b1.get("runs_ge_120_rows"), "b1.runs_ge_120"), 21, "b1.runs_ge_120_rows")
        assert_equal(require_int(b1.get("core_sufficient_runs"), "b1.sufficient"), 9, "b1.core_sufficient_runs")
        assert_equal(require_int(b1.get("hold_runs_ge_120"), "b1.hold_runs"), 12, "b1.hold_runs_ge_120")
        assert_true(
            require_bool(b1.get("equal_length_tie_breaker_earliest_verified"), "b1.tie_breaker"),
            "b1.equal_length_tie_breaker_earliest_verified is False",
        )

        b2 = require_dict(qb.get("b2_first_contiguous"), "qb.b2")
        assert_equal(require_int(b2.get("rows"), "b2.rows"), 185, "b2.rows")
        assert_equal(require_int(b2.get("first_timestamp"), "b2.first_ts"), 10, "b2.first_timestamp")
        assert_equal(require_int(b2.get("last_timestamp"), "b2.last_ts"), 1890, "b2.last_timestamp")
        assert_equal(require_int(b2.get("effective_spatial_windows"), "b2.eff_win"), 1, "b2.effective_spatial_windows")
        assert_equal(require_int(b2.get("required_spatial_windows"), "b2.req_win"), 30, "b2.required_spatial_windows")
        assert_equal(require_bool(b2.get("reference_sufficient"), "b2.ref_suff"), False, "b2.reference_sufficient")
        b2_counts = require_dict(b2.get("evaluation_status_counts"), "b2.eval_counts")
        assert_equal(
            b2_counts,
            {"UNOBSERVABLE_MISSING_VALUE": 37, "REFERENCE_INSUFFICIENT_HOLD": 34296},
            "b2.evaluation_status_counts",
        )

        b3 = require_dict(qb.get("b3_longest_contiguous"), "qb.b3")
        assert_equal(require_int(b3.get("selected_run_1based"), "b3.run"), 31, "b3.selected_run_1based")
        assert_equal(require_int(b3.get("rows"), "b3.rows"), 5581, "b3.rows")
        assert_equal(require_int(b3.get("first_timestamp"), "b3.first_ts"), 160600, "b3.first_timestamp")
        assert_equal(require_int(b3.get("last_timestamp"), "b3.last_ts"), 217010, "b3.last_timestamp")
        assert_equal(require_int(b3.get("effective_spatial_windows"), "b3.eff_win"), 200, "b3.effective_windows")
        b3_op = require_dict(b3.get("operational_summary"), "b3.operational_summary")
        assert_true(require_bool(b3_op.get("reference_sufficient"), "b3.ref_suff"), "b3.reference_sufficient is False")
        assert_equal(
            require_int(
                get_path(b3_op, ("operational_status_counts", "REFERENCE_INSUFFICIENT_HOLD"), "b3.op"),
                "b3.ref_hold",
            ),
            0,
            "b3.REFERENCE_INSUFFICIENT_HOLD",
        )

        b4 = require_dict(qb.get("b4_research_vs_product_distinction"), "qb.b4")
        assert_true(
            require_bool(b4.get("cross_gap_concatenation_avoided_in_product"), "b4.avoided"),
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
        qc = require_dict(ab.get("qa_c_command_tags"), "abcde.qa_c_command_tags")
        bj = require_dict(qc.get("batch_join"), "qc.batch_join")
        assert_equal(require_int(bj.get("unique_instance_task_keys"), "bj.unique"), 221359, "unique_instance_task_keys")
        assert_equal(require_int(bj.get("matched_task_keys"), "bj.matched"), 221359, "matched_task_keys")
        assert_equal(require_int(bj.get("unmatched_task_keys"), "bj.unmatched"), 0, "unmatched_task_keys")

        cal = require_dict(qc.get("calibration"), "qc.calibration")
        assert_equal(require_int(cal.get("lease_seconds"), "cal.lease_seconds"), 2062, "cal.lease_seconds")
        assert_equal(require_number(cal.get("p50"), "cal.p50"), 2275.0, "cal.p50")
        assert_equal(require_number(cal.get("p85"), "cal.p85"), 3650.0, "cal.p85")

        rc = require_dict(qc.get("research_adapter_crosscheck"), "qc.research_adapter_crosscheck")
        assert_equal(require_int(rc.get("total_compared"), "rc.total_compared"), 60539, "rc.total_compared")
        assert_equal(require_int(rc.get("tag_mismatches"), "rc.tag_mismatches"), 0, "rc.tag_mismatches")

        adv = require_dict(qc.get("adversarial_causality_and_nonleakage"), "qc.adversarial")
        variants = require_int(adv.get("adversarial_future_variants_verified"), "adv.variants", min_value=0)
        assert_true(variants >= 44, f"adversarial_future_variants_verified expected >= 44, got {variants}")
        assert_true(
            require_bool(adv.get("simultaneous_edge_boundary_contract_verified"), "adv.edge_contract"),
            "simultaneous_edge_boundary_contract_verified is False",
        )

        c3 = require_dict(ab.get("qa_c3_and_d_direct_wheel_evaluation"), "abcde.qa_c3_and_d")
        assert_equal(
            require_dict(c3.get("reference_tag_counts"), "c3.ref_tags"),
            {
                "tier1_std_batch|onset_0_30s": 1888,
                "tier2_high_batch|onset_0_30s": 3690,
                "tier1_std_batch|steady_active": 3,
            },
            "c3.reference_tag_counts",
        )
        assert_equal(
            require_dict(c3.get("evaluation_tag_counts"), "c3.eval_tags"),
            {
                "tier1_std_batch|onset_0_30s": 18124,
                "tier2_high_batch|onset_0_30s": 16002,
                "tier1_std_batch|steady_active": 194,
                "tier2_high_batch|steady_active": 13,
            },
            "c3.evaluation_tag_counts",
        )
        assert_equal(
            require_dict(c3.get("phase2_hold_rows_by_tag"), "c3.hold_by_tag"),
            {"tier1_std_batch|steady_active": 194, "tier2_high_batch|steady_active": 13},
            "c3.phase2_hold_rows_by_tag",
        )
        assert_equal(require_int(c3.get("phase2_total_hold_rows"), "c3.total_hold"), 207, "c3.phase2_total_hold_rows")
        assert_true(
            require_bool(c3.get("unseen_and_thin_non_fallback_probe_passed"), "c3.no_fallback"),
            "unseen_and_thin_non_fallback_probe_passed is False",
        )
        return {"tags_compared": 60539, "phase2_hold_rows": 207}

    gate.run_required(
        "p2.qa_c_causal_c5_tags", "QA-C1..C3 因果 C5 タグ再構築・未来非漏洩・未支持 207 行 HOLD", check_qa_c_tags
    )

    # 6. QA-D1: Core-only CLI & raw-cut verification
    def check_qa_d1() -> dict[str, Any]:
        d1c = store.load("qa_d1_core_cli_oracle.json")
        d1v = store.load("qa_d1_verify_alibaba_core.json")
        assert_equal(require_str(d1c.get("execution_path"), "d1c.execution_path"), "Standard", "d1c.execution_path")
        assert_equal(require_int(d1c.get("rows_verified"), "d1c.rows_verified"), 34333, "d1c.rows_verified")
        assert_equal(require_int(d1c.get("mismatches"), "d1c.mismatches"), 0, "d1c.mismatches")
        assert_equal(
            require_dict(d1c.get("status_counts"), "d1c.status_counts"),
            EXPECTED_CORE_STATUS_COUNTS,
            "d1c.status_counts",
        )

        assert_equal(require_str(d1v.get("route"), "d1v.route"), "Standard", "d1v.route")
        assert_equal(require_str(d1v.get("reference_policy"), "d1v.policy"), "LONGEST_CONTIGUOUS", "d1v.policy")
        assert_equal(require_int(d1v.get("full_frame_mismatches"), "d1v.mismatches"), 0, "d1v.full_frame_mismatches")
        assert_true(
            require_bool(d1v.get("independent_fit_identity_match"), "d1v.fit_id"),
            "d1v.independent_fit_identity_match is False",
        )
        assert_true(require_bool(d1v.get("terminal_flush_match"), "d1v.flush"), "d1v.terminal_flush_match is False")
        assert_equal(require_int(d1v.get("gap_events"), "d1v.gap_events"), 24, "d1v.gap_events")
        assert_equal(
            require_dict(d1v.get("status_counts"), "d1v.status_counts"),
            EXPECTED_CORE_STATUS_COUNTS,
            "d1v.status_counts",
        )
        cache["d1_cli"] = d1c
        cache["d1_ver"] = d1v
        return {"rows_verified": 34333, "mismatches": 0}

    gate.run_required(
        "p2.qa_d1_core_only_oracles", "QA-D1 Core 単独配備 34,333 行＋終端 flush オラクル一致", check_qa_d1
    )

    # 7. QA-D2: Tagged Core/Phase 2 PR #2 fixed projection (314,603) + independent full-field oracle (248,832)
    def check_qa_d2() -> dict[str, Any]:
        d2p = store.load("qa_d2_pr2_fixed_projection.json")
        d2f = store.load("qa_d2_f3_http_wheel_oracle.json")
        assert_equal(require_int(d2p.get("rows"), "d2p.rows"), 34333, "d2p.rows")
        assert_equal(
            require_dict(d2p.get("routes"), "d2p.routes"),
            {"core": "Standard", "phase2": "Standard"},
            "d2p.routes",
        )
        checks_d = require_dict(d2p.get("checks"), "d2p.checks", non_empty=True)
        pr2_total = sum(require_int(v, f"d2p.checks.{k}", min_value=0) for k, v in checks_d.items())
        mm_d = require_dict(d2p.get("mismatches"), "d2p.mismatches")
        pr2_mm = sum(require_int(v, f"d2p.mismatches.{k}", min_value=0) for k, v in mm_d.items())
        assert_equal(pr2_total, 314603, "d2p.total_checks")
        assert_equal(pr2_mm, 0, "d2p.mismatches")

        assert_equal(require_str(d2f.get("route"), "d2f.route"), "Standard", "d2f.route")
        assert_equal(
            require_dict(d2f.get("actual_engine_routes"), "d2f.actual_engine_routes"),
            {"core": "Standard", "phase2": "Standard"},
            "d2f.actual_engine_routes",
        )
        assert_equal(require_int(d2f.get("rows_verified"), "d2f.rows_verified"), 34333, "d2f.rows_verified")
        assert_true(require_bool(d2f.get("terminal_verified"), "d2f.terminal_verified"), "d2f.terminal_verified False")
        full_checks = require_int(d2f.get("total_full_field_checks"), "d2f.total_full_field_checks", min_value=1)
        assert_true(full_checks >= 248832, f"d2f.total_full_field_checks expected >= 248832, got {full_checks}")
        assert_equal(require_int(d2f.get("mismatches"), "d2f.mismatches"), 0, "d2f.mismatches")
        assert_true(
            require_bool(d2f.get("snapshot_summaries_and_fingerprints_verified"), "d2f.snapshot_verified"),
            "d2f.snapshot_summaries_and_fingerprints_verified is False",
        )
        pin_d = require_dict(d2f.get("pr2_oracle_pin"), "d2f.pr2_oracle_pin")
        assert_true(require_bool(pin_d.get("verified_hash"), "d2f.pin.verified_hash"), "pr2_oracle_pin hash failed")
        assert_equal(
            require_dict(d2f.get("jointly_observable_summary"), "d2f.jointly_observable_summary"),
            EXPECTED_JOINT_SUMMARY,
            "d2f.jointly_observable_summary",
        )
        cache["d2_pr2"] = d2p
        cache["d2_full"] = d2f
        return {"pr2_checks": pr2_total, "full_field_checks": full_checks, "mismatches": 0}

    gate.run_required(
        "p2.qa_d2_tagged_wheel_oracles",
        "QA-D2 タグ付き Core／Phase 2 直接 wheel オラクル（PR #2 投影 314,603＋独立フルフィールド 248,832・不一致 0）",
        check_qa_d2,
    )

    # 8. QA-D3: Execution route verification & fallback non-counting guard
    def check_qa_d3() -> dict[str, Any]:
        d3 = store.load("qa_d3_execution_routes.json")
        require_str(d3.get("host_cpu_model"), "d3.host_cpu_model")
        require_str(d3.get("platform"), "d3.platform")
        req_opt = require_dict(d3.get("requested_Optimized_result"), "d3.requested_Optimized_result")
        c_path = require_str(get_path(req_opt, ("core_execution_info", "path"), "d3.req_opt"), "d3.core_path")
        p_path = require_str(get_path(req_opt, ("phase2_execution_info", "path"), "d3.req_opt"), "d3.phase2_path")
        eligible = require_bool(req_opt.get("genuine_optimized_eligible"), "d3.genuine_optimized_eligible")
        qa_v = require_str(req_opt.get("qa_verdict_for_optimized_on_this_host"), "d3.qa_verdict")
        # Guard against falsely claiming Optimized passed when execution fell back to Standard!
        if eligible:
            assert_equal(c_path, "Optimized", "d3.core_execution_info.path when eligible=True")
            assert_equal(p_path, "Optimized", "d3.phase2_execution_info.path when eligible=True")
        else:
            assert_true(
                "NOT_EXECUTED" in qa_v or "FALLBACK_NOT_COUNTED" in qa_v,
                f"Ineligible host must not claim Optimized pass, got {qa_v!r}",
            )

        dev_c5 = store.load_path(dev_c5_path, label="alibaba_c5_replay.json")
        dev_opt = require_dict(get_path(dev_c5, ("routes", "Optimized"), "dev_c5"), "dev_c5.routes.Optimized")
        dev_std = require_dict(get_path(dev_c5, ("routes", "Standard"), "dev_c5"), "dev_c5.routes.Standard")
        assert_equal(
            require_dict(get_path(dev_opt, ("measurement", "routes"), "dev_opt"), "dev_opt.routes"),
            {"core": "Optimized", "phase2": "Optimized"},
            "dev_opt.measurement.routes",
        )
        opt_checks = require_dict(
            get_path(dev_opt, ("direct_oracle", "checks"), "dev_opt"), "dev_opt.checks", non_empty=True
        )
        assert_equal(
            sum(require_int(v, f"dev_opt.checks.{k}", min_value=0) for k, v in opt_checks.items()),
            314603,
            "dev_opt.direct_oracle.checks total",
        )
        opt_mm = require_dict(get_path(dev_opt, ("direct_oracle", "mismatches"), "dev_opt"), "dev_opt.mm")
        assert_equal(
            sum(require_int(v, f"dev_opt.mm.{k}", min_value=0) for k, v in opt_mm.items()),
            0,
            "dev_opt.direct_oracle.mismatches",
        )
        assert_equal(
            get_path(dev_opt, ("measurement", "stream_digest"), "dev_opt"),
            get_path(dev_std, ("measurement", "stream_digest"), "dev_std"),
            "dev_opt vs dev_std stream_digest",
        )
        assert_equal(
            get_path(dev_opt, ("measurement", "reference_digest"), "dev_opt"),
            get_path(dev_std, ("measurement", "reference_digest"), "dev_std"),
            "dev_opt vs dev_std reference_digest",
        )
        assert_equal(
            get_path(dev_opt, ("by_tag", "status_pairs"), "dev_opt"),
            get_path(dev_std, ("by_tag", "status_pairs"), "dev_std"),
            "dev_opt vs dev_std by_tag.status_pairs",
        )
        cache["d3_routes"] = d3
        cache["dev_c5"] = dev_c5
        cache["genuine_optimized_executed"] = eligible and c_path == "Optimized" and p_path == "Optimized"
        return {"genuine_optimized_executed_on_host": cache["genuine_optimized_executed"]}

    gate.run_required("p2.qa_d3_execution_routes", "QA-D3 実行経路検証・フォールバック合格誤認防止ガード", check_qa_d3)

    # 9. QA-E: Counterfactual tag-swap 6 windows (direct wheel + Control paired deployments)
    def check_qa_e() -> dict[str, Any]:
        ab = store.load("qa_abcde_independent_alibaba.json")
        ep = store.load("qa_e_control_r3_pairs.json")
        qe = require_dict(ab.get("qa_e_counterfactual_tag_swap"), "abcde.qa_e")
        wins = require_list(qe.get("selected_windows"), "qa_e.selected_windows", non_empty=True)
        pairs = require_list(ep.get("pairs"), "qa_e_control_r3_pairs.pairs", non_empty=True)
        assert_equal(len(wins), 6, "qa_e.selected_windows count")
        assert_equal(len(pairs), 6, "qa_e_control_r3_pairs.pairs count")

        win_starts = [
            require_int(require_dict(w, f"win[{i}]").get("eval_first_timestamp"), f"win[{i}].ts")
            for i, w in enumerate(wins)
        ]
        pair_starts = [
            require_int(require_dict(p, f"pair[{i}]").get("start_timestamp"), f"pair[{i}].ts")
            for i, p in enumerate(pairs)
        ]
        assert_equal(win_starts, EXPECTED_R3_START_TIMESTAMPS, "qa_e direct-wheel start timestamps")
        assert_equal(pair_starts, EXPECTED_R3_START_TIMESTAMPS, "qa_e Control pair start timestamps")

        for idx, (w_raw, p_raw) in enumerate(zip(wins, pairs, strict=True)):
            w = require_dict(w_raw, f"win[{idx}]")
            p = require_dict(p_raw, f"pair[{idx}]")
            assert_equal(
                require_int(w.get("physical_input_mismatches"), f"win[{idx}].phys_mm"), 0, f"win[{idx}].phys_mm"
            )
            assert_equal(require_int(w.get("core_output_mismatches"), f"win[{idx}].core_mm"), 0, f"win[{idx}].core_mm")
            assert_equal(require_int(p.get("warmup_rows"), f"pair[{idx}].warmup"), 256, f"pair[{idx}].warmup_rows")
            assert_equal(require_int(p.get("paired_observations"), f"pair[{idx}].obs"), 60, f"pair[{idx}].paired_obs")
            assert_equal(
                require_int(p.get("core_mismatches"), f"pair[{idx}].core_mm"), 0, f"pair[{idx}].core_mismatches"
            )
            bf = require_dict(p.get("before_fork_state"), f"pair[{idx}].before_fork_state", non_empty=True)
            for fk in ("core", "phase2", "rates", "adapter"):
                require_str(bf.get(fk), f"pair[{idx}].before_fork_state.{fk}")
            assert_equal(
                require_dict(w.get("phase2_status_pairs"), f"win[{idx}].pairs"),
                require_dict(p.get("phase2_status_pairs"), f"pair[{idx}].pairs"),
                f"window[{idx}] direct-wheel vs Control phase2_status_pairs",
            )

        agg = require_dict(qe.get("aggregated_transitions"), "qa_e.aggregated_transitions")
        h2s = require_dict(agg.get("high_to_std"), "qa_e.high_to_std")
        s2h = require_dict(agg.get("std_to_high"), "qa_e.std_to_high")
        assert_equal(
            {
                k: require_int(h2s.get(k), f"h2s.{k}")
                for k in ("compared_rows", "normal_to_alarm", "alarm_to_normal", "both_normal", "both_alarm")
            },
            {"compared_rows": 180, "normal_to_alarm": 68, "alarm_to_normal": 1, "both_normal": 104, "both_alarm": 7},
            "qa_e.high_to_std counts",
        )
        assert_equal(
            {
                k: require_int(s2h.get(k), f"s2h.{k}")
                for k in ("compared_rows", "normal_to_alarm", "alarm_to_normal", "both_normal", "both_alarm")
            },
            {"compared_rows": 180, "normal_to_alarm": 1, "alarm_to_normal": 40, "both_normal": 117, "both_alarm": 22},
            "qa_e.std_to_high counts",
        )
        cache["e_pairs"] = ep
        return {"windows_verified": 6}

    gate.run_required(
        "p2.qa_e_counterfactual_tag_swap", "QA-E P1b 反事実タグ置換 6 窓（Core 差 0・遷移一致）", check_qa_e
    )

    # 10. QA-F1, F2, F4: Deployment identity rejections & transactions
    def check_qa_f124() -> dict[str, Any]:
        f = store.load("qa_f1_f2_f4_adversarial.json")
        f1 = require_dict(f.get("f1_identity_rejections"), "f.f1_identity_rejections")
        assert_equal(require_int(f1.get("total"), "f1.total"), 10, "f1.total")
        assert_equal(require_int(f1.get("passed"), "f1.passed"), 10, "f1.passed")
        assert_true(require_bool(f1.get("all_passed"), "f1.all_passed"), "f1.all_passed is False")
        p1 = require_list(f1.get("probes"), "f1.probes", non_empty=True)
        assert_equal(len(p1), 10, "f1.probes count")
        for idx, pr in enumerate(p1):
            pd = require_dict(pr, f"f1.probes[{idx}]")
            assert_true(require_bool(pd.get("passed"), f"f1.probes[{idx}].passed"), f"f1.probes[{idx}] failed")

        f2 = require_dict(f.get("f2_and_f4_deployment_transactions"), "f.f2_and_f4")
        assert_equal(require_int(f2.get("total"), "f2.total"), 9, "f2.total")
        assert_equal(require_int(f2.get("passed"), "f2.passed"), 9, "f2.passed")
        assert_true(require_bool(f2.get("all_passed"), "f2.all_passed"), "f2.all_passed is False")
        p2_list = require_list(f2.get("probes"), "f2.probes", non_empty=True)
        assert_equal(len(p2_list), 9, "f2.probes count")
        for idx, pr in enumerate(p2_list):
            pd = require_dict(pr, f"f2.probes[{idx}]")
            assert_true(require_bool(pd.get("passed"), f"f2.probes[{idx}].passed"), f"f2.probes[{idx}] failed")
        cache["f124"] = f
        return {"f1_passed": 10, "f2_f4_passed": 9}

    gate.run_required(
        "p2.qa_f1_f2_f4_adversarial",
        "QA-F1/F2/F4 配備同一性拒否（10/10）＋実 ext4／カーネル tmpfs 配備トランザクション（9/9）",
        check_qa_f124,
    )

    # 11. QA-F3 & QA-H: Midpoint 17,166 cold-boot restore & 34,334 continuation parity
    def check_qa_f3_h() -> dict[str, Any]:
        fh = store.load("qa_f3_h_http_and_perf.json")
        d2f = store.load("qa_d2_f3_http_wheel_oracle.json")
        assert_equal(require_str(fh.get("route"), "f3h.route"), "Standard", "f3h.route")
        boots = require_dict(fh.get("boots"), "f3h.boots")
        b1 = require_str(boots.get("process_1_boot_id"), "f3h.boot1")
        b2 = require_str(boots.get("process_2_boot_id"), "f3h.boot2")
        assert_true(b1 != b2, "f3h process_1_boot_id == process_2_boot_id")
        assert_true(require_bool(boots.get("distinct_os_processes"), "f3h.distinct_os_processes"), "distinct_os False")

        pr = require_dict(fh.get("pause_and_resume"), "f3h.pause_and_resume")
        assert_true(require_bool(pr.get("normal_1x_pause_head_stable"), "f3h.1x_pause"), "1x pause unstable")
        assert_true(
            require_bool(pr.get("mid_max_pause_and_resume_zero_loss_or_dup"), "f3h.mid_max_pause"),
            "mid_max_pause_and_resume_zero_loss_or_dup is False",
        )

        stale = require_dict(fh.get("stale_revision_rejections_http_409"), "f3h.stale_409", non_empty=True)
        expected_stale_keys = {
            "session/play",
            "session/pause",
            "session/speed",
            "session/seek",
            "session/comm-loss",
            "checkpoints",
            "cross_boot_stale_rev",
        }
        assert_equal(set(stale.keys()), expected_stale_keys, "f3h.stale_revision_rejections keys")
        for sk, sv in stale.items():
            assert_equal(require_int(sv, f"f3h.stale.{sk}"), 409, f"f3h.stale.{sk}")

        assert_true(
            require_bool(fh.get("missing_reference_restore_refusal_http_400_verified"), "f3h.missing_ref_400"),
            "missing_reference_restore_refusal_http_400_verified is False",
        )

        ckpt = require_dict(fh.get("checkpoint_midpoint_17166"), "f3h.checkpoint_midpoint_17166")
        assert_equal(require_int(ckpt.get("base_row"), "f3h.ckpt.base_row"), 17166, "f3h.ckpt.base_row")
        rf = require_dict(ckpt.get("restored_from"), "f3h.ckpt.restored_from")
        assert_equal(
            require_dict(rf.get("identity_match"), "f3h.rf.identity_match"),
            {"core": True, "phase2": True},
            "f3h.rf.identity_match",
        )
        assert_true(require_bool(rf.get("phase2_ledger_bit_identical"), "f3h.rf.ledger"), "ledger bit identity False")
        assert_true(require_bool(rf.get("wheel_sha256_match"), "f3h.rf.wheel"), "wheel_sha256_match False")

        rvc = require_dict(d2f.get("restored_vs_continuous"), "d2f.restored_vs_continuous")
        assert_equal(require_int(rvc.get("continuous_records"), "rvc.cont"), 34334, "rvc.continuous_records")
        assert_equal(require_int(rvc.get("restored_records"), "rvc.rest"), 34334, "rvc.restored_records")
        assert_equal(
            require_int(rvc.get("mismatches_excluding_wall_clock_and_latency"), "rvc.mm"),
            0,
            "rvc.mismatches_excluding_wall_clock_and_latency",
        )

        pm = require_dict(fh.get("performance_and_memory"), "f3h.performance_and_memory")
        for wsk in ("ws_resync_continuous", "ws_resync_after_cold_restore"):
            wsd = require_dict(pm.get(wsk), f"f3h.pm.{wsk}")
            assert_equal(require_int(wsd.get("received_rows"), f"f3h.{wsk}.rows"), 34334, f"f3h.{wsk}.received_rows")
        cache["f3h"] = fh
        return {"restored_records_compared": 34334, "mismatches": 0}

    gate.run_required(
        "p2.qa_f3_h_midpoint_restore_and_http",
        "QA-F3/H 実データ中央 17,166 行保存・別プロセス復元・全 34,334 記録完全一致",
        check_qa_f3_h,
    )

    # 12. QA-G: Real Chromium 34,334-row playback & UI contract
    def check_qa_g_browser() -> dict[str, Any]:
        gb = store.load("qa_g_browser.json")
        bver = require_str(gb.get("browser"), "qa_g.browser")
        ws = require_dict(gb.get("ws_delivery"), "qa_g.ws_delivery")
        assert_equal(require_int(ws.get("rows_received"), "qa_g.ws.rows_received"), 34334, "qa_g.ws.rows_received")
        assert_equal(len(require_list(ws.get("ws_errors"), "qa_g.ws.ws_errors")), 0, "qa_g.ws.ws_errors")

        sel = require_dict(gb.get("scenario_selector"), "qa_g.scenario_selector")
        assert_true(require_bool(sel.get("has_main_tagged_replay"), "qa_g.sel.main"), "has_main_tagged_replay False")
        assert_true(
            require_bool(sel.get("excludes_tagless_core_deployment"), "qa_g.sel.excludes_core"),
            "excludes_tagless_core_deployment False",
        )

        dom = require_dict(gb.get("dom_contract"), "qa_g.dom_contract")
        assert_true(
            require_bool(dom.get("gate1_six_scorers_separated_from_5_features"), "qa_g.dom.gate1_sep"),
            "gate1_six_scorers_separated_from_5_features False",
        )
        assert_true(
            require_bool(dom.get("source_timestamp_rendered_in_seconds_not_1970_utc"), "qa_g.dom.ts"),
            "source_timestamp_rendered_in_seconds_not_1970_utc False",
        )

        ic = require_dict(gb.get("inspect_and_clocks"), "qa_g.inspect_and_clocks")
        assert_true(
            require_bool(ic.get("real_gap_vs_simulated_outage_distinguished"), "qa_g.ic.gap"),
            "real_gap_vs_simulated_outage_distinguished False",
        )
        assert_true(
            require_bool(ic.get("counterfactual_tag_badge_verified"), "qa_g.ic.cf_badge"),
            "counterfactual_tag_badge_verified False",
        )

        io_op = require_dict(gb.get("interactive_operations"), "qa_g.interactive_operations")
        assert_true(
            require_bool(io_op.get("ws_reconnect_after_backend_execv_verified"), "qa_g.io.ws_reconnect"),
            "ws_reconnect_after_backend_execv_verified False",
        )
        assert_true(
            require_str(io_op.get("boot_before_restart"), "qa_g.boot_before")
            != require_str(io_op.get("boot_after_restart"), "qa_g.boot_after"),
            "qa_g boot_id did not change across backend restart",
        )

        vp = require_dict(gb.get("viewports"), "qa_g.viewports")
        assert_equal(require_list(vp.get("verified_widths"), "qa_g.vp.widths"), [1920, 1280], "qa_g.verified_widths")
        w1280 = require_dict(vp.get("width_1280_layout"), "qa_g.vp.width_1280_layout")
        assert_true(
            require_int(w1280.get("docScrollWidth"), "qa_g.w1280.scroll") <= 1280,
            "width_1280_layout horizontal overflow detected",
        )
        assert_equal(require_int(w1280.get("panelsVisible"), "qa_g.w1280.panels"), 8, "qa_g.w1280.panelsVisible")

        assert_equal(len(require_list(gb.get("console_errors"), "qa_g.console_errors")), 0, "qa_g.console_errors")
        assert_equal(len(require_list(gb.get("page_errors"), "qa_g.page_errors")), 0, "qa_g.page_errors")
        cache["g_browser"] = gb
        return {"browser": bver, "ws_rows_received": 34334}

    gate.run_required(
        "p2.qa_g_chromium_ui", "QA-G 実 Chromium 34,334 行完走・UI 契約・WS 自動再接続監査", check_qa_g_browser
    )

    # 13-24. QA-I Non-regression gates (12 individual checks covering all 15 QA-I raw files)
    def check_i_syn_matrix() -> dict[str, Any]:
        mx = store.load("qa_i_synthetic_matrix.json")
        assert_equal(require_str(mx.get("route"), "i_matrix.route"), "Standard", "i_matrix.route")
        scenarios = require_dict(mx.get("scenarios"), "i_matrix.scenarios", non_empty=True)
        assert_equal(set(scenarios.keys()), set(EXPECTED_SYNTHETIC_SCENARIOS), "i_matrix.scenarios keys")
        cand_total = 0
        mm_total = 0
        for sname, sbody in scenarios.items():
            sd = require_dict(sbody, f"i_matrix.{sname}")
            for side in ("baseline", "candidate"):
                side_d = require_dict(sd.get(side), f"i_matrix.{sname}.{side}")
                checks_d = require_dict(side_d.get("checks"), f"i_matrix.{sname}.{side}.checks", non_empty=True)
                sc = sum(require_int(v, f"i_matrix.{sname}.{side}.{k}", min_value=0) for k, v in checks_d.items())
                if side == "candidate":
                    cand_total += sc
                mm_d = require_dict(side_d.get("mismatches"), f"i_matrix.{sname}.{side}.mismatches")
                mm_total += sum(require_int(v, f"i_matrix.{sname}.{side}.mm.{k}", min_value=0) for k, v in mm_d.items())
        assert_equal(cand_total, 92445, "i_matrix.comparisons_total")
        assert_equal(mm_total, 0, "i_matrix.mismatches_total")
        assert_equal(len(require_list(mx.get("stage2"), "i_matrix.stage2")), 6, "i_matrix.stage2 rows")
        cache["i_matrix"] = mx
        return {"comparisons_total": cand_total, "mismatches": mm_total}

    gate.run_required(
        "p2.qa_i_synthetic_matrix", "QA-I 合成 7 シナリオ数値オラクル（92,445 比較・不一致 0）", check_i_syn_matrix
    )

    def check_i_syn_browser() -> dict[str, Any]:
        br = store.load("qa_i_synthetic_browser.json")
        assert_equal(require_str(br.get("route"), "i_syn_browser.route"), "Standard", "i_syn_browser.route")
        require_str(br.get("browser"), "i_syn_browser.browser")
        scenarios = require_dict(br.get("scenarios"), "i_syn_browser.scenarios", non_empty=True)
        assert_equal(set(scenarios.keys()), set(EXPECTED_SYNTHETIC_SCENARIOS), "i_syn_browser.scenarios keys")
        for sname, sbody in scenarios.items():
            sd = require_dict(sbody, f"i_syn_browser.{sname}")
            assert_true(
                require_bool(sd.get("websocket_matches_rest"), f"i_syn_browser.{sname}.ws_matches"),
                f"i_syn_browser.{sname}.websocket_matches_rest is False",
            )
        assert_equal(len(require_list(br.get("errors"), "i_syn_browser.errors")), 0, "i_syn_browser.errors")
        assert_equal(len(require_list(br.get("stage2"), "i_syn_browser.stage2")), 6, "i_syn_browser.stage2")
        cache["i_syn_browser"] = br
        return {"scenarios_passed": 7}

    gate.run_required(
        "p2.qa_i_synthetic_browser", "QA-I 合成 7 シナリオ実 Chromium 非回帰（7/7・エラー 0）", check_i_syn_browser
    )

    def check_i_state() -> dict[str, Any]:
        ss = store.load("qa_i_state_machine.json")
        assert_equal(
            require_dict(ss.get("routes"), "i_state.routes"),
            {"core": "Standard", "phase2": "Standard"},
            "i_state.routes",
        )
        counts = require_dict(ss.get("counts"), "i_state.counts")
        assert_equal(require_int(counts.get("transitions"), "i_state.transitions"), 130, "i_state.transitions")
        assert_equal(len(require_list(ss.get("failures"), "i_state.failures")), 0, "i_state.failures")
        cache["i_state"] = ss
        return {"transitions": 130, "failures": 0}

    gate.run_required("p2.qa_i_state_machine", "QA-I カタログ有効下の状態機械走査（130 遷移・失敗 0）", check_i_state)

    def check_i_cp1_fault() -> dict[str, Any]:
        df = store.load("qa_i_cp1_fault.json")
        assert_true("ext4" in require_str(df.get("backing_filesystem"), "i_fault.fs"), "i_fault fs must be ext4")
        assert_true(require_bool(df.get("all_passed"), "i_fault.all_passed"), "i_fault.all_passed is False")
        cases = require_list(df.get("boundary_fault_cases"), "i_fault.cases", non_empty=True)
        assert_equal(len(cases), 15, "i_fault.boundary_fault_cases count")
        for idx, c in enumerate(cases):
            assert_true(
                require_bool(require_dict(c, f"i_fault[{idx}]").get("passed"), f"i_fault[{idx}].passed"),
                f"i_fault case {idx} failed",
            )
        tmpfs = require_dict(df.get("real_kernel_tmpfs_enospc"), "i_fault.tmpfs")
        assert_true(require_bool(tmpfs.get("supported"), "i_fault.tmpfs.supported"), "i_fault tmpfs unsupported")
        assert_true(require_bool(tmpfs.get("ok"), "i_fault.tmpfs.ok"), "i_fault tmpfs failed")
        assert_equal(require_int(tmpfs.get("enospc_status"), "i_fault.tmpfs.status"), 503, "i_fault tmpfs status")
        cache["i_fault"] = df
        return {"boundary_cases": "15/15"}

    gate.run_required(
        "p2.qa_i_cp1_fault", "QA-I Control-P1 障害注入（15/15＋カーネル tmpfs ENOSPC）", check_i_cp1_fault
    )

    def check_i_conc() -> dict[str, Any]:
        dc = store.load("qa_i_concurrency.json")
        assert_true("ext4" in require_str(dc.get("backing_filesystem"), "i_conc.fs"), "i_conc fs must be ext4")
        assert_true(require_bool(dc.get("all_passed"), "i_conc.all_passed"), "i_conc.all_passed is False")
        cases = require_list(dc.get("concurrency_cases"), "i_conc.cases", non_empty=True)
        assert_equal(len(cases), 7, "i_conc.concurrency_cases count")
        for idx, c in enumerate(cases):
            assert_true(
                require_bool(require_dict(c, f"i_conc[{idx}]").get("passed"), f"i_conc[{idx}].passed"),
                f"i_conc case {idx} failed",
            )
        cache["i_conc"] = dc
        return {"concurrency_cases": "7/7"}

    gate.run_required("p2.qa_i_concurrency", "QA-I プロセス間排他ハーネス（7/7）", check_i_conc)

    def check_i_p11() -> dict[str, Any]:
        ip = store.load("qa_i_control_p11.json")
        assert_equal(require_str(ip.get("requested_route"), "i_p11.route"), "Standard", "i_p11.requested_route")
        assert_true(require_bool(ip.get("pass"), "i_p11.pass"), "i_p11.pass is False")
        sc = require_list(ip.get("bootstrap_syscalls"), "i_p11.bootstrap_syscalls", non_empty=True)
        assert_equal(len(sc), 50, "i_p11.bootstrap_syscalls count")
        for idx, item in enumerate(sc):
            assert_true(
                require_bool(require_dict(item, f"i_p11.sc[{idx}]").get("pass"), f"i_p11.sc[{idx}].pass"),
                f"i_p11 bootstrap_syscalls[{idx}] failed",
            )
        for sec in ("publication_sigkill_and_contender", "bootstrap_sigkill_and_contender"):
            blk = require_dict(ip.get(sec), f"i_p11.{sec}")
            assert_true(require_bool(blk.get("pass"), f"i_p11.{sec}.pass"), f"i_p11.{sec} failed")
        cache["i_p11"] = ip
        return {"bootstrap_syscalls": "50/50"}

    gate.run_required("p2.qa_i_control_p11", "QA-I Control-P1.1 初回発番・公開境界（50/50）", check_i_p11)

    def check_i_pr15_17() -> dict[str, Any]:
        p15 = store.load("qa_i_pr15.json")
        p16 = store.load("qa_i_pr16.json")
        p17 = store.load("qa_i_pr17.json")
        _check_pr_three_case_probe(
            p15,
            "i_pr15",
            ("retry_unsynced_ancestor", "interrupted_auto_rotation", "unsynced_publication_after_process_death"),
        )
        _check_pr_three_case_probe(
            p16,
            "i_pr16",
            (
                "nested_parent_creation",
                "cold_restart_after_root_parent_error",
                "contender_during_unresolved_publication",
            ),
        )
        _check_pr_three_case_probe(
            p17,
            "i_pr17",
            ("contend_at_catalog_commit", "alias_after_failed_root_parent", "healthy_alias_immediate_restore"),
        )
        cache["i_pr15"] = p15
        cache["i_pr16"] = p16
        cache["i_pr17"] = p17
        return {"historical_cases_passed": "9/9"}

    gate.run_required("p2.qa_i_historical_pr15_to_17", "QA-I PR #15〜#17 固定耐久性プローブ（9/9）", check_i_pr15_17)

    def check_i_d33_invariants() -> dict[str, Any]:
        r01 = store.load("qa_i_d33_r01.json")
        r02 = store.load("qa_i_d33_r02.json")
        r03 = store.load("qa_i_d33_r03.json")
        rm = store.load("qa_i_d33_rootmove.json")
        vw = store.load("qa_i_d33_view.json")
        cr = store.load("qa_i_d33_crashmodel.json")

        s1 = require_dict(r01.get("summary"), "i_r01.summary")
        assert_equal(require_int(s1.get("cases"), "i_r01.cases"), 4, "i_r01.cases")
        assert_equal(require_int(s1.get("passed"), "i_r01.passed"), 4, "i_r01.passed")
        for ck, cv in require_dict(r01.get("results"), "i_r01.results", non_empty=True).items():
            assert_true(require_bool(require_dict(cv, f"i_r01.{ck}").get("pass"), f"i_r01.{ck}.pass"), f"i_r01.{ck}")

        s2 = require_dict(r02.get("summary"), "i_r02.summary")
        assert_equal(require_int(s2.get("boundaries"), "i_r02.boundaries"), 10, "i_r02.boundaries")
        assert_equal(require_int(s2.get("passed"), "i_r02.passed"), 10, "i_r02.passed")
        for idx, item in enumerate(require_list(r02.get("results"), "i_r02.results", non_empty=True)):
            jd = require_dict(require_dict(item, f"i_r02[{idx}]").get("judgement"), f"i_r02[{idx}].judgement")
            assert_true(require_bool(jd.get("pass"), f"i_r02[{idx}].judgement.pass"), f"i_r02[{idx}] failed")
            for ck, cv in require_dict(jd.get("checks"), f"i_r02[{idx}].checks", non_empty=True).items():
                assert_true(require_bool(cv, f"i_r02[{idx}].checks.{ck}"), f"i_r02[{idx}].checks.{ck} False")

        assert_true(require_bool(r03.get("pass"), "i_r03.pass"), "i_r03.pass is False")
        for m in ("real", "alias_same_parent", "alias_other_parent"):
            assert_true(
                require_bool(get_path(r03, ("same_as_real_path", m), "i_r03"), f"i_r03.same.{m}"),
                f"i_r03.same_as_real_path.{m} is False",
            )

        modes = ("idle", "play", "seek", "seek_scripted")
        assert_equal(set(rm.keys()), set(modes), "i_rootmove modes")
        for m in modes:
            assert_true(
                require_bool(require_dict(rm.get(m), f"i_rm.{m}").get("pass"), f"i_rm.{m}.pass"),
                f"i_rootmove.{m} failed",
            )

        for vk in ("V1_view_removed_offline", "V2_catalog_removed_offline"):
            assert_true(require_bool(get_path(vw, (vk, "pass"), "i_view"), f"i_view.{vk}"), f"i_view.{vk} failed")
        v3_obs = require_dict(get_path(vw, ("V3_view_removed_while_owner_runs", "observation"), "i_view"), "i_view.V3")
        assert_equal(require_int(v3_obs.get("restore_old_http"), "i_view.V3.http"), 200, "i_view.V3.restore_old_http")
        cat3 = require_list(v3_obs.get("catalog_after_new_save"), "i_view.V3.cat", non_empty=True)
        vw3 = require_list(v3_obs.get("view_after_new_save"), "i_view.V3.view", non_empty=True)
        assert_equal(len(cat3), 3, "i_view.V3.catalog count")
        assert_equal(cat3, vw3, "i_view.V3.catalog == view")

        assert_true(require_bool(cr.get("pass"), "i_crash.pass"), "i_crash.pass is False")
        variants = require_dict(cr.get("variants"), "i_crash.variants", non_empty=True)
        assert_equal(set(variants.keys()), set(EXPECTED_CRASH_VARIANTS), "i_crash.variants keys")
        tot_img = sum(
            require_int(require_dict(v, f"i_cr.{k}").get("images"), f"i_cr.{k}.img") for k, v in variants.items()
        )
        unhealthy = sum(
            require_int(require_dict(v, f"i_cr.{k}").get("unhealthy_uncommitted"), f"i_cr.{k}.unh")
            for k, v in variants.items()
        )
        assert_equal(tot_img, 1653, "i_crash.total_images")
        assert_equal(unhealthy, 0, "i_crash.unhealthy_uncommitted")
        assert_equal(len(require_list(cr.get("failures"), "i_crash.failures")), 0, "i_crash.failures")

        cache.update({"i_r01": r01, "i_r02": r02, "i_r03": r03, "i_rootmove": rm, "i_view": vw, "i_crash": cr})
        return {"crash_images": tot_img, "r01": "4/4", "r02": "10/10"}

    gate.run_required(
        "p2.qa_i_d33_and_p11_invariants", "QA-I D-33 R01〜R03・D33-A01〜A03（I-1〜I-17）非回帰", check_i_d33_invariants
    )

    # 25. Cross-evidence consistency across all independent raw outputs
    def check_cross_evidence_consistency() -> dict[str, Any]:
        required_keys = ("abcde", "d1_cli", "d1_ver", "d2_full", "f3h")
        if not all(k in cache for k in required_keys):
            raise EvidenceSchemaError("prerequisite raw evidence missing for cross-evidence consistency check")
        ab = cache["abcde"]
        d1c = cache["d1_cli"]
        d1v = cache["d1_ver"]
        d2f = cache["d2_full"]
        fh = cache["f3h"]

        # Raw numbered 10-col machine_usage SHA-256 must match between independent_alibaba_audit and verify_alibaba_core
        ab_raw_sha = require_str(get_path(ab, ("qa_a_machine_usage", "numbered_10col_cut_sha256"), "abcde"), "ab_sha")
        d1v_raw_sha = require_str(d1v.get("independent_raw_cut_sha256"), "d1v.independent_raw_cut_sha256")
        assert_equal(ab_raw_sha, d1v_raw_sha, "cross-file m_384 numbered raw cut SHA-256")

        # Core status counts must agree across direct wheel, Core CLI oracle, verify_alibaba_core, and HTTP export
        ab_core_sc = require_dict(
            get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "core_status_counts"), "abcde"), "ab_core_sc"
        )
        assert_equal(ab_core_sc, d1c["status_counts"], "cross-file Core status counts (direct wheel vs CLI)")
        assert_equal(ab_core_sc, d1v["status_counts"], "cross-file Core status counts (direct wheel vs verify_core)")

        ab_p2_sc = require_dict(
            get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "phase2_status_counts"), "abcde"), "ab_p2_sc"
        )
        assert_equal(ab_p2_sc, EXPECTED_PHASE2_STATUS_COUNTS, "direct-wheel Phase 2 status counts")

        http_sc = require_dict(get_path(fh, ("continuous_summary", "status_counts"), "f3h"), "f3h.status_counts")
        for sk, cnt in EXPECTED_CORE_STATUS_COUNTS.items():
            assert_equal(require_int(http_sc.get(f"core:{sk}"), f"f3h.core:{sk}"), cnt, f"cross-file HTTP core:{sk}")
        for sk, cnt in EXPECTED_PHASE2_STATUS_COUNTS.items():
            assert_equal(
                require_int(http_sc.get(f"phase2:{sk}"), f"f3h.phase2:{sk}"), cnt, f"cross-file HTTP phase2:{sk}"
            )
        assert_equal(
            http_sc,
            require_dict(get_path(fh, ("restored_summary", "status_counts"), "f3h"), "f3h.restored.status_counts"),
            "cross-file continuous vs restored HTTP status_counts",
        )

        # Jointly observable summary must match between direct wheel and HTTP wheel oracle
        ab_joint = require_dict(
            get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "joint_comparison"), "abcde"), "ab_joint"
        )
        assert_equal(
            {
                "jointly_observable_rows": require_int(
                    get_path(ab, ("qa_c3_and_d_direct_wheel_evaluation", "jointly_observable_rows"), "abcde"),
                    "ab.joint_rows",
                ),
                "core_alarm": require_int(ab_joint.get("core_alarm"), "ab_joint.core_alarm"),
                "phase2_alarm": require_int(ab_joint.get("phase2_alarm"), "ab_joint.phase2_alarm"),
                "core_normal_to_phase2_alarm": require_int(
                    ab_joint.get("core_normal_to_phase2_alarm"), "ab_joint.cn2a"
                ),
                "core_alarm_to_phase2_normal": require_int(
                    ab_joint.get("core_alarm_to_phase2_normal"), "ab_joint.ca2n"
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

    # Unexecuted vs Out-of-Scope items
    genuine_opt = bool(cache.get("genuine_optimized_executed", False))
    if not genuine_opt:
        gate.add_unexecuted(
            "p2.real_optimized_route",
            "実 Optimized 演算経路の監査ホスト上での独立実行",
            (
                "監査ホスト Intel Xeon は実 Optimized 非適格のため未実行"
                "（Standard フォールバックは合格不計上；開発者提出 AMD EPYC 9V74 記録との相互整合のみ確認）"
            ),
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

    approved_routes = ["Standard", "Optimized"] if genuine_opt else ["Standard"]
    route_label = "Standard／実 Optimized 両経路" if genuine_opt else "Standard 演算経路（実 Optimized 独立実行を除く）"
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
                "Standard": {"core": "Standard", "phase2": "Standard", "independently_executed": "d2_full" in cache},
                "Optimized": {
                    "independently_executed": genuine_opt,
                    "developer_epyc_9v74_record_sha256": sha256_path(dev_c5_path) if dev_c5 else None,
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
            raw_findings = json.loads(args.findings_json.read_text(encoding="utf-8"))
            findings_override = require_dict(raw_findings, "findings_json")
        except (OSError, json.JSONDecodeError, EvidenceSchemaError) as exc:
            dest = args.out_evidence_json.resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            err_doc = {
                "verdict": {
                    "overall": "INDETERMINATE",
                    "exit_code": EXIT_INDETERMINATE,
                    "derived_from_raw_evidence": True,
                    "scope": "承認なし（INDETERMINATE）",
                    "approved_routes": [],
                    "summary": f"findings-json の読込または型検証に失敗: {exc}",
                }
            }
            dest.write_text(json.dumps(err_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(json.dumps({"written": str(dest), "verdict": "INDETERMINATE", "exit_code": EXIT_INDETERMINATE}))
            return EXIT_INDETERMINATE

    evidence, exit_code = evaluate_p2(
        args.raw_dir.resolve(),
        required_routes=required_routes,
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
        except (OSError, json.JSONDecodeError) as exc:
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
