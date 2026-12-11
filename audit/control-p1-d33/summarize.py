#!/usr/bin/env python3
"""Collect the raw audit outputs into the machine-readable evidence record.

Usage: python summarize.py RAW_DIR EVIDENCE_JSON
RAW_DIR holds the JSON files listed in README.md (names as written by the probes).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RAW = Path(sys.argv[1])
DEST = Path(sys.argv[2])


def load(name):
    return json.loads((RAW / name).read_text())


def r02_rows(d):
    rows = []
    for r in d["results"]:
        at, nxt, j = r["at_boundary"], r["next_owner"], r["judgement"]
        rows.append({
            "boundary": r["boundary"],
            "owner_disposition": r["then"],
            "disk_catalog_has_id2": r["id2"] in (at["disk"].get("catalog") or []),
            "disk_view_has_id2": r["id2"] in (at["disk"].get("snapshot") or []),
            "contender_state": at["contender"]["storage_state"],
            "contender_lists_id2": r["id2"] in at["contender"]["rest"],
            "contender_restore_save_http": [at["contender"].get("restore_http"), at["contender"].get("save_http")],
            "contender_storage_diff": len(at["contender"].get("storage_diff") or []),
            "save_response_http": (r.get("save_response") or {}).get("status"),
            "next_owner_lists_id2": r["id2"] in nxt["lists"]["rest"],
            "next_owner_restore_id1_id2_save_id3_restore_id3": [nxt["restore_id1_http"], nxt["restore_id2_http"],
                                                               nxt["save_id3_http"], nxt["restore_id3_http"]],
            "checks": j["checks"],
            "pass": j["pass"],
        })
    return rows


def main() -> int:
    ev: dict = {}
    ev["target"] = {
        "repository": "miosync-masa/NSAD-Control",
        "pr": 18, "head": "09fef8e73514dc31617866f88a9310789d600e41",
        "branch": "fix/control-p1-durable-publication",
        "base_pr": 14, "base": "aae0491fd3c5b23b7b3a3d856ed59a705be05d7d",
        "mvp_main": "2f2470f9cd8113cdccaec636a54439d9c13c711f",
        "implementer": "Codex", "auditor": "Claude Code (黒子)",
        "nsad_source": "cc892877e63a3080b7bddf575c0b965f155cbbb3",
        "wheel_sha256": "df8f26b16e25d421eb0c9270fd5994223aa35d79390e595f31a7810f145784a0",
        "wheel_sha256_matches_pin": True,
        "diff_base_to_head_product_files": ["backend/nsad_control/checkpoints.py", "backend/nsad_control/persistence.py",
                                            "backend/nsad_control/runner.py", "backend/nsad_control/session.py"],
        "unchanged_from_mvp_main": ["frontend/", "deploy/", "backend/nsad_control/observer.py", "scenarios",
                                    "scripts/setup.sh", "scripts/build_nsad_wheel.py", "scripts/install_nsad_wheel.py",
                                    "lock and requirement files"],
        "test_lines_removed_base_to_head": 0,
    }
    ev["environment"] = {
        "cpu": "Intel(R) Xeon(R) Processor @ 2.10GHz, 4 vCPU", "kernel": "Linux 6.18.44",
        "python": "3.13.18", "node": "22.23.5 (README pins 22.24.0)", "chromium": "Chrome for Testing 158.0.8127.88",
        "puppeteer": "25.19.0 (audit-only install)",
        "filesystems": {"root": "ext4 on /dev/vda (all probes unless noted)",
                        "loop": "disposable ext4 image, mkfs.ext4 -m 0, 96 MiB then 512 MiB, loop-mounted"},
        "privileges": "root; no device-mapper, so I/O faults are syscall interposition in a real backend process",
        "routes": load("route.json"),
    }
    ev["fixed_probes_unmodified"] = {k: {"all_passed": load(f"{k}-Standard.json")["all_passed"],
                                         "cases": sorted(load(f"{k}-Standard.json")["cases"])}
                                     for k in ("pr15", "pr16", "pr17")}
    r01, r02, r03 = load("r01-Standard.json"), load("r02-Standard.json"), load("r03-Standard.json")
    ev["R01"] = {"root_fs": r01["summary"], "loop_ext4": load("ext4-r01-Standard.json")["summary"],
                 "cases": {k: {kk: vv for kk, vv in v.items() if kk in ("pass", "checks")} for k, v in r01["results"].items()}}
    ev["R02"] = {"root_fs": r02["summary"], "loop_ext4": load("ext4-r02-Standard.json")["summary"],
                 "boundaries": r02_rows(r02)}
    ev["R03"] = {"root_fs": {"pass": r03["pass"], "same_as_real_path": r03["same_as_real_path"], "checks": r03["checks"]},
                 "loop_ext4_512M": {"pass": load("ext4-r03-Standard.json")["pass"],
                                    "same_as_real_path": load("ext4-r03-Standard.json")["same_as_real_path"]},
                 "loop_ext4_96M_full_disk_run": {
                     "same_as_real_path": load("ext4-r03-full96M-Standard.json")["same_as_real_path"],
                     "note": "image ran out of space (environment): the auto checkpoint at 200 failed with real ENOSPC, "
                             "was not published, the seek fell back to epoch_start_full_replay and the records digest "
                             "at 230 equalled the real path. Not counted as a product failure; rerun on 512 MiB passed."}}
    view = load("view-Standard.json")
    ev["view_loss"] = {"V1_view_removed_offline": view["V1_view_removed_offline"]["pass"],
                       "V2_catalog_removed_offline": view["V2_catalog_removed_offline"]["pass"],
                       "V3_view_removed_while_owner_runs": view["V3_view_removed_while_owner_runs"]}
    ev["root_move"] = {name: {mode: {k: r.get(k) for k in ("pass", "configured_path_recreated", "status_after",
                                                          "save_attempt", "new_storage_catalog", "control_tail")}
                              | {"writes_to_configured_path_after_move": len(r["writes_to_configured_path_after_move"])}
                              for mode, r in load(f).items()}
                       for name, f in (("candidate_09fef8e", "rootmove-Standard.json"),
                                       ("base_aae0491", "rootmove-aae0491-Standard.json"))}
    dev_fault, dev_conc = load("dev-fault.json"), load("dev-conc.json")
    ev["developer_claims"] = {
        "fault_injection": {"cases": len(dev_fault["boundary_fault_cases"]),
                            "passed": sum(c["passed"] for c in dev_fault["boundary_fault_cases"]),
                            "backing_filesystem": dev_fault["backing_filesystem"] + " (= ext4 /dev/vda here)",
                            "volatile_power_loss_simulation": dev_fault["volatile_power_loss_simulation"],
                            "real_kernel_tmpfs_enospc": dev_fault["real_kernel_tmpfs_enospc"]},
        "concurrency": {"cases": len(dev_conc["concurrency_cases"]),
                        "passed": sum(c["passed"] for c in dev_conc["concurrency_cases"])},
    }
    cm, cmb = load("crashmodel-Standard.json"), load("crashmodel-aae0491-Standard.json")
    ev["crash_model_audit"] = {
        "candidate": {k: cm[k] for k in ("traced_operations", "milestones", "developer_variants_images",
                                         "developer_key_unique_states", "strict_key_unique_states_same_images",
                                         "dedup_merged_distinct_states", "variants", "pass")},
        "candidate_unhealthy_uncommitted_states": [u for u in cm["unique_states"] if not u["healthy"]],
        "base_aae0491": {k: cmb[k] for k in ("traced_operations", "developer_key_unique_states",
                                             "dedup_merged_distinct_states", "variants", "pass")},
    }
    ext4 = load("ext4-Standard.json")
    ev["real_ext4"] = {"mount": ext4["fs"], "exclusion_takeover": ext4["exclusion_takeover"]["pass"],
                       "enospc": [{k: c[k] for k in ("leave_bytes", "free_after_fill", "seek_forward", "manual_save",
                                                     "backward_seek", "staging_leftovers", "listed_not_acked",
                                                     "restart_missing_acked", "restart_restores", "restart_save", "pass")}
                                  for c in ext4["enospc"]],
                       "scripted_save_during_enospc": load("ext4-scripted-Standard.json")}
    matrix = load("matrix-Standard.json")
    ev["mvp_non_regression"] = {
        "backend_pytest": "128 passed", "frontend_test": "7/7", "frontend_build": "ok", "ruff": "ok", "pip_check": "ok",
        "state_machine": load("state-Standard.json"),
        "numeric_oracle": {
            "route": matrix["route"], "scenarios": len(matrix["scenarios"]),
            "comparisons_per_side": {s: sum(v["candidate"]["checks"].values()) for s, v in matrix["scenarios"].items()},
            "comparisons_total": sum(sum(v["candidate"]["checks"].values()) for v in matrix["scenarios"].values()),
            "mismatches": sum(sum((v[side]["mismatches"] or {}).values()) for v in matrix["scenarios"].values()
                              for side in ("baseline", "candidate")),
            "m02_only_differences": {s: v["m02_only_differences"] for s, v in matrix["scenarios"].items()},
            "stage2_retrospective_rows": len(matrix["stage2"]),
            "baseline": "a102b11 product bytes (PR #2 d271efc checkout)"},
        "chromium": {k: (v if not isinstance(v, (list, dict)) else None) for k, v in load("browser.json").items()
                     if k in ("browser", "route")} | {
            "scenarios": {s: v.get("websocket_matches_rest") for s, v in load("browser.json")["scenarios"].items()},
            "errors": load("browser.json")["errors"], "stage2_rows": len(load("browser.json")["stage2"])},
        "separate_process_restore_pr11": load("pr11-Standard.json")["healthy"],
        "startup_order_pr12": {k: v["revision_state"]["status"] for k, v in load("pr12-Standard.json")["cases"].items()},
        "stop_screen_missing": {"same_storage_tree_after_chromium": load("stop-Standard.json")["same_storage_tree_after_chromium"],
                                "locked_controls": load("stop-Standard.json")["browser"]["locked"]},
        "stop_screen_storage_locked": {k: load("locked-ui-Standard.json")[k] for k in ("pass", "storage_diff_after_browser")}
        | {"browser": load("locked-ui-Standard.json")["stop_cjs_stdout"]},
        "concurrent_publication": {k: {"rest_heads": v["during"]["rest_heads"],
                                       "rest_notifications": v["during"]["rest_notifications"]}
                                   for k, v in load("concurrent-Standard.json")["cases"].items()},
        "real_optimized": "NOT EXECUTED: host CPU is not the eligible AMD EPYC 9V74; NSAD_GATE1_PATH=Optimized falls back to Standard",
    }
    ev["findings"] = [
        {"id": "D33-A01", "severity": "Major", "introduced_by": "pre-existing (reproduced at aae0491)",
         "invariants": ["I-14.2", "I-9", "I-13"],
         "title": "storage root renamed during a long seek: the owner recreates the configured path and keeps writing",
         "evidence": "root_move.*.seek / seek_scripted"},
        {"id": "D33-A02", "severity": "Minor", "introduced_by": "D-33 (record_published_checkpoint reads the view)",
         "invariants": ["I-10 (outside the power-loss model)"],
         "title": "view removed while the owner runs: next save rewrites the durable catalog with only the new id",
         "evidence": "view_loss.V3_view_removed_while_owner_runs"},
        {"id": "D33-A03", "severity": "Observation", "introduced_by": "pre-existing (reproduced at aae0491)",
         "invariants": ["I-15 (fail closed, no committed data)"],
         "title": "partial directory-entry persistence during the very first start leaves an uncommitted storage MISSING",
         "evidence": "crash_model_audit.candidate_unhealthy_uncommitted_states"},
    ]
    ev["prior_findings"] = {
        "PR17_CP1-R01_alias_parent_not_durable": "closed",
        "PR17_CP1-R02_contender_sees_unconfirmed_save": "closed",
        "PR17_CP1-R03_alias_save_not_restorable": "closed",
    }
    ev["unverified"] = ["real Optimized route (no eligible CPU)", "physical power loss / device write cache",
                        "storage stacks other than ext4 (xfs, btrfs, NFS, overlay)", "device-level I/O errors (no dm)"]
    ev["verdict"] = {"overall": "条件付きGO",
                     "A_implementation_quality": "D-33 closes R01-R03; one Minor introduced (A02)",
                     "B_guarantee_range": "single-writer, durable publication, revision uniqueness, fail-closed hold "
                                          "within the model except root replacement during a long operation (A01)",
                     "C_real_environment": "ext4 + SIGKILL + syscall-level faults only; no physical power loss",
                     "condition": "close D33-A01 and re-run probe_rootmove.py 4/4 before Control-P1 is declared complete"}
    DEST.write_text(json.dumps(ev, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
