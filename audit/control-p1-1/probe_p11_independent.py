#!/usr/bin/env python3
"""Independent differential & adversarial audit probe for Control-P1.1 (PR #20).

Usage:
    python probe_p11_independent.py BASELINE_WORKTREE WORK_DIR OUT_JSON

No product code is imported in this driver process.  Every backend instance is
launched as a real OS subprocess via ``audit/control-p1-d33/faultsrv.py`` so
directory-inode ``flock`` leases, ``SIGKILL``, syscall ``EIO``/``ENOSPC``
injections, and cross-version upgrades execute across genuine kernel process
boundaries on the filesystem backing ``WORK_DIR`` (e.g. real ``ext4``).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
D33 = REPO / "audit" / "control-p1-d33"
sys.path.insert(0, str(D33))

from harness import LockHolder, Server, read_ids, tree, tree_diff  # noqa: E402

_ap = argparse.ArgumentParser(description=__doc__)
_ap.add_argument("baseline", type=Path)
_ap.add_argument("work", type=Path)
_ap.add_argument("out", type=Path)
_ap.add_argument("--suite", choices=("all", "A", "B", "C"), default="all")
_ARGS = _ap.parse_args()
BASELINE = _ARGS.baseline.resolve()
WORK = _ARGS.work.resolve()
OUT = _ARGS.out.resolve()
SELECTED_SUITE = _ARGS.suite

MUTATING_POSTS: list[tuple[str, dict]] = [
    ("/api/session/start", {"scenario": "normal"}),
    ("/api/session/play", {"speed": 8.0}),
    ("/api/session/pause", {}),
    ("/api/session/speed", {"speed": 8.0}),
    ("/api/session/seek", {"row": 10}),
    ("/api/session/comm-loss", {"active": True}),
    ("/api/checkpoints", {}),
    ("/api/checkpoints/nonexistent/restore", {}),
    ("/api/system/restart", {}),
]


def fs_type(path: Path) -> str:
    out = subprocess.check_output(["df", "-T", str(path)], text=True).splitlines()
    return out[-1].split()[1] if len(out) >= 2 else "unknown"


def assert_all_mutating_409(srv: Server) -> dict[str, int]:
    codes: dict[str, int] = {}
    for ep, payload in MUTATING_POSTS:
        code, _ = srv.post(ep, payload)
        codes[ep] = code
        assert code == 409, f"expected 409 on {ep}, got {code}"
    return codes


def seed_two_checkpoints(storage: Path, ctl: Path) -> tuple[Server, str, str]:
    srv = Server(storage, ctl)
    code, _ = srv.post("/api/session/start", {"scenario": "normal"})
    assert code == 200
    assert srv.post("/api/session/seek", {"row": 50})[0] == 200
    code, m_a = srv.post("/api/checkpoints", {})
    assert code == 200
    a = m_a["checkpoint_id"]
    assert srv.post("/api/session/seek", {"row": 90})[0] == 200
    code, m_b = srv.post("/api/checkpoints", {})
    assert code == 200
    b = m_b["checkpoint_id"]
    assert read_ids(storage / "state/published-checkpoints.json") == sorted([a, b])
    assert read_ids(storage / "state/checkpoint-list.json") == sorted([a, b])
    return srv, a, b


# ===================================================================== Suite A
def suite_a_d33_a02(base_dir: Path) -> dict:
    results: dict[str, dict] = {}

    # A1: Live view deletion -> restore(A) 200 -> save(C) 200 -> {A, B, C}
    w = base_dir / "a1"
    srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
    try:
        view = w / "st/state/checkpoint-list.json"
        os.unlink(view)
        code_r, body_r = srv.post(f"/api/checkpoints/{a}/restore")
        assert code_r == 200, (code_r, body_r)
        assert srv.post("/api/session/seek", {"row": 120})[0] == 200
        code_c, m_c = srv.post("/api/checkpoints", {})
        assert code_c == 200, (code_c, m_c)
        c = m_c["checkpoint_id"]
        expected = sorted([a, b, c])
        cat_ids = read_ids(w / "st/state/published-checkpoints.json")
        view_ids = read_ids(view)
        ui_ids = srv.lists()["rest"]
        assert cat_ids == expected and view_ids == expected and ui_ids == expected
        assert srv.post(f"/api/checkpoints/{b}/restore")[0] == 200
        results["A1_delete_then_restore_then_save"] = {
            "pass": True,
            "restore_a_status": code_r,
            "save_c_status": code_c,
            "catalog_equals_view_equals_ui": True,
            "count": len(expected),
        }
    finally:
        srv.stop()

    # A2: Live view deletion -> save(C) FIRST (no prior restore) -> {A, B, C} -> all 3 restorable
    w = base_dir / "a2"
    srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
    try:
        view = w / "st/state/checkpoint-list.json"
        os.unlink(view)
        assert srv.post("/api/session/seek", {"row": 130})[0] == 200
        code_c, m_c = srv.post("/api/checkpoints", {})
        assert code_c == 200
        c = m_c["checkpoint_id"]
        expected = sorted([a, b, c])
        assert read_ids(w / "st/state/published-checkpoints.json") == expected
        assert read_ids(view) == expected
        assert srv.lists()["rest"] == expected
        for cid in (a, b, c):
            assert srv.post(f"/api/checkpoints/{cid}/restore")[0] == 200
        results["A2_delete_then_save_first_then_restore_all"] = {"pass": True, "count": 3}
    finally:
        srv.stop()

    # A3: 7 live view corruption variants (both restore-first and save-first paths)
    variants = [
        ("empty_0byte", lambda vp, a, b: vp.write_bytes(b"")),
        ("malformed_json", lambda vp, a, b: vp.write_text("{not-json")),
        ("stale_subset", lambda vp, a, b: vp.write_text(json.dumps({"published": [a]}))),
        ("ghost_extra_id", lambda vp, a, b: vp.write_text(json.dumps({"published": [a, b, "ghost-ckpt-999"]}))),
        ("duplicate_ids", lambda vp, a, b: vp.write_text(json.dumps({"published": [a, a]}))),
        ("path_traversal_id", lambda vp, a, b: vp.write_text(json.dumps({"published": ["../escape"]}))),
        ("broken_symlink", lambda vp, a, b: (vp.unlink(), vp.symlink_to("/nonexistent/target"))),
    ]
    a3_detail: dict[str, dict] = {}
    for vname, corrupt_fn in variants:
        for mode in ("restore_first", "save_first"):
            w = base_dir / f"a3_{vname}_{mode}"
            srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
            try:
                vp = w / "st/state/checkpoint-list.json"
                corrupt_fn(vp, a, b)
                if mode == "restore_first":
                    rc, rb = srv.post(f"/api/checkpoints/{b}/restore")
                    assert rc == 200, (vname, mode, rc, rb)
                    assert not vp.is_symlink() and vp.is_file()
                    assert read_ids(vp) == sorted([a, b])
                    assert srv.post("/api/session/seek", {"row": 125})[0] == 200
                    sc, mc = srv.post("/api/checkpoints", {})
                    assert sc == 200
                    c = mc["checkpoint_id"]
                else:
                    assert srv.post("/api/session/seek", {"row": 125})[0] == 200
                    sc, mc = srv.post("/api/checkpoints", {})
                    assert sc == 200, (vname, mode, sc, mc)
                    c = mc["checkpoint_id"]
                    assert not vp.is_symlink() and vp.is_file()
                    rc, _ = srv.post(f"/api/checkpoints/{a}/restore")
                    assert rc == 200
                expected = sorted([a, b, c])
                assert read_ids(w / "st/state/published-checkpoints.json") == expected
                assert read_ids(vp) == expected
                assert srv.lists()["rest"] == expected
                a3_detail[f"{vname}:{mode}"] = {"pass": True}
            finally:
                srv.stop()
    results["A3_live_view_corruption_matrix_14_cases"] = {
        "pass": True,
        "cases": len(a3_detail),
        "variants": [v[0] for v in variants],
    }

    # A4: Live view deleted right before seek crossing scripted save (row 360)
    w = base_dir / "a4"
    srv = Server(w / "st", w / "ctl")
    try:
        assert srv.post("/api/session/start", {"scenario": "checkpoint_restart"})[0] == 200
        assert srv.post("/api/session/seek", {"row": 100})[0] == 200
        sc, ma = srv.post("/api/checkpoints", {})
        assert sc == 200
        a = ma["checkpoint_id"]
        vp = w / "st/state/checkpoint-list.json"
        vp.unlink()
        assert srv.post("/api/session/seek", {"row": 410})[0] == 200
        cat_ids = read_ids(w / "st/state/published-checkpoints.json")
        view_ids = read_ids(vp)
        ui_ids = srv.lists()["rest"]
        assert len(cat_ids) == 2 and a in cat_ids
        assert cat_ids == view_ids == ui_ids
        s360 = next(x for x in cat_ids if x != a)
        assert srv.post(f"/api/checkpoints/{a}/restore")[0] == 200
        assert srv.post(f"/api/checkpoints/{s360}/restore")[0] == 200
        results["A4_scripted_save_across_seek_with_deleted_view"] = {"pass": True, "ids": len(cat_ids)}
    finally:
        srv.stop()

    # A5: Observation P11-O1 — non-saving seek after external view deletion
    w = base_dir / "a5"
    srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
    try:
        vp = w / "st/state/checkpoint-list.json"
        vp.unlink()
        list_immediately_after_unlink = srv.lists()["rest"]
        assert srv.post("/api/session/seek", {"row": 40})[0] == 200
        list_after_nonsaving_seek = srv.lists()["rest"]
        cat_during_empty_view = read_ids(w / "st/state/published-checkpoints.json")
        rc, _ = srv.post(f"/api/checkpoints/{a}/restore")
        assert rc == 200
        list_after_direct_restore = srv.lists()["rest"]
        assert cat_during_empty_view == sorted([a, b])
        assert list_after_direct_restore == sorted([a, b])
        results["A5_observation_nonsaving_seek_before_repair"] = {
            "pass": True,
            "list_immediately_after_unlink": len(list_immediately_after_unlink),
            "list_after_nonsaving_seek": len(list_after_nonsaving_seek),
            "catalog_intact_count": len(cat_during_empty_view),
            "direct_restore_status": rc,
            "list_after_direct_restore": len(list_after_direct_restore),
        }
    finally:
        srv.stop()

    # A6: Observation P11-O2 — rogue directory replacing state/checkpoint-list.json
    w = base_dir / "a6"
    srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
    try:
        vp = w / "st/state/checkpoint-list.json"
        cat = w / "st/state/published-checkpoints.json"
        cat_before = cat.read_bytes()
        vp.unlink()
        vp.mkdir()
        rc, _ = srv.post(f"/api/checkpoints/{a}/restore")
        assert rc == 503
        assert cat.read_bytes() == cat_before
        assert srv.get("/api/session")[1]["session"]["head"] == 90
    finally:
        srv.stop()
    srv2 = Server(w / "st", w / "ctl2")
    try:
        sys2 = srv2.get("/api/system")[1]["revision_state"]
        assert sys2["healthy"] is False and sys2["status"] == "STORAGE_IO_ERROR"
        assert read_ids(w / "st/state/published-checkpoints.json") == sorted([a, b])
        results["A6_observation_directory_at_view_fails_closed"] = {
            "pass": True,
            "restore_status": rc,
            "reboot_status": sys2["status"],
            "catalog_preserved": True,
        }
    finally:
        srv2.stop()

    # A7: Live catalog deleted or corrupted while view still lists [A, B] -> must refuse 503, never copy view!
    for cname, action in [
        ("deleted_catalog", lambda cp: cp.unlink()),
        ("corrupt_catalog", lambda cp: cp.write_text("{corrupt")),
    ]:
        w = base_dir / f"a7_{cname}"
        srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
        try:
            cp = w / "st/state/published-checkpoints.json"
            vp = w / "st/state/checkpoint-list.json"
            vp_bytes = vp.read_bytes()
            action(cp)
            sc, _ = srv.post("/api/checkpoints", {})
            rc, _ = srv.post(f"/api/checkpoints/{a}/restore")
            assert sc == 503 and rc == 503, (cname, sc, rc)
            assert vp.read_bytes() == vp_bytes
            assert srv.get("/api/session")[1]["session"]["head"] == 90
        finally:
            srv.stop()
    results["A7_live_catalog_loss_or_corruption_refuses_503"] = {"pass": True}

    # A8: EIO & ENOSPC during repair_checkpoint_view -> 503, catalog & session untouched, recovery 200
    for act in ("eio", "enospc"):
        w = base_dir / f"a8_{act}"
        srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
        try:
            cp = w / "st/state/published-checkpoints.json"
            vp = w / "st/state/checkpoint-list.json"
            cat_stat_before = (cp.read_bytes(), cp.stat().st_mtime_ns)
            vp.unlink()
            srv.set_rules([{"name": "view_rep", "op": "replace", "path": "checkpoint-list.json",
                            "phase": "before", "action": act, "count": 1}])
            rc, _ = srv.post(f"/api/checkpoints/{a}/restore")
            assert rc == 503, (act, rc)
            assert (cp.read_bytes(), cp.stat().st_mtime_ns) == cat_stat_before
            assert srv.get("/api/session")[1]["session"]["head"] == 90
            srv.set_rules([])
            rc2, _ = srv.post(f"/api/checkpoints/{a}/restore")
            assert rc2 == 200
            assert srv.get("/api/session")[1]["session"]["head"] == 50
            assert read_ids(vp) == sorted([a, b])
        finally:
            srv.stop()
    results["A8_repair_view_eio_enospc_preserves_catalog_and_session"] = {"pass": True}

    # A9: Faults (EIO, ENOSPC, SIGKILL) AFTER catalog fsync(state/) BEFORE replace(checkpoint-list.json)
    for act in ("eio", "enospc", "sigkill"):
        w = base_dir / f"a9_{act}"
        srv, a, b = seed_two_checkpoints(w / "st", w / "ctl")
        assert srv.post("/api/session/seek", {"row": 115})[0] == 200
        if act in ("eio", "enospc"):
            srv.set_rules([{"name": "view_pub", "op": "replace", "path": "checkpoint-list.json",
                            "phase": "before", "action": act, "count": 1}])
            sc, _ = srv.post("/api/checkpoints", {})
            assert sc == 409, (act, sc)
            sys_s = srv.get("/api/system")[1]["revision_state"]
            assert sys_s["status"] == "PERSISTENCE_INDETERMINATE"
            # While locked owner holds lease, rival STORAGE_LOCKED sees only [a, b] and makes 0 disk diff
            rival_ctl = w / "ctl_rival"
            snap_before_rival = tree(w / "st")
            rival = Server(w / "st", rival_ctl)
            try:
                assert rival.lists()["revision_status"] == "STORAGE_LOCKED"
                assert rival.lists()["rest"] == sorted([a, b])
            finally:
                rival.stop()
            assert tree_diff(snap_before_rival, tree(w / "st")) == []
            srv.stop()
        else:
            srv.set_rules([{"name": "view_pause", "op": "replace", "path": "checkpoint-list.json",
                            "phase": "before", "action": "pause", "count": 1}])
            box = srv.post_async("/api/checkpoints", {})
            srv.wait_reached("view_pause")
            srv.kill()
            box["thread"].join(10)
            assert "status" not in box or box["status"] != 200
        # Next healthy owner recovers {A, B, C} and restores all 3!
        rec = Server(w / "st", w / "ctl_rec")
        try:
            cat_ids = read_ids(w / "st/state/published-checkpoints.json")
            view_ids = read_ids(w / "st/state/checkpoint-list.json")
            ui_ids = rec.lists()["rest"]
            assert len(cat_ids) == 3 and cat_ids == view_ids == ui_ids
            c = next(x for x in cat_ids if x not in (a, b))
            for cid in (a, b, c):
                assert rec.post(f"/api/checkpoints/{cid}/restore")[0] == 200
        finally:
            rec.stop()
    results["A9_post_catalog_pre_view_eio_enospc_sigkill"] = {"pass": True}

    # A10: Cold-boot catalog recovery, authentication, & STORAGE_LOCKED zero-diff
    # (10a) Corrupt catalog on cold boot -> STORAGE_IO_ERROR 409, empty list, file untouched
    w10a = base_dir / "a10a"
    srv, a, b = seed_two_checkpoints(w10a / "st", w10a / "ctl")
    srv.stop()
    cp = w10a / "st/state/published-checkpoints.json"
    cp.write_bytes(b"{corrupt-catalog-bytes")
    s_bad = Server(w10a / "st", w10a / "ctl2")
    try:
        st_bad = s_bad.get("/api/system")[1]["revision_state"]
        assert st_bad["healthy"] is False and st_bad["status"] == "STORAGE_IO_ERROR"
        assert s_bad.lists()["rest"] == []
        assert cp.read_bytes() == b"{corrupt-catalog-bytes"
        assert assert_all_mutating_409(s_bad)
    finally:
        s_bad.stop()

    # (10b) Missing catalog + valid seal + genuine A + forged unsealed checkpoint -> adopts ONLY A, rejects FORGED
    w10b = base_dir / "a10b"
    srv, a, b = seed_two_checkpoints(w10b / "st", w10b / "ctl")
    srv.stop()
    forged_id = "forged-unsealed-ckpt"
    forged_dir = w10b / "st/checkpoints" / forged_id
    shutil.copytree(w10b / "st/checkpoints" / b, forged_dir)
    shutil.rmtree(w10b / "st/checkpoints" / b)
    # Rewrite checkpoint_id in forged manifest without valid HMAC seal
    mf = json.loads((forged_dir / "manifest.json").read_text())
    mf["checkpoint_id"] = forged_id
    (forged_dir / "manifest.json").write_text(json.dumps(mf))
    (w10b / "st/state/published-checkpoints.json").unlink()
    (w10b / "st/state/checkpoint-list.json").unlink()
    s_rec = Server(w10b / "st", w10b / "ctl2")
    try:
        assert s_rec.lists()["revision_healthy"] is True
        assert s_rec.lists()["rest"] == [a]
        assert read_ids(w10b / "st/state/published-checkpoints.json") == [a]
        assert s_rec.post(f"/api/checkpoints/{a}/restore")[0] == 200
        assert s_rec.post(f"/api/checkpoints/{forged_id}/restore")[0] == 400
    finally:
        s_rec.stop()

    # (10c) Missing catalog + missing seal key + checkpoint dir present -> STORAGE_IO_ERROR 409
    w10c = base_dir / "a10c"
    srv, a, b = seed_two_checkpoints(w10c / "st", w10c / "ctl")
    srv.stop()
    (w10c / "st/state/published-checkpoints.json").unlink()
    (w10c / "st/state/checkpoint-list.json").unlink()
    (w10c / "st/state/checkpoint-seal.key").unlink()
    s_nokey = Server(w10c / "st", w10c / "ctl2")
    try:
        st_nk = s_nokey.get("/api/system")[1]["revision_state"]
        assert st_nk["healthy"] is False and st_nk["status"] == "STORAGE_IO_ERROR"
        assert s_nokey.lists()["rest"] == []
    finally:
        s_nokey.stop()

    # (10d) Non-owning STORAGE_LOCKED when view is missing while catalog has [A, B] -> sees [], zero disk diff
    w10d = base_dir / "a10d"
    srv, a, b = seed_two_checkpoints(w10d / "st", w10d / "ctl")
    srv.stop()
    (w10d / "st/state/checkpoint-list.json").unlink()
    lh = LockHolder(w10d / "st")
    try:
        before_locked = tree(w10d / "st")
        s_locked = Server(w10d / "st", w10d / "ctl2")
        try:
            assert s_locked.lists()["revision_status"] == "STORAGE_LOCKED"
            assert s_locked.lists()["rest"] == []
            assert_all_mutating_409(s_locked)
        finally:
            s_locked.stop()
        assert tree_diff(before_locked, tree(w10d / "st")) == []
    finally:
        lh.close()

    results["A10_cold_boot_catalog_authentication_and_locked_zero_diff"] = {"pass": True}
    return results


# ===================================================================== Suite B
def suite_b_d33_a03(base_dir: Path) -> dict:
    results: dict[str, dict] = {}

    # B1: Syscall faults (EIO, ENOSPC, SIGKILL) across all 3 bootstrap stages
    b1_cases: dict[str, dict] = {}
    stage_specs = [
        ("pre_pending_replace", {"name": "s1", "op": "replace", "path": ".revision-initialized",
                                 "phase": "before", "skip": 0}, "aborted_503", "FRESH", 0),
        ("post_pending_dir_fsync", {"name": "s2", "op": "fsync", "phase": "before", "skip": 0,
                                    "after": "replace:.revision-initialized"}, "aborted_503", "INITIALIZING", 0),
        ("pre_rev_replace", {"name": "s3", "op": "replace", "path": "revision.json",
                             "phase": "before", "skip": 0}, "aborted_503", "INITIALIZING", 0),
        ("post_rev_dir_fsync", {"name": "s4", "op": "fsync", "phase": "before", "skip": 0,
                                "after": "replace:revision.json"}, "indeterminate_409", "INITIALIZING", 0),
        ("post_rev_pre_complete_replace", {"name": "s5", "op": "replace", "path": ".revision-initialized",
                                           "phase": "before", "skip": 1}, "indeterminate_409", "INITIALIZING", 0),
        ("post_complete_final_dir_fsync", {"name": "s6", "op": "fsync", "phase": "before", "skip": 1,
                                           "after": "replace:revision.json"}, "indeterminate_409", "HEALTHY", 1),
    ]
    for sname, base_rule, expected_mode, reboot_status, reboot_next_rev in stage_specs:
        # Sub-case 1: EIO / ENOSPC across all 6 bootstrap boundaries
        for act in ("eio", "enospc"):
            w = base_dir / f"b1_{sname}_{act}"
            st = w / "st"
            rule = dict(base_rule, action=act, count=1, armed_at=0)
            srv = Server(st, w / "ctl")
            try:
                if rule["op"] == "fsync":
                    rule["path"] = str((st / "state").resolve())
                srv.set_rules([rule])
                code, body = srv.post("/api/session/start", {"scenario": "normal"})
                if expected_mode == "aborted_503":
                    assert code == 503, (sname, act, code, body)
                    srv.set_rules([])
                    code2, body2 = srv.post("/api/session/start", {"scenario": "normal"})
                    assert code2 == 200 and body2["session"]["rev"] == 0, (sname, act, code2, body2)
                    assert (st / "state/.revision-initialized").read_bytes() == b"initialized\n"
                else:
                    assert code == 409, (sname, act, code, body)
                    sys_s = srv.get("/api/system")[1]["revision_state"]
                    assert sys_s["status"] == "PERSISTENCE_INDETERMINATE"
            finally:
                srv.stop()
            if expected_mode == "indeterminate_409":
                rec = Server(st, w / "ctl_rec")
                try:
                    rs = rec.get("/api/system")[1]["revision_state"]
                    assert rs["healthy"] is True and rs["status"] == reboot_status, (sname, act, rs)
                    assert rs["last_rev"] == (None if reboot_status == "INITIALIZING" else 0)
                    c_rec, b_rec = rec.post("/api/session/start", {"scenario": "normal"})
                    assert c_rec == 200 and b_rec["session"]["rev"] == reboot_next_rev
                    assert (st / "state/.revision-initialized").read_bytes() == b"initialized\n"
                finally:
                    rec.stop()
            b1_cases[f"{sname}:{act}"] = {"pass": True}

        # Sub-case 2: SIGKILL at pause boundary -> cold boot recovery
        if reboot_status is not None:
            sigkill_boot_status, sigkill_next_rev = reboot_status, reboot_next_rev
            w = base_dir / f"b1_{sname}_sigkill"
            st = w / "st"
            srv = Server(st, w / "ctl")
            rule = dict(base_rule, action="pause", count=1, armed_at=0)
            if rule["op"] == "fsync":
                rule["path"] = str((st / "state").resolve())
            srv.set_rules([rule])
            box = srv.post_async("/api/session/start", {"scenario": "normal"})
            srv.wait_reached(rule["name"])
            # For pre_rev_replace, verify a .revision-*.tmp exists on disk when killed!
            if sname == "pre_rev_replace":
                tmps = list((st / "state").glob(".revision-*.tmp"))
                assert len(tmps) == 1, f"expected active .revision-*.tmp, got {tmps}"
            srv.kill()
            box["thread"].join(10)
            assert "status" not in box or box["status"] != 200
            rec = Server(st, w / "ctl_rec")
            try:
                rs = rec.get("/api/system")[1]["revision_state"]
                assert rs["healthy"] is True, (sname, rs)
                assert rs["status"] == sigkill_boot_status, (sname, rs, sigkill_boot_status)
                if sigkill_boot_status in ("FRESH", "INITIALIZING"):
                    assert rs["last_rev"] is None
                else:
                    assert rs["last_rev"] == 0
                c_rec, b_rec = rec.post("/api/session/start", {"scenario": "normal"})
                assert c_rec == 200 and b_rec["session"]["rev"] == sigkill_next_rev, (sname, b_rec)
                assert (st / "state/.revision-initialized").read_bytes() == b"initialized\n"
                assert list((st / "state").glob(".*revision*.tmp")) == []
                b1_cases[f"{sname}:sigkill"] = {
                    "pass": True,
                    "boot_status": rs["status"],
                    "issued_rev": b_rec["session"]["rev"],
                }
            finally:
                rec.stop()
    results["B1_bootstrap_3stage_eio_enospc_sigkill_sweep"] = {"pass": True, "cases": len(b1_cases)}

    # B2: Provisional floor monotonicity (provisional revision.json has last_rev=5 with pending marker)
    w = base_dir / "b2"
    st = w / "st"
    (st / "state").mkdir(parents=True)
    (st / "state/.revision-initialized").write_bytes(b"initializing-control-p1.1\n")
    (st / "state/revision.json").write_text(json.dumps({"last_rev": 5}))
    srv = Server(st, w / "ctl")
    try:
        rs = srv.get("/api/system")[1]["revision_state"]
        assert rs["healthy"] is True and rs["status"] == "INITIALIZING" and rs["last_rev"] is None
        code, body = srv.post("/api/session/start", {"scenario": "normal"})
        assert code == 200 and body["session"]["rev"] == 5, body
        assert (st / "state/.revision-initialized").read_bytes() == b"initialized\n"
        results["B2_provisional_floor_monotonicity_min_rev_5"] = {"pass": True, "issued_rev": 5}
    finally:
        srv.stop()

    # B3: 5 legacy ambiguous crash images (snap 41..45) + half-torn P1.1 marker + symlink marker -> fail-closed & 0 diff
    ambiguous_images = [
        ("legacy_complete_marker_no_rev", lambda sd: (sd / ".revision-initialized").write_bytes(b"initialized\n")),
        ("legacy_empty_0byte_marker", lambda sd: (sd / ".revision-initialized").write_bytes(b"")),
        ("legacy_halftorn_marker", lambda sd: (sd / ".revision-initialized").write_bytes(b"initia")),
        ("legacy_rev_tmp_json_no_marker", lambda sd: (sd / ".revision-999-abc.tmp").write_text('{"last_rev": 0}')),
        ("legacy_rev_tmp_empty_no_marker", lambda sd: (sd / ".revision-999-abc.tmp").write_bytes(b"")),
        ("p11_halftorn_pending_marker",
         lambda sd: (sd / ".revision-initialized").write_bytes(b"initializing-control-")),
        ("symlink_pending_marker", lambda sd: (
            (sd.parent / "outside.txt").write_bytes(b"initializing-control-p1.1\n"),
            (sd / ".revision-initialized").symlink_to(sd.parent / "outside.txt"),
        )),
    ]
    for iname, builder in ambiguous_images:
        w = base_dir / f"b3_{iname}"
        st = w / "st"
        (st / "state").mkdir(parents=True)
        builder(st / "state")
        before = tree(st)
        srv = Server(st, w / "ctl")
        try:
            rs = srv.get("/api/system")[1]["revision_state"]
            assert rs["healthy"] is False and rs["status"] == "MISSING", (iname, rs)
            assert_all_mutating_409(srv)
        finally:
            srv.stop()
        assert tree_diff(before, tree(st)) == [], f"non-zero disk diff on {iname}"
    results["B3_ambiguous_legacy_and_torn_markers_fail_closed_zero_diff"] = {
        "pass": True,
        "cases": len(ambiguous_images),
    }

    # B4: Post-completion revision.json deletion with ZERO checkpoints saved -> MISSING 409, zero disk diff
    w = base_dir / "b4"
    st = w / "st"
    srv = Server(st, w / "ctl")
    try:
        assert srv.post("/api/session/start", {"scenario": "normal"})[0] == 200
        assert srv.post("/api/session/seek", {"row": 60})[0] == 200
        c_rw, b_rw = srv.post("/api/session/seek", {"row": 20})
        assert c_rw == 200 and b_rw["session"]["rev"] == 1
        assert srv.lists()["rest"] == []
    finally:
        srv.stop()
    (st / "state/revision.json").unlink()
    before = tree(st)
    srv2 = Server(st, w / "ctl2")
    try:
        rs = srv2.get("/api/system")[1]["revision_state"]
        assert rs["healthy"] is False and rs["status"] == "MISSING"
        assert_all_mutating_409(srv2)
    finally:
        srv2.stop()
    assert tree_diff(before, tree(st)) == []
    results["B4_post_complete_missing_rev_zero_checkpoints_stops_missing"] = {"pass": True}

    # B5: Contradictory _BOOTSTRAP_PENDING marker planted alongside 5 kinds of prior history -> CORRUPTED 409, 0 diff
    contradictions = [
        ("catalog_history", lambda st: (st / "state/published-checkpoints.json").write_text('{"published": ["c1"]}\n')),
        ("view_history", lambda st: (st / "state/checkpoint-list.json").write_text('{"published": ["c1"]}\n')),
        ("checkpoint_dir", lambda st: (st / "checkpoints/c1").mkdir(parents=True)),
        ("auto_checkpoint_dir", lambda st: (st / "sessions/s1/auto/00000200").mkdir(parents=True)),
        ("auto_prev_backup_dir", lambda st: (st / "sessions/s1/auto/.00000200.prev-abcdef123456").mkdir(parents=True)),
    ]
    for cname, plant in contradictions:
        w = base_dir / f"b5_{cname}"
        st = w / "st"
        (st / "state").mkdir(parents=True)
        (st / "state/.revision-initialized").write_bytes(b"initializing-control-p1.1\n")
        plant(st)
        before = tree(st)
        srv = Server(st, w / "ctl")
        try:
            rs = srv.get("/api/system")[1]["revision_state"]
            assert rs["healthy"] is False and rs["status"] == "CORRUPTED", (cname, rs)
            assert_all_mutating_409(srv)
        finally:
            srv.stop()
        assert tree_diff(before, tree(st)) == [], f"non-zero diff on {cname}"
    results["B5_contradictory_pending_with_prior_history_stops_corrupted"] = {
        "pass": True,
        "cases": len(contradictions),
    }
    return results


# ===================================================================== Suite C
async def _ws_check_resync(port: int, old_session_id: str, old_rev: int) -> dict:
    import websockets

    uri = f"ws://127.0.0.1:{port}/ws?session={old_session_id}&rev={old_rev}&cursor=500&control=5"
    seen: list[dict] = []
    async with websockets.connect(uri) as ws:
        for _ in range(6):
            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            seen.append(msg)
            if msg.get("type") == "records":
                break
    types = [m.get("type") for m in seen]
    reset_or_session = next(m for m in seen if m.get("type") in ("session", "reset"))
    rec_msg = next(m for m in seen if m.get("type") == "records")
    return {
        "types": types,
        "sync_event": reset_or_session["type"],
        "keep_until": reset_or_session.get("keep_until", 0),
        "control_keep_until": reset_or_session.get("control_keep_until", 0),
        "records_start": rec_msg["start"],
    }


def suite_c_cross_version_upgrade(base_dir: Path) -> dict:
    w = base_dir / "c_upgrade"
    st = w / "st"
    old_env = {"PYTHONPATH": str(BASELINE / "backend")}
    old_srv = Server(st, w / "ctl_old", cwd=BASELINE, env=old_env)
    try:
        c0, b0 = old_srv.post("/api/session/start", {"scenario": "checkpoint_restart"})
        assert c0 == 200
        old_sid = b0["session"]["session_id"]
        old_rev = b0["session"]["rev"]
        assert old_rev == 0
        assert old_srv.post("/api/session/seek", {"row": 700})[0] == 200
        cm, mm = old_srv.post("/api/checkpoints", {})
        assert cm == 200
        manual_700 = mm["checkpoint_id"]
        listed_old = old_srv.lists()["rest"]
        assert len(listed_old) == 2 and manual_700 in listed_old
        scripted_360 = next(x for x in listed_old if x != manual_700)
    finally:
        old_srv.stop()

    seal_sha_before = hashlib.sha256((st / "state/checkpoint-seal.key").read_bytes()).hexdigest()
    ckpt_tree_before = tree(st / "checkpoints")

    new_srv = Server(st, w / "ctl_new")
    try:
        rs = new_srv.get("/api/system")[1]["revision_state"]
        assert rs["healthy"] is True and rs["status"] == "HEALTHY" and rs["last_rev"] == 0
        assert new_srv.lists()["rest"] == sorted([manual_700, scripted_360])

        # Restore scripted_360 created by 6bd3a3f -> issues rev 1
        cr1, br1 = new_srv.post(f"/api/checkpoints/{scripted_360}/restore")
        assert cr1 == 200 and br1["session"]["rev"] == 1 and br1["session"]["head"] == 360

        # Stale rev 0 operation must be rejected with 409, and WS client at old cursor=500 must resync from 0
        stale_code, _ = new_srv.post("/api/session/speed", {"speed": 8.0, "session_id": old_sid, "rev": 0})
        assert stale_code == 409
        ws_res = asyncio.run(_ws_check_resync(new_srv.port, br1["session"]["session_id"], 0))
        assert ws_res["keep_until"] == 0 and ws_res["records_start"] == 0, ws_res

        # Restore manual_700 created by 6bd3a3f -> issues rev 2
        cr2, br2 = new_srv.post(f"/api/checkpoints/{manual_700}/restore")
        assert cr2 == 200 and br2["session"]["rev"] == 2 and br2["session"]["head"] == 700

        # Pre-existing checkpoint files & seal key bytes must have ZERO modification before saving new checkpoint
        assert hashlib.sha256((st / "state/checkpoint-seal.key").read_bytes()).hexdigest() == seal_sha_before
        assert tree_diff(ckpt_tree_before, tree(st / "checkpoints")) == []

        # Advance to 720 and save new checkpoint under de811a4 -> catalog & view hold all 3
        assert new_srv.post("/api/session/seek", {"row": 720})[0] == 200
        cn, mn = new_srv.post("/api/checkpoints", {})
        assert cn == 200
        manual_720 = mn["checkpoint_id"]
        expected = sorted([manual_700, scripted_360, manual_720])
        assert read_ids(st / "state/published-checkpoints.json") == expected
        assert read_ids(st / "state/checkpoint-list.json") == expected
        assert new_srv.lists()["rest"] == expected
    finally:
        new_srv.stop()

    return {
        "pass": True,
        "baseline_commit": "6bd3a3f52739d72f617eeafafa5f40465130935c",
        "restored_scripted_360_rev": 1,
        "restored_manual_700_rev": 2,
        "stale_rev0_rejected_409": True,
        "ws_resync_from_zero": ws_res,
        "seal_and_old_checkpoints_zero_diff": True,
        "new_save_appended_total": 3,
    }


def main() -> int:
    t0 = time.monotonic()
    WORK.mkdir(parents=True, exist_ok=True)
    fstype = fs_type(WORK)
    existing: dict = {}
    if SELECTED_SUITE != "all" and OUT.is_file():
        existing = json.loads(OUT.read_text(encoding="utf-8"))
    suite_a = dict(existing.get("suite_a_d33_a02", {}))
    suite_b = dict(existing.get("suite_b_d33_a03", {}))
    suite_c = dict(existing.get("suite_c_cross_version_6bd3a3f_to_de811a4", {}))
    prev_sec = float(existing.get("seconds", 0.0)) if SELECTED_SUITE != "all" else 0.0

    if SELECTED_SUITE in ("all", "A"):
        shutil.rmtree(WORK / "suite_a", ignore_errors=True)
        suite_a = suite_a_d33_a02(WORK / "suite_a")
        print(f"[Suite A] passed ({len(suite_a)} groups)", flush=True)
    if SELECTED_SUITE in ("all", "B"):
        shutil.rmtree(WORK / "suite_b", ignore_errors=True)
        suite_b = suite_b_d33_a03(WORK / "suite_b")
        print(f"[Suite B] passed ({len(suite_b)} groups)", flush=True)
    if SELECTED_SUITE in ("all", "C"):
        shutil.rmtree(WORK / "suite_c", ignore_errors=True)
        suite_c = suite_c_cross_version_upgrade(WORK / "suite_c")
        print("[Suite C] passed", flush=True)

    all_groups = list(suite_a.values()) + list(suite_b.values()) + ([suite_c] if suite_c else [])
    payload = {
        "probe": "audit/control-p1-1/probe_p11_independent.py",
        "filesystem_type": fstype,
        "baseline_worktree": str(BASELINE),
        "suite_a_d33_a02": suite_a,
        "suite_b_d33_a03": suite_b,
        "suite_c_cross_version_6bd3a3f_to_de811a4": suite_c,
        "seconds": round(prev_sec + (time.monotonic() - t0), 2),
        "pass": bool(all_groups) and all(v.get("pass") is True for v in all_groups),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({
        "suite": SELECTED_SUITE,
        "filesystem_type": fstype,
        "suite_a_groups": len(suite_a),
        "suite_b_groups": len(suite_b),
        "suite_c_pass": suite_c.get("pass"),
        "seconds": payload["seconds"],
        "pass": payload["pass"],
    }, ensure_ascii=False), flush=True)
    return 0 if payload["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
