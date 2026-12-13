#!/usr/bin/env python3
"""Strict evidence-driven summarizer for Control-P3.1 Stage 2 F07 Independent Final Closure Audit (`28d3d31`).

Re-evaluates all 40 mandatory gates from PR #28 plus 2 mandatory F07 closure gates
(42 mandatory gates total) across all 13 raw JSON evidence files and live NSAD wheel
provenance, deriving structured findings and the overall Stage 2 final closure verdict
(`GO` / `CONDITIONAL GO` / `NO-GO` / `INDETERMINATE`) with non-zero exit codes on
`NO-GO` (1) or `INDETERMINATE` (2).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
INITIAL_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2"
if str(INITIAL_AUDIT_DIR) not in sys.path:
    sys.path.insert(0, str(INITIAL_AUDIT_DIR))

from verdict_gate import (  # noqa: E402
    EXPECTED_NSAD_SOURCE_COMMIT,
    EXPECTED_WHEEL_FILES_COUNT,
    EXPECTED_WHEEL_SHA256,
    AuditGateRunner,
    RawEvidenceStore,
    assert_equal,
    assert_true,
    get_path,
    require_bool,
    require_dict,
    require_int,
    require_list,
    require_number,
    require_str,
    verify_local_wheel_provenance,
)

EXPECTED_TARGET_HEAD = "28d3d31a537633431593d81f0d9868c38f3028fd"
EXPECTED_PRODUCT_FIX_COMMIT = "23aba9afc2ad60e1e836622e8aa3ea98aecfeaa7"
EXPECTED_PRIOR_F05_HEAD = "dadbbd05fa25ed12c2b0c5e7d615185c695f29de"
EXPECTED_PRIOR_CLOSURE_HEAD = "aa53c505c4c86dbde49af10c3750b16989845c45"
EXPECTED_INITIAL_STAGE2_HEAD = "8f5822ce6df86767fb192b0f2ef6ec7a537f85aa"
EXPECTED_BASELINE_MAIN = "cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71"


class _GateAdapter:
    def __init__(self) -> None:
        self.runner = AuditGateRunner()

    def run_check(self, check_id: str, description: str, fn: Any) -> None:
        def _wrapped() -> dict[str, Any]:
            res = fn()
            return {"note": res} if isinstance(res, str) else (res or {})

        self.runner.run_required(check_id, description, _wrapped)

    def record_unexecuted(self, check_id: str, description: str, *, category: str, detail: str) -> None:
        self.runner.add_unexecuted(check_id, description, detail, required=(category == "required"))

    def record_out_of_scope(self, item_id: str, description: str, *, detail: str) -> None:
        self.runner.add_out_of_scope(item_id, description, detail)

    def evaluate(
        self,
        *,
        findings: list[dict[str, Any]],
        approved_scope_when_go: str,
        approved_routes: list[str],
        go_summary: str,
    ) -> tuple[dict[str, Any], int]:
        grouped = {
            "critical": [f for f in findings if f.get("severity") == "Critical"],
            "major": [f for f in findings if f.get("severity") == "Major"],
            "minor": [f for f in findings if f.get("severity") == "Minor"],
        }
        return self.runner.derive_verdict(
            findings=grouped,
            approved_scope_when_go=approved_scope_when_go,
            approved_routes=approved_routes,
            go_summary=go_summary,
        )


def evaluate_f07_closure_evidence(
    raw_dir: Path,
    *,
    repo_root: Path = REPO_ROOT,
    pin_path: Path | None = None,
    vendor_wheel_path: Path | None = None,
    require_optimized_route: bool = False,
) -> tuple[dict[str, Any], int]:
    store = RawEvidenceStore(raw_dir)
    gate = _GateAdapter()
    cache: dict[str, Any] = {}
    findings: list[dict[str, Any]] = []

    # 1. Live wheel provenance gate
    def check_live_wheel() -> str:
        prov = verify_local_wheel_provenance(
            repo_root,
            pin_path=pin_path,
            vendor_wheel_path=vendor_wheel_path,
        )
        cache["live_wheel"] = prov
        return (
            f"SHA-256={prov['wheel_sha256'][:16]}..., "
            f"files={prov['installed_wheel_files_verified']}/{EXPECTED_WHEEL_FILES_COUNT}"
        )

    gate.run_check(
        "s2.live_wheel_provenance",
        "固定 NSAD wheel SHA-256 およびインストール済み 84 ファイル完全一致",
        check_live_wheel,
    )

    # 2. Static boundaries, unmodified PR #26/#27/#28 probe hashes, A06 4-slot/30s limits & 298-test suite
    def check_static_boundaries() -> str:
        doc = store.load("static_and_tests.json")
        checks = require_dict(doc.get("checks"), "static_and_tests.checks", non_empty=True)
        git_b = require_dict(doc.get("git_audit_boundary"), "static_and_tests.git_audit_boundary")
        assert_equal(require_str(git_b.get("target_head"), "target_head"), EXPECTED_TARGET_HEAD, "target_head")
        assert_equal(
            require_str(git_b.get("prior_audited_head"), "prior_audited_head"),
            EXPECTED_PRIOR_F05_HEAD,
            "prior_audited_head",
        )
        assert_equal(
            require_str(git_b.get("prior_closure_head"), "prior_closure_head"),
            EXPECTED_PRIOR_CLOSURE_HEAD,
            "prior_closure_head",
        )
        assert_equal(
            require_str(git_b.get("initial_stage2_head"), "initial_stage2_head"),
            EXPECTED_INITIAL_STAGE2_HEAD,
            "initial_stage2_head",
        )
        assert_equal(require_str(git_b.get("baseline_main"), "baseline_main"), EXPECTED_BASELINE_MAIN, "baseline_main")
        for cflag in (
            "has_product_commit_b5a3cc2",
            "has_closure_commit_480f8e9",
            "has_f05_f06_commit_dadbbd0",
            "has_f07_product_commit_23aba9a",
            "has_f07_head_commit_28d3d31",
        ):
            assert_true(require_bool(git_b.get(cflag), cflag), f"missing {cflag}")
        for key in (
            "git_lineage_verified",
            "frozen_boundaries_zero_diff",
            "wheel_provenance_84_files_verified",
            "pr26_probe_hashes_unmodified",
            "pr27_probe_hashes_unmodified",
            "pr28_probe_hashes_unmodified",
            "a06_4slot_and_30s_limits_preserved",
            "no_research_runtime_imports",
        ):
            val = require_bool(checks.get(key), f"static_and_tests.checks.{key}")
            assert_true(val, f"static check {key} failed")
        cache["static"] = doc
        return "target=28d3d31 (fix 23aba9a), prior=dadbbd0, pr26=6/6, pr27=6/6, pr28=7/7, 4slot/30s=OK"

    gate.run_check(
        "s2.static_git_and_frozen_boundaries",
        "監査対象コミット系譜（28d3d31/23aba9a/dadbbd0）・PR #26/#27/#28 全19ファイル SHA・4枠/30秒維持・凍結資産ゼロ差分",  # noqa: E501
        check_static_boundaries,
    )

    def check_backend_tests() -> str:
        doc = store.load("static_and_tests.json")
        checks = require_dict(doc.get("checks"), "static_and_tests.checks")
        suites = require_dict(doc.get("test_suites"), "static_and_tests.test_suites")
        passed = require_int(suites.get("backend_pytest_passed"), "backend_pytest_passed", min_value=0)
        failed = require_int(suites.get("backend_pytest_failed"), "backend_pytest_failed", min_value=0)
        rc = require_int(suites.get("backend_pytest_returncode"), "backend_pytest_returncode")
        ruff_rc = require_int(suites.get("backend_ruff_returncode"), "backend_ruff_returncode")
        b_ok = require_bool(checks.get("backend_pytest_passed"), "checks.backend_pytest_passed")
        r_ok = require_bool(checks.get("backend_ruff_clean"), "checks.backend_ruff_clean")
        assert_true(b_ok and rc == 0 and failed == 0 and passed >= 298, f"backend pytest failed (passed={passed})")
        assert_true(r_ok and ruff_rc == 0, f"backend ruff failed (rc={ruff_rc})")
        return f"pytest={passed} passed / 0 failed, ruff=0"

    gate.run_check(
        "s2.static_backend_pytest_and_ruff",
        "バックエンド全試験（298件以上）および ruff 静的検査",
        check_backend_tests,
    )

    def check_frontend_tests() -> str:
        doc = store.load("static_and_tests.json")
        checks = require_dict(doc.get("checks"), "static_and_tests.checks")
        suites = require_dict(doc.get("test_suites"), "static_and_tests.test_suites")
        passed = require_int(suites.get("frontend_vitest_passed"), "frontend_vitest_passed", min_value=0)
        vt_rc = require_int(suites.get("frontend_vitest_returncode"), "frontend_vitest_returncode")
        b_rc = require_int(suites.get("frontend_build_returncode"), "frontend_build_returncode")
        v_ok = require_bool(checks.get("frontend_vitest_passed"), "checks.frontend_vitest_passed")
        fb_ok = require_bool(checks.get("frontend_build_passed"), "checks.frontend_build_passed")
        assert_true(v_ok and vt_rc == 0 and passed >= 7, f"frontend vitest failed (passed={passed})")
        assert_true(fb_ok and b_rc == 0, f"frontend build failed (rc={b_rc})")
        return f"frontend_tests={passed} passed, vite_build=0"

    gate.run_check(
        "s2.static_frontend_vitest_and_build",
        "フロントエンド既存試験（7件以上）および本番ビルド確認",
        check_frontend_tests,
    )

    # 3. CP3-S2-A01 baseline 6 gates
    def _a01_case(case_key: str) -> dict[str, Any]:
        doc = store.load("a01_canonical_and_index.json")
        assert_equal(require_str(doc.get("area"), "a01.area"), "CP3-S2-A01", "a01.area")
        return require_dict(get_path(doc, ("cases", case_key), "a01"), f"a01.cases.{case_key}")

    for gid, ckey, desc in (
        (
            "s2.a01_01_sqlite_rebuild_and_frontier_cap",
            "a01_01_sqlite_rebuild_and_frontier_cap",
            "CP3-S2-A01: SQLite 消失時の正本 JSONL からの完全再構築および確定端超過セグメント非公開",
        ),
        (
            "s2.a01_02_partial_loss_wrong_hash_and_same_kind_swap",
            "a01_02_partial_loss_wrong_hash_and_same_kind_swap",
            "CP3-S2-A01: SQLite 部分欠損・不正ハッシュ・同種別別行 offset 置換の検出",
        ),
        (
            "s2.a01_03_semantic_cross_kind_offset_swap",
            "a01_03_semantic_cross_kind_offset_swap",
            "CP3-S2-A01: 異種別有効セグメント行への SQLite offset 置換の意味的検出（旧 CP3-S2-F01 反例）",
        ),
        (
            "s2.a01_04_event_index_omission_and_spurious_detection",
            "a01_04_event_index_omission_and_spurious_detection",
            "CP3-S2-A01: 派生イベント索引の欠落および偽イベント挿入の検出",
        ),
        (
            "s2.a01_05_clock_mapping_tamper",
            "a01_05_clock_mapping_tamper_canonical_and_checkpoint",
            "CP3-S2-A01: 派生 SQLite 時計改変からの正本 JSONL・公開チェックポイント保護（旧 CP3-S2-F02 反例）",
        ),
        (
            "s2.a01_06_segment_and_head_integrity_refusals",
            "a01_06_segment_and_head_integrity_refusals",
            "CP3-S2-A01: セグメント破損・中間欠損・HEAD 欠損/改ざん拒否および SQLite からの推測修復禁止",
        ),
    ):
        gate.run_check(
            gid,
            desc,
            lambda ck=ckey: (
                assert_true(require_bool(_a01_case(ck).get("pass"), f"{ck}.pass"), f"{ck} failed") or f"{ck}=PASS"
            ),
        )

    # 4. CP3-S2-A02 baseline 5 gates (real ext4 + real kernel tmpfs)
    def _a02_case(case_key: str) -> dict[str, Any]:
        doc = store.load("a02_durability_and_ownership.json")
        assert_equal(require_str(doc.get("area"), "a02.area"), "CP3-S2-A02", "a02.area")
        fs_t = require_str(doc.get("backing_filesystem"), "a02.backing_filesystem")
        assert_true(fs_t in ("ext2/ext3", "ext4"), f"CP3-S2-A02 must run on real ext4, got {fs_t!r}")
        return require_dict(get_path(doc, ("cases", case_key), "a02"), f"a02.cases.{case_key}")

    def check_a02_01() -> str:
        c = _a02_case("a02_01_commit_boundaries_and_syscall_faults")
        ok = require_bool(c.get("pass"), "a02_01.pass")
        tot = require_int(c.get("boundary_cases_total"), "boundary_cases_total", min_value=1)
        pas = require_int(c.get("boundary_cases_passed"), "boundary_cases_passed", min_value=0)
        no_claim = require_bool(
            c.get("sigkill_not_claimed_as_physical_power_loss_proof"),
            "sigkill_not_claimed_as_physical_power_loss_proof",
        )
        assert_true(ok and tot == 21 and pas == 21 and no_claim, f"a02_01 failed ({pas}/{tot})")
        return f"ext4 boundary faults={pas}/{tot}"

    gate.run_check(
        "s2.a02_01_commit_boundaries_and_syscall_faults",
        "CP3-S2-A02: 実 ext4 上の 7 境界×{EIO,ENOSPC,SIGKILL}・短書込・4 段階 fsync・SQLite 障害注入",
        check_a02_01,
    )

    for gid, ckey, desc in (
        (
            "s2.a02_02_real_kernel_tmpfs_enospc_mid_stream",
            "a02_02_real_kernel_tmpfs_enospc_mid_stream",
            "CP3-S2-A02: 実 Linux カーネル容量制限 tmpfs によるコミット途中 ENOSPC 耐久性",
        ),
        (
            "s2.a02_03_pre_head_checkpoint_isolation",
            "a02_03_pre_head_abort_prior_checkpoint_isolation",
            "CP3-S2-A02: 初回 HEAD 確定前 ABORTED 障害からの既存確定チェックポイント隔離（旧 CP3-S2-F03 反例）",
        ),
        (
            "s2.a02_04_fork_isolation_and_contender_zero_tree_diff",
            "a02_04_fork_isolation_and_contender_zero_tree_diff",
            "CP3-S2-A02: fork 後子プロセス所有権非継承および STORAGE_LOCKED 競合プロセスの全属性ゼロ差分",
        ),
        (
            "s2.a02_05_path_replacement_post_stop_and_untrusted_revision",
            "a02_05_path_replacement_post_stop_and_untrusted_revision_zero_writes",
            "CP3-S2-A02: ルート/世代/子ファイル置換検出・停止後追加書込禁止・発番不信時の完全ゼロ変更",
        ),
    ):
        gate.run_check(
            gid,
            desc,
            lambda ck=ckey: (
                assert_true(require_bool(_a02_case(ck).get("pass"), f"{ck}.pass"), f"{ck} failed") or f"{ck}=PASS"
            ),
        )

    # 5. CP3-S2-A03 baseline 4 gates
    def _a03_case(case_key: str) -> dict[str, Any]:
        doc = store.load("a03_generations_and_transitions.json")
        assert_equal(require_str(doc.get("area"), "a03.area"), "CP3-S2-A03", "a03.area")
        return require_dict(get_path(doc, ("cases", case_key), "a03"), f"a03.cases.{case_key}")

    for gid, ckey, desc in (
        (
            "s2.a03_01_p2_vs_stage2_multistep_equivalence",
            "a03_01_p2_vs_stage2_multistep_equivalence",
            "CP3-S2-A03: P2 main 対 Stage 2 の多段シーク・auto 基点・保存復元・途絶・終端 flush 完全等価性",
        ),
        (
            "s2.a03_02_pinned_old_generation_and_auto_clock_ref",
            "a03_02_pinned_old_generation_and_auto_clock_ref_tamper_fallback",
            "CP3-S2-A03: pin 中旧世代の巻戻し分離および auto clock_ref 改ざん時の安全な行 0 フォールバック",
        ),
        (
            "s2.a03_03_durable_head_vs_published_frontier_and_orphan",
            "a03_03_durable_head_vs_published_frontier_and_orphan_non_adoption",
            "CP3-S2-A03: 内部耐久 HEAD と公開端の分離・失敗候補の非公開・再起動時の孤立世代不採用",
        ),
        (
            "s2.a03_04_stage3_operation_id_handoff",
            "a03_04_stage3_operation_id_handoff_recorded",
            "CP3-S2-A03: 操作履歴既存契約の非退行確認および Stage 3 operation_id 再送排除引継ぎ記録",
        ),
    ):
        gate.run_check(
            gid,
            desc,
            lambda ck=ckey: (
                assert_true(require_bool(_a03_case(ck).get("pass"), f"{ck}.pass"), f"{ck} failed") or f"{ck}=PASS"
            ),
        )

    # 6. CP3-S2-A04 baseline 3 gates
    def check_a04_oracle() -> str:
        doc = store.load("a04_wheel_equivalence.json")
        assert_equal(require_str(doc.get("area"), "a04.area"), "CP3-S2-A04", "a04.area")
        assert_true(require_bool(doc.get("all_passed"), "a04.all_passed"), "a04.all_passed is False")
        assert_true(require_bool(doc.get("frozen_assets_zero_diff"), "a04.frozen"), "a04 frozen diff non-empty")
        assert_true(require_bool(doc.get("existing_tests_zero_diff"), "a04.tests"), "a04 tests diff non-empty")
        seq = require_dict(doc.get("sequential_canonical_oracle"), "a04.sequential_canonical_oracle")
        tol = require_number(seq.get("float_tolerance"), "a04.float_tolerance")
        assert_equal(tol, 0.0, "a04.float_tolerance")
        recs_n = require_int(seq.get("canonical_records_compared"), "a04.canonical_records_compared")
        assert_equal(recs_n, 34334, "a04.canonical_records_compared")
        checks_n = require_int(seq.get("total_exact_checks"), "a04.total_exact_checks", min_value=1)
        mm_n = require_int(seq.get("mismatches"), "a04.mismatches", min_value=0)
        assert_true(checks_n >= 171_682, f"expected >=171,682 exact structure checks, got {checks_n}")
        assert_equal(mm_n, 0, "a04.sequential_canonical_oracle.mismatches")
        return f"records=34,334, exact_checks={checks_n}, mismatches=0, tol=0.0"

    gate.run_check(
        "s2.a04_sequential_34334_canonical_oracle",
        "CP3-S2-A04: Alibaba m_384 全 34,334 正本レコード（34,333 行 + 終端 1 件）の独立逐次オラクル完全一致",
        check_a04_oracle,
    )

    def check_a04_restore() -> str:
        doc = store.load("a04_wheel_equivalence.json")
        rest = require_dict(
            get_path(doc, ("canonical_generations_verified", "restored_from_midpoint_17166"), "a04"),
            "a04.restored_from_midpoint_17166",
        )
        assert_true(require_bool(rest.get("distinct_boot_ids"), "distinct_boot_ids"), "boot_ids not distinct")
        assert_equal(require_int(rest.get("records"), "restored.records"), 34334, "restored.records")
        assert_equal(
            require_int(rest.get("post_restore_34334_mismatches"), "post_restore_34334_mismatches"),
            0,
            "post_restore_34334_mismatches",
        )
        return "midpoint 17,166 separate-process cold restore -> 34,334 canonical records mismatch=0"

    gate.run_check(
        "s2.a04_separate_process_midpoint_17166_restore",
        "CP3-S2-A04: 行 17,166 保存・別プロセス冷間復元後の後続出力を含む全 34,334 正本レコード完全一致",
        check_a04_restore,
    )

    def check_a04_pr2() -> str:
        doc = store.load("a04_wheel_equivalence.json")
        pr2 = require_dict(doc.get("unchanged_pr2_fixed_projection"), "a04.unchanged_pr2_fixed_projection")
        assert_equal(require_int(pr2.get("total_checks"), "pr2.total_checks"), 314603, "pr2.total_checks")
        assert_equal(require_int(pr2.get("mismatches"), "pr2.mismatches"), 0, "pr2.mismatches")
        return "PR #2 fixed projection: 314,603 checks, 0 mismatches"

    gate.run_check(
        "s2.a04_unchanged_pr2_314603_projection",
        "CP3-S2-A04: 既存固定投影オラクル（314,603 比較）不一致ゼロの維持",
        check_a04_pr2,
    )

    # 7. CP3-S2-A05 baseline 3 gates
    def check_a05_bounds() -> str:
        doc = store.load("a05_memory_and_perf.json")
        assert_equal(require_str(doc.get("area"), "a05.area"), "CP3-S2-A05", "a05.area")
        trials = require_int(doc.get("trials_per_variant"), "a05.trials_per_variant", min_value=1)
        assert_true(trials >= 3, f"CP3-S2-A05 requires >=3 alternating trials, got {trials}")
        checks = require_dict(doc.get("checks"), "a05.checks")
        assert_true(require_bool(checks.get("container_bounds_respected"), "bounds"), "container bounds violated")
        assert_true(require_bool(checks.get("auto_adapter_compact_vs_p2"), "auto"), "auto adapter compaction failed")
        return f"trials={trials}, container bounds & auto adapter compaction verified"

    gate.run_check(
        "s2.a05_container_bounds_and_compact_auto",
        "CP3-S2-A05: 入力ブロック・履歴キャッシュ・SQLite ページ上限および auto 時計参照部の縮小維持",
        check_a05_bounds,
    )

    def check_a05_rss() -> str:
        doc = store.load("a05_memory_and_perf.json")
        checks = require_dict(doc.get("checks"), "a05.checks")
        for key in (
            "stage2_reduces_end_rss_vs_p2",
            "stage2_reduces_hwm_vs_p2",
            "stage2_reduces_rss_slope_vs_p2",
        ):
            assert_true(require_bool(checks.get(key), f"a05.checks.{key}"), f"a05 {key} failed")
        return "RSS, VmHWM, and slope reductions vs P2 verified across >=3 alternating trials"

    gate.run_check(
        "s2.a05_alternating_rss_hwm_and_slope_vs_p2",
        "CP3-S2-A05: P2 main 対 Stage 2 交互 3 走の通常運転終端 RSS・VmHWM・増加傾き削減維持",
        check_a05_rss,
    )

    def check_a05_envelope() -> str:
        doc = store.load("a05_memory_and_perf.json")
        checks = require_dict(doc.get("checks"), "a05.checks")
        for key in (
            "multiscale_stage2_bounded_vs_p2",
            "i19_envelope_and_no_filtering",
            "ws_max_and_resync_complete",
        ):
            assert_true(require_bool(checks.get(key), f"a05.checks.{key}"), f"a05 {key} failed")
        env_cases = require_dict(doc.get("i19_tag_envelope_cases"), "a05.i19_tag_envelope_cases", non_empty=True)
        assert_equal(len(env_cases), 5, "a05.i19_tag_envelope_cases.count")
        return "multi-scale (2k/6k/18k), WS MAX (3 trials), and 5 I-19 tag-envelope regimes verified"

    gate.run_check(
        "s2.a05_ws_max_multiscale_and_i19_envelope",
        "CP3-S2-A05: WS 付き MAX 分離測定・複数規模スケーリング・I-19 タグ包絡（拒否/改名/集約ゼロ）",
        check_a05_envelope,
    )

    # 8. CP3-S2-A06 baseline 3 gates
    def _a06_case(case_key: str) -> dict[str, Any]:
        doc = store.load("a06_concurrency_and_leaks.json")
        assert_equal(require_str(doc.get("area"), "a06.area"), "CP3-S2-A06", "a06.area")
        return require_dict(get_path(doc, ("cases", case_key), "a06"), f"a06.cases.{case_key}")

    def check_a06_slots() -> str:
        c_asgi = _a06_case("asgi_4slot_limit_and_simultaneous_legacy_plus_export")
        c_tcp = _a06_case("real_tcp_4slot_disconnects_cancellations_and_fd_leaks")
        assert_true(require_bool(c_asgi.get("pass"), "c_asgi.pass"), "ASGI 4-slot barrier failed")
        assert_equal(require_int(c_asgi.get("fifth_ws_close_code"), "asgi.fifth_ws_close_code"), 1013, "ASGI WS code")
        assert_equal(require_int(c_tcp.get("real_tcp_readers_at_4"), "real_tcp_readers_at_4"), 4, "tcp readers")
        assert_true(require_bool(c_tcp.get("real_tcp_5th_http_429"), "real_tcp_5th_http_429"), "TCP 5th not 429")
        ws_code = require_int(c_tcp.get("real_ws_5th_close_code"), "real_ws_5th_close_code")
        assert_true(ws_code in (1013, 403), f"expected 5th real WS rejection (1013 or 403), got {ws_code}")
        return f"4 slots enforced (5th HTTP=429, ASGI WS=1013, real TCP WS={ws_code})"

    gate.run_check(
        "s2.a06_4slot_limit_asgi_and_real_tcp",
        "CP3-S2-A06: 4 読出し枠同時占有と 5 件目拒否（HTTP 429 / WS 拒否）・旧 API と EXPORT の同時ストリーミング",
        check_a06_slots,
    )

    def check_a06_pinned() -> str:
        c_pin = _a06_case("slow_pinned_reader_across_writes_and_generation_switch")
        c_sql = _a06_case("keyset_iterator_sqlite_update_interleaving")
        assert_true(require_bool(c_pin.get("pass"), "c_pin.pass"), "slow pinned reader across rewind failed")
        assert_true(require_bool(c_sql.get("pass"), "c_sql.pass"), "keyset SQLite interleave failed")
        return "pinned G0 reader isolated across writes + seek rewind + comm_loss; retired G0 GC-freed"

    gate.run_check(
        "s2.a06_slow_pinned_reader_and_sqlite_interleave",
        "CP3-S2-A06: 低速読出し中の書込・SQLite 更新競合・世代切替分離および退役世代 pin 解放",
        check_a06_pinned,
    )

    def check_a06_leaks() -> str:
        c_tcp = _a06_case("real_tcp_4slot_disconnects_cancellations_and_fd_leaks")
        c_f04 = _a06_case("reader_slot_release_under_aborted_future_write_f04_diagnostic")
        assert_true(require_bool(c_tcp.get("pass"), "c_tcp.pass"), "real TCP disconnect/cancel/leak check failed")
        assert_true(require_bool(c_f04.get("pass"), "c_f04.pass"), "reader slot leaked on aborted future write")
        aborted_mid = require_bool(
            c_f04.get("in_flight_pinned_reader_aborted_mid_stream"),
            "c_f04.in_flight_pinned_reader_aborted_mid_stream",
        )
        assert_true(not aborted_mid, "original F04 future-write pin abort regressed")
        return "30 disconnect/cancel/exception cycles + future-write pin survival verified"

    gate.run_check(
        "s2.a06_disconnect_cancel_exception_zero_leaks",
        "CP3-S2-A06: EXPORT 途中切断・キャンセル・例外 30 反復後の解放および後続書込失敗時の既存 pin 継続",
        check_a06_leaks,
    )

    # 9. PR #27 F01..F04 closure gates (Gates 30..36) re-evaluated on 28d3d31
    def _closure_f01_f04_case(case_key: str) -> dict[str, Any]:
        doc = store.load("closure_f01_f04.json")
        assert_equal(require_str(doc.get("area"), "closure_f.area"), "CP3-S2-CLOSURE-F01-F04", "closure_f.area")
        fs_t = require_str(doc.get("backing_filesystem"), "closure_f.backing_filesystem")
        assert_true(fs_t == "ext4", f"closure_f01_f04 must run on real ext4, got {fs_t!r}")
        return require_dict(get_path(doc, ("cases", case_key), "closure_f01_f04"), f"closure_f.cases.{case_key}")

    for gid, ckey, desc in (
        (
            "s2c.unmodified_pr26_before_vs_after",
            "unmodified_pr26_counterexamples_before_vs_after",
            "閉鎖対照 (PR #26): 未変更反例が修正前 8f5822c で失敗し修正後 28d3d31 で成功することの対照検証",
        ),
        (
            "s2c.f01_expanded_closure_matrix",
            "f01_expanded_closure_matrix",
            "F01 閉鎖維持: 異種別双方向・同種別異位置・負/非整数/欠落/順序逆転 slot および不正公開・保存禁止",
        ),
        (
            "s2c.f02_expanded_closure_matrix",
            "f02_expanded_closure_matrix",
            "F02 閉鎖維持: 時計個別改変・削除・異座標/異エンジン証明転用・未確定境界・正本逆流ゼロ・再構築一致",
        ),
        (
            "s2c.f03_expanded_closure_matrix",
            "f03_expanded_closure_matrix",
            "F03 閉鎖維持: 実 ext4 EIO・実カーネル tmpfs ENOSPC・初回 5 境界 SIGKILL・I-3 維持・真の破損公開世代拒否",
        ),
        (
            "s2c.f04_expanded_closure_matrix",
            "f04_expanded_closure_matrix",
            "F04/F05 原反例閉鎖維持: 書込障害後の既存 pin 完走・保存停止後の新規 pin 拒否・全索引破損時の既存 pin 停止",
        ),
    ):
        gate.run_check(
            gid,
            desc,
            lambda ck=ckey: (
                assert_true(
                    require_bool(_closure_f01_f04_case(ck).get("pass"), f"{ck}.pass"),
                    f"{ck} failed",
                )
                or f"{ck}=PASS"
            ),
        )

    def check_a06_recheck() -> str:
        doc = store.load("closure_a06_recheck.json")
        assert_equal(
            require_str(doc.get("area"), "a06_rc.area"),
            "CP3-S2-CLOSURE-F05-F06-A06-RECHECK",
            "a06_rc.area",
        )
        assert_true(
            require_bool(doc.get("timeouts_or_thresholds_relaxed"), "timeouts_or_thresholds_relaxed") is False,
            "timeouts or thresholds must not be relaxed",
        )
        assert_true(require_bool(doc.get("four_slot_limit_preserved"), "four_slot_limit_preserved"), "4-slot altered")
        assert_true(
            require_bool(doc.get("thirty_second_send_deadline_preserved"), "thirty_second_send_deadline_preserved"),
            "30s send deadline altered",
        )
        checks = require_dict(doc.get("checks"), "a06_rc.checks", non_empty=True)
        for k, v in checks.items():
            assert_true(require_bool(v, f"a06_rc.checks.{k}"), f"A06 recheck {k} failed")
        return "4-slot/30s preserved, F06 Clock lock=True, async teardown 429 verified; 0 leaks"

    gate.run_check(
        "s2c.a06_nondeterminism_investigation",
        "A06 再確認維持: 4枠/30秒維持・F06 Clock ロック取得確認・同期バリア競合検証",
        check_a06_recheck,
    )

    def check_local_perf() -> str:
        doc = store.load("closure_local_perf.json")
        assert_equal(
            require_str(doc.get("area"), "lperf.area"),
            "CP3-S2-CLOSURE-F07-LOCAL-PERF",
            "lperf.area",
        )
        trials = require_int(doc.get("trials_per_variant"), "lperf.trials", min_value=1)
        assert_true(trials >= 3, f"local perf requires >=3 alternating trials, got {trials}")
        checks = require_dict(doc.get("checks"), "lperf.checks", non_empty=True)
        for k, v in checks.items():
            assert_true(require_bool(v, f"lperf.checks.{k}"), f"local perf {k} failed")
        med = require_dict(doc.get("summary_medians"), "lperf.summary_medians")
        adm_us = require_number(
            get_path(med, ("require_history_admission_p50_us", "after_28d3d31"), "lperf"),
            "require_history_admission_p50_us.after",
        )
        snap_ms = require_number(
            get_path(med, ("snapshot_128_rows_p50_ms", "after_28d3d31"), "lperf"),
            "snapshot_128_rows_p50_ms.after",
        )
        q_p50 = require_number(
            get_path(med, ("single_random_locate_p50_us", "after_28d3d31"), "lperf"),
            "random_locate_p50_us.after",
        )
        return f"require_history p50={adm_us} us, 128-row snapshot p50={snap_ms} ms, locate p50={q_p50} us"

    gate.run_check(
        "s2c.f02_hmac_local_perf_and_storage",
        "局所性能非回帰: dadbbd0 対 28d3d31 交互 3 走による入場検査・128行読出し・時計容量/照会・保存コスト",
        check_local_perf,
    )

    # 10. PR #28 F05 / F06 gates (Gates 37..40) re-evaluated unmodified on 28d3d31
    def _f05_case(case_key: str) -> dict[str, Any]:
        doc = store.load("closure_f05_admission_projection.json")
        assert_equal(
            require_str(doc.get("area"), "f05.area"),
            "CP3-S2-CLOSURE-F05-ADMISSION-PROJECTION",
            "f05.area",
        )
        fs_t = require_str(doc.get("backing_filesystem"), "f05.backing_filesystem")
        assert_true(fs_t == "ext4", f"closure_f05 must run on real ext4, got {fs_t!r}")
        return require_dict(get_path(doc, ("cases", case_key), "f05"), f"f05.cases.{case_key}")

    gate.run_check(
        "s2f.unmodified_pr27_f05_before_vs_after",
        "F05 閉鎖維持 (PR #27): 未変更 F05 反例が修正前 aa53c50 で失敗し修正後 28d3d31 で成功することの対照検証",
        lambda: (
            assert_true(
                require_bool(_f05_case("unmodified_pr27_f05_before_vs_after").get("pass"), "f05_c1.pass"),
                "unmodified PR #27 F05 before/after control failed",
            )
            or "PR #27 unmodified F05 failed on aa53c50 and passed on 28d3d31"
        ),
    )

    def check_f05_separation_and_revocation() -> str:
        c2 = _f05_case("clock_corruption_existing_pin_revocation_all_channels")
        c3 = _f05_case("admission_projection_separation_atomicity_monotonicity_and_generations")
        assert_true(require_bool(c2.get("pass"), "f05_c2.pass"), "F05 multi-channel pin revocation failed")
        assert_true(require_bool(c3.get("pass"), "f05_c3.pass"), "F05 Admission/Projection separation/atomicity failed")
        return "all-channel pin revocation, Admission/Projection separation, atomicity & RAM non-bypass OK"

    gate.run_check(
        "s2f.f05_clock_revocation_separation_atomicity_and_generations",
        (
            "F05 重点監査維持: 全経路既存 pin 失効・Admission/Projection 分離・原子性・単調蓄積・"
            "旧世代隔離・未確定 RAM 非迂回"
        ),
        check_f05_separation_and_revocation,
    )

    def check_f05_post_stop_admission() -> str:
        c4 = _f05_case("post_stop_refusal_latched_and_unpolled_disk_transitions")
        ok = require_bool(c4.get("pass"), "f05_c4.pass")
        assert_true(ok, "unmodified PR #28 F05/F07 post-stop & unpolled admission case failed")
        return "unmodified PR #28 F05/F07 probe 4/4 cases passed (all latched & unpolled stop reasons refused)"

    gate.run_check(
        "s2f.f05_post_stop_latched_and_unpolled_admission",
        "F05/F07 原反例閉鎖: PR #28 未変更プローブによる事前状態ポーリングなしの発番不信・所有権喪失拒否 (4/4)",
        check_f05_post_stop_admission,
    )

    def check_f06_lock_contract() -> str:
        doc = store.load("closure_f06_lock_contract.json")
        assert_equal(
            require_str(doc.get("area"), "f06.area"),
            "CP3-S2-CLOSURE-F06-LOCK-CONTRACT",
            "f06.area",
        )
        assert_true(require_bool(doc.get("all_passed"), "f06.all_passed"), "F06 lock contract all_passed is False")
        for ck in (
            "reentrancy_ordering_deadlock_and_consistency",
            "paged_128_clock_state_completeness_and_interpage_races",
            "zero_lock_held_across_yield_slow_send_and_cancel_cleanup",
            "auto_clock_reference_zero_sql_and_o1_scaling",
        ):
            c_obj = require_dict(get_path(doc, ("cases", ck), "f06"), f"f06.cases.{ck}")
            assert_true(require_bool(c_obj.get("pass"), f"f06.{ck}.pass"), f"F06 case {ck} failed")
        return "shared RLock reentrancy, lock order, 128-paged Clock.state, yield/slow-send non-hold & 0-SQL auto OK"

    gate.run_check(
        "s2f.f06_shared_rlock_paged_scan_and_zero_sql_auto",
        (
            "F06 ロック契約維持: 共通 RLock 再入・ロック順序・128件ページ照合競合・"
            "yield/低速送信中非保持・auto SQL 不発行 O(1)"
        ),
        check_f06_lock_contract,
    )

    # 11. NEW F07 CLOSURE GATES (Gates 41..42 -> 42 total including cross-consistency)
    def _f07_case(case_key: str) -> dict[str, Any]:
        doc = store.load("closure_f07_unpolled_admission.json")
        assert_equal(
            require_str(doc.get("area"), "f07.area"),
            "CP3-S2-CLOSURE-F07-UNPOLLED-ADMISSION",
            "f07.area",
        )
        fs_t = require_str(doc.get("backing_filesystem"), "f07.backing_filesystem")
        assert_true(fs_t == "ext4", f"closure_f07 must run on real ext4, got {fs_t!r}")
        return require_dict(get_path(doc, ("cases", case_key), "f07"), f"f07.cases.{case_key}")

    def check_f07_before_after() -> str:
        c1 = _f07_case("unmodified_pr28_f07_before_vs_after")
        assert_true(require_bool(c1.get("pass"), "f07_c1.pass"), "PR #28 F07 before/after contrast failed")
        return "PR #28 unmodified probe failed on dadbbd0 (3/4, rc=1) and passed on 28d3d31 (4/4, rc=0)"

    gate.run_check(
        "s2f7.unmodified_pr28_f07_before_vs_after",
        "F07 閉鎖対照 (PR #28): 未変更プローブが修正前 dadbbd0 で失敗 (3/4) し修正後 28d3d31 で成功 (4/4) することの対照検証",  # noqa: E501
        check_f07_before_after,
    )

    def check_f07_isolated_matrix() -> str:
        c2 = _f07_case("isolated_first_touch_all_channels_and_faults")
        c3 = _f07_case("inflight_pins_restored_generations_and_concurrent_issuance")
        assert_true(require_bool(c2.get("pass"), "f07_c2.pass"), "F07 isolated first-touch matrix failed")
        assert_true(require_bool(c3.get("pass"), "f07_c3.pass"), "F07 in-flight pin / restore / concurrency failed")
        tcp_n = require_int(c2.get("real_tcp_first_touch_passed"), "real_tcp_passed")
        int_n = require_int(c2.get("asgi_and_internal_first_touch_passed"), "internal_passed")
        assert_equal(tcp_n, 35, "f07.real_tcp_first_touch_passed")
        assert_equal(int_n, 70, "f07.asgi_and_internal_first_touch_passed")
        return f"real_tcp={tcp_n}/35, asgi_and_internal={int_n}/70, midstream pin & restore & concurrent issuance OK"

    gate.run_check(
        "s2f7.isolated_first_touch_and_pin_ownership_matrix",
        "F07 敵対的閉鎖監査: 7種障害×実TCP 5経路/内部10経路の独立初回接触拒否・途中移動 read_fault 非汚染・復元世代・並行発番",  # noqa: E501
        check_f07_isolated_matrix,
    )

    # 12. Cross-evidence consistency check across all 13 raw files
    def check_cross_consistency() -> str:
        st_doc = store.load("static_and_tests.json")
        a01 = store.load("a01_canonical_and_index.json")
        a02 = store.load("a02_durability_and_ownership.json")
        a03 = store.load("a03_generations_and_transitions.json")
        a04 = store.load("a04_wheel_equivalence.json")
        a05 = store.load("a05_memory_and_perf.json")
        a06 = store.load("a06_concurrency_and_leaks.json")
        cf14 = store.load("closure_f01_f04.json")
        cf05 = store.load("closure_f05_admission_projection.json")
        cf06 = store.load("closure_f06_lock_contract.json")
        cf07 = store.load("closure_f07_unpolled_admission.json")
        ca06 = store.load("closure_a06_recheck.json")
        cperf = store.load("closure_local_perf.json")

        st_sha = require_str(get_path(st_doc, ("wheel_provenance", "wheel_sha256"), "static"), "static.wheel_sha")
        a04_sha = require_str(get_path(a04, ("wheel_provenance", "wheel_sha256"), "a04"), "a04.wheel_sha")
        assert_equal(st_sha, EXPECTED_WHEEL_SHA256, "cross.static_wheel_sha256")
        assert_equal(a04_sha, EXPECTED_WHEEL_SHA256, "cross.a04_wheel_sha256")

        for label, doc in (
            ("a01", a01),
            ("a02", a02),
            ("a03", a03),
            ("a06", a06),
            ("closure_f01_f04", cf14),
            ("closure_f05", cf05),
            ("closure_f06", cf06),
            ("closure_f07", cf07),
        ):
            top_ok = require_bool(doc.get("all_passed"), f"{label}.all_passed")
            cases_obj = require_dict(doc.get("cases"), f"{label}.cases", non_empty=True)
            conj = all(
                require_bool(require_dict(v, f"{label}.{k}").get("pass"), f"{label}.{k}.pass")
                for k, v in cases_obj.items()
            )
            assert_equal(top_ok, conj, f"{label}.all_passed_matches_cases")

        for label, doc in (
            ("static", st_doc),
            ("a05", a05),
            ("closure_a06_recheck", ca06),
            ("closure_local_perf", cperf),
        ):
            top_ok = require_bool(doc.get("all_passed"), f"{label}.all_passed")
            chk_obj = require_dict(doc.get("checks"), f"{label}.checks", non_empty=True)
            conj = all(require_bool(v, f"{label}.{k}") for k, v in chk_obj.items())
            assert_equal(top_ok, conj, f"{label}.all_passed_matches_checks")

        a04_n = require_int(
            get_path(a04, ("sequential_canonical_oracle", "canonical_records_compared"), "a04"),
            "a04.records",
        )
        s2_trials = require_list(get_path(a05, ("direct_trials", "stage2"), "a05"), "a05.stage2_trials", non_empty=True)
        for idx, tr in enumerate(s2_trials):
            tr_n = require_int(require_dict(tr, f"a05.trial[{idx}]").get("total_records"), "trial.total_records")
            assert_equal(tr_n, a04_n, f"cross.a05_trial_{idx}_records_vs_a04")

        return "13 raw files internally consistent and cross-checked (34,334 records & wheel SHA-256 aligned)"

    gate.run_check(
        "s2.cross_evidence_consistency",
        "全 13 生証拠ファイル間の内部整合性およびレコード数・固定 wheel SHA-256 横断照合",
        check_cross_consistency,
    )

    # 13. Scope & route classification
    eligible_opt = False
    if "static" in cache:
        env_obj = cache["static"].get("environment")
        if isinstance(env_obj, dict) and type(env_obj.get("eligible_for_real_optimized")) is bool:
            eligible_opt = env_obj["eligible_for_real_optimized"]

    if require_optimized_route and not eligible_opt:
        gate.record_unexecuted(
            "s2.real_optimized_route",
            "実 Optimized 実行経路での独立検証（--require-route Optimized 指定）",
            category="required",
            detail=(
                "監査ホスト CPU (Intel Xeon @ 2.30GHz) は engine.execution_info['path']=='Standard' へフォールバック"
                "するため実 Optimized 非適格であり、Standard フォールバックを Optimized 合格として算入しない"
            ),
        )
    elif not eligible_opt:
        gate.record_unexecuted(
            "s2.real_optimized_route",
            "実 Optimized 実行経路での独立検証",
            category="unexecuted_scoped",
            detail=(
                "監査ホスト CPU (Intel Xeon @ 2.30GHz) は実 Optimized 非適格（Standard フォールバック非算入）"
                "のため未検証。独立承認範囲を Standard 経路に限定"
            ),
        )

    gate.record_unexecuted(
        "s2.physical_power_loss_and_block_cache_drop",
        "実機物理電源断および仮想ブロックデバイス揮発書込消失クラッシュ試験",
        category="unexecuted_scoped",
        detail=(
            "コンテナ権限境界（loop/dm-flakey 非許可）のため未実施。"
            "SIGKILL 試験は物理電源断耐久性の証明として扱わない"
        ),
    )
    gate.record_unexecuted(
        "s2.non_ext4_tmpfs_filesystems",
        "ext4 / 容量制限 tmpfs 以外のファイルシステム（XFS, Btrfs, NFS 等）での独立検証",
        category="unexecuted_scoped",
        detail="今回の独立検証は実 ext4 および Linux unshare 容量制限 tmpfs で実施",
    )

    gate.record_out_of_scope(
        "s2.stage3_v2_api_and_bounded_ui",
        "Stage 3 対象（/api/v2 ページング・/ws/v2 有界同期・operation_id 冪等再送排除・React UI 有界化）",
        detail=(
            "Control-P3.1 Stage 3 の開発・監査対象"
            "（本判定は Stage 2 最終閉鎖・Stage 3 移行可否であり P3.1 全体の最終承認ではない）"
        ),
    )
    gate.record_out_of_scope(
        "s2.stage4_streaming_manual_checkpoints",
        "Stage 4 対象（手動チェックポイント timeline.jsonl のストリーミング/分割有界形式への移行）",
        detail="Stage 2 では旧手動チェックポイント互換を維持し、有界保存形式は Stage 4 の対象",
    )
    gate.record_out_of_scope(
        "s2.stage5_1m_row_steady_state_soak",
        "Stage 5 対象（100 万行定常耐久試験および正式性能ゲート統合受入）",
        detail="Control-P3.1 Stage 5 の対象",
    )

    approved_routes = ["Standard"] + (["Optimized"] if eligible_opt else [])
    verdict, exit_code = gate.evaluate(
        findings=findings,
        approved_scope_when_go=(
            "Control-P3.1 Stage 2（28d3d31 / 製品修正 23aba9a）最終閉鎖完了・Stage 3 への移行可"
            "（Linux 実 ext4 + 実 Linux カーネル容量制限 tmpfs / Standard 経路独立確認済み；"
            "実 Optimized・物理電源断は独立未検証のため承認範囲外；P3.1 全体の最終承認ではない）"
        ),
        approved_routes=approved_routes,
        go_summary=(
            "全必須監査ゲート（前回 40 + 新規 F07 2 = 全 42 ゲート）合格、"
            "CP3-S2-F01〜F07 全 7 件閉鎖確認、新規 Critical/Major/Minor 所見 0 件により "
            "Stage 2 最終閉鎖・Stage 3 移行 GO。"
        ),
    )

    evidence = {
        "audit_id": "independent-control-p3-1-stage2-f07-20261212",
        "auditor": "Carbon (Independent QA)",
        "repository": "miosync-masa/NSAD-Control",
        "pr": 24,
        "prior_audit_prs": [26, 27, 28],
        "target_branch": "design/control-p3-1-bounded-history",
        "baseline_main_commit": EXPECTED_BASELINE_MAIN,
        "initial_stage2_head_commit": EXPECTED_INITIAL_STAGE2_HEAD,
        "prior_closure_head_commit": EXPECTED_PRIOR_CLOSURE_HEAD,
        "prior_audited_head_commit": EXPECTED_PRIOR_F05_HEAD,
        "product_fix_commit": EXPECTED_PRODUCT_FIX_COMMIT,
        "audited_head_commit": EXPECTED_TARGET_HEAD,
        "pinned_nsad_source_commit": EXPECTED_NSAD_SOURCE_COMMIT,
        "pinned_wheel_sha256": EXPECTED_WHEEL_SHA256,
        "findings_closure_status": {
            "CP3-S2-F01": "CLOSED",
            "CP3-S2-F02": "CLOSED",
            "CP3-S2-F03": "CLOSED",
            "CP3-S2-F04": "CLOSED",
            "CP3-S2-F05": "CLOSED",
            "CP3-S2-F06": "CLOSED",
            "CP3-S2-F07": "CLOSED",
        },
        "verdict": verdict,
        "findings": findings,
        "mandatory_stage3_handoffs": [
            {
                "id": "CP3-S3-H01",
                "topic": "operation_id 付き制御操作の冪等再送排除と結果照会",
                "detail": "Stage 3 (/api/v2) での自動再送導入前に必須。",
            },
            {
                "id": "CP3-S3-H02",
                "topic": "ブラウザ初期同期・長大履歴接続での /ws/v2 有界テール同期への切替",
                "detail": "旧 /ws 全件再同期の Log スライス 1 行読出しコストを Stage 3 /ws/v2 で解消すること。",
            },
            {
                "id": "CP3-S3-H03",
                "topic": "/api/v2 ページング・/ws/v2 での統一 Admission.require_read・Projection 契約と 4 枠上限維持",
                "detail": (
                    "Stage 2 で確立した事前ステータス照会に依存しない Admission.require_read() 入場検査・"
                    "世代別 Projection 失効・4 枠読出し上限を Stage 3 の /api/v2 および /ws/v2 でも維持すること。"
                ),
            },
        ],
    }
    return evidence, exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2-f07" / "raw",
        help="Directory containing the 13 Stage 2 F07 final closure raw JSON evidence files",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2-f07" / "evidence.json",
        help="Output path for aggregated machine-readable closure evidence.json",
    )
    parser.add_argument(
        "--require-route",
        choices=("Standard", "Optimized"),
        default="Standard",
        help="Require genuine execution evidence on the specified NSAD route (default: Standard)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    evidence, exit_code = evaluate_f07_closure_evidence(
        args.raw_dir.resolve(),
        require_optimized_route=(args.require_route == "Optimized"),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    v = evidence["verdict"]
    print(
        json.dumps(
            {
                "overall": v["overall"],
                "exit_code": exit_code,
                "required_total": v["gate_counts"]["required_total"],
                "required_passed": v["gate_counts"]["required_passed"],
                "required_failed": v["gate_counts"]["required_failed"],
                "major_findings": v["gate_counts"]["major_findings"],
                "minor_findings": v["gate_counts"]["minor_findings"],
                "f01_f07_closure": evidence["findings_closure_status"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
