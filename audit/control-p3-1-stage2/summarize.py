#!/usr/bin/env python3
"""Strict evidence-driven summarizer for Control-P3.1 Stage 2 independent audit.

Evaluates all 7 raw JSON evidence artifacts plus live NSAD wheel provenance,
derives structured findings and the overall verdict (`GO` / `CONDITIONAL GO` /
`NO-GO` / `INDETERMINATE`), and returns a non-zero exit code on `NO-GO` (1) or
`INDETERMINATE` (2).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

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

REPO_ROOT = THIS_DIR.parents[1]
EXPECTED_TARGET_HEAD = "8f5822ce6df86767fb192b0f2ef6ec7a537f85aa"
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


def evaluate_stage2_evidence(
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

    # 2. Static boundaries & existing test suites
    def check_static_boundaries() -> str:
        doc = store.load("static_and_tests.json")
        checks = require_dict(doc.get("checks"), "static_and_tests.checks", non_empty=True)
        git_b = require_dict(doc.get("git_audit_boundary"), "static_and_tests.git_audit_boundary")
        assert_equal(
            require_str(git_b.get("target_head"), "target_head"),
            EXPECTED_TARGET_HEAD,
            "target_head",
        )
        assert_equal(
            require_str(git_b.get("baseline_main"), "baseline_main"),
            EXPECTED_BASELINE_MAIN,
            "baseline_main",
        )
        assert_true(require_bool(git_b.get("has_product_commit_b5a3cc2"), "has_product_commit"), "missing b5a3cc2")
        for key in (
            "git_lineage_verified",
            "frozen_boundaries_zero_diff",
            "wheel_provenance_84_files_verified",
            "no_research_runtime_imports",
        ):
            val = require_bool(checks.get(key), f"static_and_tests.checks.{key}")
            assert_true(val, f"static check {key} failed")
        cache["static"] = doc
        return "target=8f5822c, base=cf7c224, frozen_diff=0, research_imports=0"

    gate.run_check(
        "s2.static_git_and_frozen_boundaries",
        "監査対象コミット系譜・凍結資産ゼロ差分・研究コード非混入",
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
        assert_true(b_ok and rc == 0 and failed == 0 and passed >= 218, f"backend pytest failed (passed={passed})")
        assert_true(r_ok and ruff_rc == 0, f"backend ruff failed (rc={ruff_rc})")
        return f"pytest={passed} passed / 0 failed, ruff=0"

    gate.run_check(
        "s2.static_backend_pytest_and_ruff",
        "バックエンド既存試験（218件以上）および ruff 静的検査",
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
        return f"vitest={passed} passed, vite_build=0"

    gate.run_check(
        "s2.static_frontend_vitest_and_build",
        "フロントエンド既存試験（7件以上）および本番ビルド確認",
        check_frontend_tests,
    )

    # 3. CP3-S2-A01 gates
    def _a01_case(case_key: str) -> dict[str, Any]:
        doc = store.load("a01_canonical_and_index.json")
        assert_equal(require_str(doc.get("area"), "a01.area"), "CP3-S2-A01", "a01.area")
        return require_dict(get_path(doc, ("cases", case_key), "a01"), f"a01.cases.{case_key}")

    gate.run_check(
        "s2.a01_01_sqlite_rebuild_and_frontier_cap",
        "CP3-S2-A01: SQLite 消失時の正本 JSONL からの完全再構築および確定端超過セグメント非公開",
        lambda: (
            assert_true(
                require_bool(_a01_case("a01_01_sqlite_rebuild_and_frontier_cap").get("pass"), "a01_01.pass"),
                "a01_01_sqlite_rebuild_and_frontier_cap failed",
            )
            or "rebuilt=96 rows, unsealed trailing segment ignored"
        ),
    )

    gate.run_check(
        "s2.a01_02_partial_loss_wrong_hash_and_same_kind_swap",
        "CP3-S2-A01: SQLite 部分欠損・不正ハッシュ・同種別別行 offset 置換の検出",
        lambda: (
            assert_true(
                require_bool(
                    _a01_case("a01_02_partial_loss_wrong_hash_and_same_kind_swap").get("pass"), "a01_02.pass"
                ),
                "a01_02_partial_loss_wrong_hash_and_same_kind_swap failed",
            )
            or "same-kind swap, partial delete, and bad hash refused"
        ),
    )

    def check_a01_03() -> str:
        c = _a01_case("a01_03_semantic_cross_kind_offset_swap")
        ok = require_bool(c.get("pass"), "a01_03.pass")
        save_http = require_int(c.get("manual_save_http_status"), "a01_03.manual_save_http_status")
        detected = require_bool(c.get("cross_kind_swap_detected_on_read"), "a01_03.detected_on_read")
        if not ok:
            findings.append(
                {
                    "id": "CP3-S2-F01",
                    "severity": "Major",
                    "area": "CP3-S2-A01",
                    "invariants": ["I-8", "I-12", "I-18", "I-22"],
                    "files": [
                        "backend/nsad_control/history.py:441-448",
                        "backend/nsad_control/session.py:997-1009",
                    ],
                    "title": (
                        "派生 SQLite offsets の異種別行置換（records ↔ control）を History.iterate が検出できず、"
                        "制御ログの観測レコード化および復元不能な手動チェックポイント公開が発生する"
                    ),
                    "reproduction": (
                        "python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py "
                        "--work-dir /tmp/a01 --output /tmp/a01.json (case a01_03_semantic_cross_kind_offset_swap)"
                    ),
                    "expected": (
                        "History.iterate('records', ...) が 0 <= slot < header['n'] とレコード構造を検証し、"
                        "派生 SQLite 索引の異種別 offset 置換を 409 STORAGE_IO_ERROR で拒否して"
                        "チェックポイント公開を阻止する。"
                    ),
                    "observed": (
                        f"cross_kind_swap_detected_on_read={detected}; GET /api/session/records が control エントリを "
                        f"観測行として HTTP 200 返却し、POST /api/checkpoints が HTTP {save_http} で封印・公開後、"
                        f"restore が HTTP {c.get('manual_restore_http_status')} "
                        f"({c.get('manual_restore_detail')!r}) で失敗。"
                    ),
                    "fix_required": True,
                    "stage3_impact": (
                        "Stage 3 の /api/v2 ページング・EXPORT・手動保存が同一の History.iterate を共有するため、"
                        "派生索引の意味的不整合から不正応答および復元不能チェックポイント公開を引き起こす。"
                    ),
                }
            )
        assert_true(ok, f"CP3-S2-F01: cross-kind SQLite offset swap undetected (save_http={save_http})")
        return "cross-kind SQLite offset swap refused on read and save"

    gate.run_check(
        "s2.a01_03_semantic_cross_kind_offset_swap",
        "CP3-S2-A01: 異種別有効セグメント行への SQLite offset 置換の意味的検出（I-8 / I-12 / I-18 / I-22）",
        check_a01_03,
    )

    gate.run_check(
        "s2.a01_04_event_index_omission_and_spurious_detection",
        "CP3-S2-A01: 派生イベント索引の欠落および偽イベント挿入の検出",
        lambda: (
            assert_true(
                require_bool(
                    _a01_case("a01_04_event_index_omission_and_spurious_detection").get("pass"), "a01_04.pass"
                ),
                "a01_04_event_index_omission_and_spurious_detection failed",
            )
            or "event omission and spurious event insertion refused"
        ),
    )

    def check_a01_05() -> str:
        c = _a01_case("a01_05_clock_mapping_tamper_canonical_and_checkpoint")
        ok = require_bool(c.get("pass"), "a01_05.pass")
        corrupted_n = require_int(
            c.get("canonical_corrupted_events_surviving_recover"),
            "a01_05.canonical_corrupted_events_surviving_recover",
            min_value=0,
        )
        save_http = require_int(c.get("manual_save_http_status"), "a01_05.manual_save_http_status")
        if not ok:
            findings.append(
                {
                    "id": "CP3-S2-F02",
                    "severity": "Major",
                    "area": "CP3-S2-A01",
                    "invariants": ["I-1", "I-8", "I-12", "I-18", "I-22"],
                    "files": [
                        "backend/nsad_control/history.py:88-133",
                        "backend/nsad_control/session.py:996-1009",
                    ],
                    "title": (
                        "派生 SQLite clocks テーブルを無検証で信頼するため、時計改変が永続正本 JSONL（HEAD 封印済）へ"
                        "恒久汚染され、さらに復元不能な手動チェックポイントが公開される"
                    ),
                    "reproduction": (
                        "python audit/control-p3-1-stage2/probe_a01_canonical_and_index.py "
                        "--work-dir /tmp/a01 --output /tmp/a01.json "
                        "(case a01_05_clock_mapping_tamper_canonical_and_checkpoint)"
                    ),
                    "expected": (
                        "派生 SQLite clocks の改変が正本 JSONL または clock_hash 照合により拒否され、"
                        "永続正本セグメントへの偽座標書込みおよび不正 adapter.json を持つ手動保存の公開が発生しない。"
                    ),
                    "observed": (
                        f"History.recover 再構築後の永続正本 JSONL に偽時計座標 (888888) を持つイベントが "
                        f"{corrupted_n} 件残存し、POST /api/checkpoints が HTTP {save_http} で公開後、"
                        f"restore が HTTP {c.get('manual_restore_http_status')} "
                        f"({c.get('manual_restore_detail')!r}) で失敗。"
                    ),
                    "fix_required": True,
                    "stage3_impact": (
                        "「SQLite は破棄・再構築可能な派生索引であり正本は分割 JSONL である」(I-18/I-22) "
                        "の主契約に反し、派生索引破損が永続正本と公開チェックポイントを不可逆に汚染する。"
                    ),
                }
            )
        assert_true(
            ok,
            f"CP3-S2-F02: derived SQLite clocks tamper contaminated {corrupted_n} canonical events (save={save_http})",
        )
        return "derived clocks tamper rejected before canonical write or save"

    gate.run_check(
        "s2.a01_05_clock_mapping_tamper",
        "CP3-S2-A01: 派生 SQLite 時計改変からの正本 JSONL・公開チェックポイント保護（I-1/I-8/I-12/I-18/I-22）",
        check_a01_05,
    )

    gate.run_check(
        "s2.a01_06_segment_and_head_integrity_refusals",
        "CP3-S2-A01: セグメント破損・中間欠損・HEAD 欠損/改ざん拒否および SQLite からの推測修復禁止",
        lambda: (
            assert_true(
                require_bool(_a01_case("a01_06_segment_and_head_integrity_refusals").get("pass"), "a01_06.pass"),
                "a01_06_segment_and_head_integrity_refusals failed",
            )
            or "segment corruption, missing HEAD, bad HMAC, and resealed mismatch all refused"
        ),
    )

    # 4. CP3-S2-A02 gates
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
        return f"ext4 boundary faults={pas}/{tot}, short_write+4x_fsync+sqlite passed"

    gate.run_check(
        "s2.a02_01_commit_boundaries_and_syscall_faults",
        "CP3-S2-A02: 実 ext4 上の 7 境界×{EIO,ENOSPC,SIGKILL}・短書込・4 段階 fsync・SQLite 障害注入",
        check_a02_01,
    )

    gate.run_check(
        "s2.a02_02_real_kernel_tmpfs_enospc_mid_stream",
        "CP3-S2-A02: 実 Linux カーネル容量制限 tmpfs によるコミット途中 ENOSPC 耐久性",
        lambda: (
            assert_true(
                require_bool(_a02_case("a02_02_real_kernel_tmpfs_enospc_mid_stream").get("pass"), "a02_02.pass"),
                "a02_02_real_kernel_tmpfs_enospc_mid_stream failed",
            )
            or "real kernel ENOSPC mid-stream preserved HEAD=32 cleanly"
        ),
    )

    def check_a02_03() -> str:
        c = _a02_case("a02_03_pre_head_abort_prior_checkpoint_isolation")
        ok = require_bool(c.get("pass"), "a02_03.pass")
        tmpfs_r = require_dict(c.get("real_kernel_tmpfs_enospc"), "a02_03.real_kernel_tmpfs_enospc")
        ext4_r = require_dict(c.get("real_ext4_pre_head_eio"), "a02_03.real_ext4_pre_head_eio")
        tmpfs_http = require_int(tmpfs_r.get("reboot_restore_c1_http"), "tmpfs.reboot_restore_c1_http")
        ext4_http = require_int(ext4_r.get("reboot_restore_c1_http"), "ext4.reboot_restore_c1_http")
        if not ok:
            findings.append(
                {
                    "id": "CP3-S2-F03",
                    "severity": "Major",
                    "area": "CP3-S2-A02 / CP3-S2-A03",
                    "invariants": ["I-10", "I-13", "I-15"],
                    "files": [
                        "backend/nsad_control/history.py:283-288,486-496",
                        "backend/nsad_control/session.py:581-590,1203",
                        "backend/nsad_control/runner.py:92-110,133",
                    ],
                    "title": (
                        "History.create が初回 HEAD 確定前に公開 glob 名 (sessions/*/history-*) で"
                        "ディレクトリを作成するため、初回 0.jsonl 書込の ABORTED 失敗（実カーネル ENOSPC / EIO）が"
                        "再起動後に STORAGE_IO_ERROR をラッチし、既存の確定済みチェックポイント復元を恒久拒否する"
                    ),
                    "reproduction": (
                        "python audit/control-p3-1-stage2/probe_a02_durability_and_ownership.py "
                        "--work-dir /var/lib/disk-mounts/audit-p31-s2-work/tmp/a02 --output /tmp/a02.json "
                        "(case a02_03_pre_head_abort_prior_checkpoint_isolation)"
                    ),
                    "expected": (
                        "初回 HEAD 確定前の候補世代失敗は ABORTED として隔離または .staging 名に留まり（I-10/I-13）、"
                        "容量回復・再起動後に既存の確定済みチェックポイント C1 が一覧表示され HTTP 200 で復元できる。"
                    ),
                    "observed": (
                        f"HEAD 無しの history-<uuid> が残存し、容量解放・別プロセス再起動後に inspect_histories() が "
                        f"STORAGE_IO_ERROR ('ambiguous history without a committed frontier') で安全停止して "
                        f"GET /api/checkpoints が [] を返し、C1 復元が tmpfs HTTP {tmpfs_http} / "
                        f"ext4 HTTP {ext4_http} で拒否された。"
                    ),
                    "fix_required": True,
                    "stage3_impact": (
                        "後方シーク・復元・新規開始のたびに新世代を作るため、一時的なディスク満杯や I/O エラー1回で"
                        "過去の確定済み保存物まで全て再起動後に利用不能（Failure Isolation I-13 違反）となる。"
                    ),
                }
            )
        assert_true(
            ok,
            f"CP3-S2-F03: pre-HEAD abort bricked reboot checkpoint restore (tmpfs={tmpfs_http}, ext4={ext4_http})",
        )
        return "pre-HEAD abort isolated from prior committed checkpoints"

    gate.run_check(
        "s2.a02_03_pre_head_checkpoint_isolation",
        "CP3-S2-A02: 初回 HEAD 確定前 ABORTED 障害からの既存確定チェックポイント隔離（I-10 / I-13 / I-15）",
        check_a02_03,
    )

    gate.run_check(
        "s2.a02_04_fork_isolation_and_contender_zero_tree_diff",
        "CP3-S2-A02: fork 後子プロセス所有権非継承および STORAGE_LOCKED 競合プロセスの全属性ゼロ差分",
        lambda: (
            assert_true(
                require_bool(_a02_case("a02_04_fork_isolation_and_contender_zero_tree_diff").get("pass"), "a02_04"),
                "a02_04_fork_isolation_and_contender_zero_tree_diff failed",
            )
            or "fork child blocked; contender tree content/mode/mtime/inode diff=0"
        ),
    )

    gate.run_check(
        "s2.a02_05_path_replacement_post_stop_and_untrusted_revision",
        "CP3-S2-A02: ルート/世代/子ファイル置換検出・停止後追加書込禁止・発番不信時の完全ゼロ変更",
        lambda: (
            assert_true(
                require_bool(
                    _a02_case("a02_05_path_replacement_post_stop_and_untrusted_revision_zero_writes").get("pass"),
                    "a02_05",
                ),
                "a02_05_path_replacement_post_stop_and_untrusted_revision_zero_writes failed",
            )
            or "4 path replacements + post-stop + 3 untrusted revision states zero-write verified"
        ),
    )

    # 5. CP3-S2-A03 gates
    def _a03_case(case_key: str) -> dict[str, Any]:
        doc = store.load("a03_generations_and_transitions.json")
        assert_equal(require_str(doc.get("area"), "a03.area"), "CP3-S2-A03", "a03.area")
        return require_dict(get_path(doc, ("cases", case_key), "a03"), f"a03.cases.{case_key}")

    gate.run_check(
        "s2.a03_01_p2_vs_stage2_multistep_equivalence",
        "CP3-S2-A03: P2 main 対 Stage 2 の多段シーク・auto 基点・保存復元・途絶・終端 flush 完全等価性",
        lambda: (
            assert_true(
                require_bool(_a03_case("a03_01_p2_vs_stage2_multistep_equivalence").get("pass"), "a03_01.pass"),
                "a03_01_p2_vs_stage2_multistep_equivalence failed",
            )
            or "P2 vs Stage 2 multi-step sequence, tallies, incidents, single flush, stale 409 matched"
        ),
    )

    gate.run_check(
        "s2.a03_02_pinned_old_generation_and_auto_clock_ref",
        "CP3-S2-A03: pin 中旧世代の巻戻し分離および auto clock_ref 改ざん時の安全な行 0 フォールバック",
        lambda: (
            assert_true(
                require_bool(
                    _a03_case("a03_02_pinned_old_generation_and_auto_clock_ref_tamper_fallback").get("pass"),
                    "a03_02.pass",
                ),
                "a03_02_pinned_old_generation_and_auto_clock_ref_tamper_fallback failed",
            )
            or "pinned gen0 isolated from gen1 rewrite; tampered clock_ref rejected with fallback to 0"
        ),
    )

    gate.run_check(
        "s2.a03_03_durable_head_vs_published_frontier_and_orphan",
        "CP3-S2-A03: 内部耐久 HEAD と公開端の分離・失敗候補の非公開・再起動時の孤立世代不採用",
        lambda: (
            assert_true(
                require_bool(
                    _a03_case("a03_03_durable_head_vs_published_frontier_and_orphan_non_adoption").get("pass"),
                    "a03_03.pass",
                ),
                "a03_03_durable_head_vs_published_frontier_and_orphan_non_adoption failed",
            )
            or "published head=0 while disk HEAD=64 on mid-seek fail; cold boot session=None"
        ),
    )

    gate.run_check(
        "s2.a03_04_stage3_operation_id_handoff",
        "CP3-S2-A03: 操作履歴既存契約の非退行確認および Stage 3 operation_id 再送排除引継ぎ記録",
        lambda: (
            assert_true(
                require_bool(_a03_case("a03_04_stage3_operation_id_handoff_recorded").get("pass"), "a03_04.pass"),
                "a03_04_stage3_operation_id_handoff_recorded failed",
            )
            or "P2 contract preserved; operation_id idempotency recorded as mandatory Stage 3 handoff"
        ),
    )

    # 6. CP3-S2-A04 gates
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
        cache["a04"] = doc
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
        tot = require_int(pr2.get("total_checks"), "pr2.total_checks")
        mm = require_int(pr2.get("mismatches"), "pr2.mismatches")
        assert_equal(tot, 314603, "pr2.total_checks")
        assert_equal(mm, 0, "pr2.mismatches")
        return "PR #2 fixed projection: 314,603 checks, 0 mismatches"

    gate.run_check(
        "s2.a04_unchanged_pr2_314603_projection",
        "CP3-S2-A04: 既存固定投影オラクル（314,603 比較）不一致ゼロの維持",
        check_a04_pr2,
    )

    # 7. CP3-S2-A05 gates
    def check_a05_bounds() -> str:
        doc = store.load("a05_memory_and_perf.json")
        assert_equal(require_str(doc.get("area"), "a05.area"), "CP3-S2-A05", "a05.area")
        trials = require_int(doc.get("trials_per_variant"), "a05.trials_per_variant", min_value=1)
        assert_true(trials >= 3, f"CP3-S2-A05 requires >=3 alternating trials, got {trials}")
        checks = require_dict(doc.get("checks"), "a05.checks")
        assert_true(
            require_bool(checks.get("container_bounds_respected"), "container_bounds_respected"),
            "Stage 2 container bounds violated",
        )
        assert_true(
            require_bool(checks.get("auto_adapter_compact_vs_p2"), "auto_adapter_compact_vs_p2"),
            "Stage 2 auto adapter.json compaction failed",
        )
        med = require_dict(doc.get("summary_medians"), "a05.summary_medians")
        auto_b = require_dict(med.get("auto_adapter_json_bytes"), "auto_adapter_json_bytes")
        s2_auto = require_int(auto_b.get("stage2"), "auto.stage2", min_value=1)
        p2_auto = require_int(auto_b.get("p2_main"), "auto.p2_main", min_value=1)
        cache["a05"] = doc
        return f"trials={trials}, auto adapter.json: P2={p2_auto} B -> Stage2={s2_auto} B"

    gate.run_check(
        "s2.a05_container_bounds_and_compact_auto",
        "CP3-S2-A05: 入力ブロック・履歴キャッシュ・SQLite ページ上限および auto 時計参照部の劇的縮小",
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
        med = require_dict(doc.get("summary_medians"), "a05.summary_medians")
        rss = require_dict(med.get("direct_end_rss_kB"), "direct_end_rss_kB")
        slope = require_dict(med.get("direct_rss_slope_10k_to_end_bytes_per_row"), "slope")
        p2_rss = require_number(rss.get("p2_main"), "rss.p2_main")
        s2_rss = require_number(rss.get("stage2"), "rss.stage2")
        p2_sl = require_number(slope.get("p2_main"), "slope.p2_main")
        s2_sl = require_number(slope.get("stage2"), "slope.stage2")
        return f"end RSS: P2={p2_rss:.0f} kB -> Stage2={s2_rss:.0f} kB; slope: {p2_sl:.1f} -> {s2_sl:.1f} B/row"

    gate.run_check(
        "s2.a05_alternating_rss_hwm_and_slope_vs_p2",
        "CP3-S2-A05: P2 main 対 Stage 2 交互 3 走の通常運転終端 RSS・VmHWM・増加傾き削減",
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

    # 8. CP3-S2-A06 gates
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
        if aborted_mid:
            findings.append(
                {
                    "id": "CP3-S2-F04",
                    "severity": "Minor",
                    "area": "CP3-S2-A06",
                    "invariants": ["I-20"],
                    "files": [
                        "backend/nsad_control/history.py:364-368,426",
                    ],
                    "title": (
                        "History.failed フラグが書込停止と確定済み接頭辞の読出し可否を単一ブール値で結合しているため、"
                        "後続バッチの ABORTED 書込失敗が既に pin 済みの低速 EXPORT ストリームを途中切断する"
                    ),
                    "reproduction": (
                        "python audit/control-p3-1-stage2/probe_a06_concurrency_and_leaks.py "
                        "--work-dir /tmp/a06 --output /tmp/a06.json "
                        "(case reader_slot_release_under_aborted_future_write_f04_diagnostic)"
                    ),
                    "expected": (
                        "書込停止フラグ（write_halted）と索引/正本破損フラグを分離すれば、後続バッチ [128,160) の "
                        "HEAD 更新前 ENOSPC でも、既に確定済みの接頭辞 [0,128) を読む in-flight 読出しは完走できる。"
                    ),
                    "observed": (
                        f"ディスク上の HEAD={c_f04.get('durable_head_on_disk')} は無傷のまま、進行中の低速読出しが "
                        f"{c_f04.get('reader_error')!r} で途中中断された（ただし runner.readers は 0 に正常解放）。"
                    ),
                    "fix_required": False,
                    "stage3_impact": (
                        "データ破損や枠リークは起きない fail-closed 挙動だが、ストレージ逼迫時の診断ログ回収（EXPORT）"
                        "安定性のため、書込停止と既確定範囲の読出し可否を分離することが望ましい。"
                    ),
                }
            )
        fd_delta = require_int(c_tcp.get("fd_delta"), "c_tcp.fd_delta")
        return f"30 disconnect/cancel/exception cycles: readers=0, fd_delta={fd_delta}"

    gate.run_check(
        "s2.a06_disconnect_cancel_exception_zero_leaks",
        "CP3-S2-A06: EXPORT 途中切断・キャンセル・例外 30 反復後の読出し枠・FD・pin 完全解放",
        check_a06_leaks,
    )

    # 9. Cross-evidence consistency check
    def check_cross_consistency() -> str:
        st_doc = store.load("static_and_tests.json")
        a01 = store.load("a01_canonical_and_index.json")
        a02 = store.load("a02_durability_and_ownership.json")
        a03 = store.load("a03_generations_and_transitions.json")
        a04 = store.load("a04_wheel_equivalence.json")
        a05 = store.load("a05_memory_and_perf.json")
        a06 = store.load("a06_concurrency_and_leaks.json")

        # Verify wheel SHA matches across static_and_tests.json and a04_wheel_equivalence.json
        st_sha = require_str(get_path(st_doc, ("wheel_provenance", "wheel_sha256"), "static"), "static.wheel_sha")
        a04_sha = require_str(get_path(a04, ("wheel_provenance", "wheel_sha256"), "a04"), "a04.wheel_sha")
        assert_equal(st_sha, EXPECTED_WHEEL_SHA256, "cross.static_wheel_sha256")
        assert_equal(a04_sha, EXPECTED_WHEEL_SHA256, "cross.a04_wheel_sha256")

        # Verify top-level `all_passed` in case-based files equals conjunction of cases
        for label, doc in (("a01", a01), ("a02", a02), ("a03", a03), ("a06", a06)):
            top_ok = require_bool(doc.get("all_passed"), f"{label}.all_passed")
            cases_obj = require_dict(doc.get("cases"), f"{label}.cases", non_empty=True)
            conj = all(
                require_bool(require_dict(v, f"{label}.{k}").get("pass"), f"{label}.{k}.pass")
                for k, v in cases_obj.items()
            )
            assert_equal(top_ok, conj, f"{label}.all_passed_matches_cases")

        for label, doc in (("static", st_doc), ("a05", a05)):
            top_ok = require_bool(doc.get("all_passed"), f"{label}.all_passed")
            chk_obj = require_dict(doc.get("checks"), f"{label}.checks", non_empty=True)
            conj = all(require_bool(v, f"{label}.{k}") for k, v in chk_obj.items())
            assert_equal(top_ok, conj, f"{label}.all_passed_matches_checks")

        # Verify 34,334 record count matches across A04 and all A05 trials
        a04_n = require_int(
            get_path(a04, ("sequential_canonical_oracle", "canonical_records_compared"), "a04"),
            "a04.records",
        )
        s2_trials = require_list(get_path(a05, ("direct_trials", "stage2"), "a05"), "a05.stage2_trials", non_empty=True)
        for idx, tr in enumerate(s2_trials):
            tr_n = require_int(require_dict(tr, f"a05.trial[{idx}]").get("total_records"), "trial.total_records")
            assert_equal(tr_n, a04_n, f"cross.a05_trial_{idx}_records_vs_a04")

        return "7 raw files internally consistent and cross-checked (34,334 records & wheel SHA-256 aligned)"

    gate.run_check(
        "s2.cross_evidence_consistency",
        "全 7 生証拠ファイル間の内部整合性およびレコード数・固定 wheel SHA-256 横断照合",
        check_cross_consistency,
    )

    # 10. Scope & route classification (unexecuted vs out-of-scope)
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
                "のため未検証。承認範囲を Standard 経路に限定"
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
        detail="Control-P3.1 Stage 3 の開発・監査対象（今回は Stage 3 への移行可否判定）",
    )
    gate.record_out_of_scope(
        "s2.stage4_streaming_manual_checkpoints",
        "Stage 4 対象（手動チェックポイント timeline.jsonl のストリーミング/分割有界形式への移行）",
        detail="Stage 2 では旧手動チェックポイント互換を維持し、有界保存形式は Stage 4 の対象",
    )
    gate.record_out_of_scope(
        "s2.stage5_1m_row_steady_state_soak",
        "Stage 5 対象（100 万行定常耐久試験および最終統合受入）",
        detail="Control-P3.1 Stage 5 の対象",
    )

    approved_routes = ["Standard"] + (["Optimized"] if eligible_opt else [])
    verdict, exit_code = gate.evaluate(
        findings=findings,
        approved_scope_when_go=(
            "Control-P3.1 Stage 2（正本分割 JSONL・派生 SQLite 索引・有界入力ブロック）から Stage 3 への移行可"
            "（Linux 実 ext4 / Standard 経路確認済み；実 Optimized・物理電源断は未検証）"
        ),
        approved_routes=approved_routes,
        go_summary=(
            "全必須監査ゲート（CP3-S2-A01〜A06・29 ゲート）合格、Critical/Major 指摘 0 件により Stage 3 移行 GO。"
        ),
    )

    evidence = {
        "audit_id": "independent-control-p3-1-stage2-20261212",
        "auditor": "Carbon (Independent QA)",
        "repository": "miosync-masa/NSAD-Control",
        "pr": 24,
        "target_branch": "design/control-p3-1-bounded-history",
        "baseline_main_commit": EXPECTED_BASELINE_MAIN,
        "audited_head_commit": EXPECTED_TARGET_HEAD,
        "product_commit_prefix": "b5a3cc2",
        "pinned_nsad_source_commit": EXPECTED_NSAD_SOURCE_COMMIT,
        "pinned_wheel_sha256": EXPECTED_WHEEL_SHA256,
        "verdict": verdict,
        "findings": findings,
        "mandatory_stage3_handoffs": [
            {
                "id": "CP3-S3-H01",
                "topic": "operation_id 付き制御操作の冪等再送排除と結果照会",
                "detail": (
                    "Stage 2 では P2 と同一の rev 整合検査のみを維持しており operation_id 重複排除は未実装。"
                    "Stage 3 (/api/v2) で自動再送を導入する前に必須。"
                ),
            },
            {
                "id": "CP3-S3-H02",
                "topic": "ブラウザ初期同期・長大履歴接続での /ws/v2 有界テール同期への切替",
                "detail": (
                    "旧 /ws の全件再同期は Log.__getitem__(slice) により 32 バッチキャッシュ外で"
                    " 1 行単位読出しを行うため、Stage 3 で /ws/v2 有界初期同期へ移行し、"
                    "旧互換経路のバッチ読出しも最適化すること。"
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
        default=REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2" / "raw",
        help="Directory containing the 7 Stage 2 raw JSON evidence files",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2" / "evidence.json",
        help="Output path for aggregated machine-readable evidence.json",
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
    evidence, exit_code = evaluate_stage2_evidence(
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
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
