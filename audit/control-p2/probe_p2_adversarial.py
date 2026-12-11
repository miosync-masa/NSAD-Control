#!/usr/bin/env python3
"""Independent QA-F1, QA-F2, and QA-F4 adversarial deployment & persistence probe.

Runs on real ext4 (and real kernel tmpfs ENOSPC via unprivileged mount namespace
`unshare -Ur -m`) without modifying any product file.
"""
from __future__ import annotations

import argparse
import csv
import errno
import hashlib
import json
import os
import pickle
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from nsad_control import replay, synthetic  # noqa: E402
from nsad_control.checkpoints import CheckpointRejected  # noqa: E402
from nsad_control.session import RevisionCounter, Session, list_checkpoints  # noqa: E402


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def tree_snapshot(root: Path) -> dict[str, str]:
    snap: dict[str, str] = {}
    if not root.exists():
        return snap
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        st = p.lstat()
        if os.path.islink(p):
            snap[rel] = f"symlink->{os.readlink(p)}"
        elif p.is_dir():
            snap[rel] = "dir"
        elif p.is_file():
            snap[rel] = f"file:{st.st_size}:{sha256_bytes(p.read_bytes())}"
    return snap


def make_fixture_spec_and_csv(
    directory: Path,
    deploy_id: str = "replay-adv",
    tagged: bool = True,
    extra_rows: int = 24,
) -> tuple[Path, Path, dict[str, Any]]:
    directory.mkdir(parents=True, exist_ok=True)
    trace = synthetic.reference_trace()
    ref_rows = len(trace)
    csv_path = directory / f"{deploy_id}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        header = ["source_id", "timestamp", *synthetic.FEATURE_NAMES, "quality"]
        if tagged:
            header.extend(["tag", "tag_available_at"])
        writer.writerow(header)
        for i in range(ref_rows + extra_rows):
            idx = i % ref_rows
            ts = i if i < ref_rows + 10 else i + 6
            vals: list[Any] = list(trace.values[idx])
            qual: dict[str, str] = {}
            if i == ref_rows + 4:
                vals[1] = ""
                qual[synthetic.FEATURE_NAMES[1]] = "out_of_range"
            writer.writerow(
                [
                    f"src/{i}",
                    ts,
                    *vals,
                    json.dumps(qual),
                    *([trace.tags[idx], ts] if tagged else []),
                ]
            )
    spec_obj: dict[str, Any] = {
        "id": deploy_id,
        "schema": replay.SCHEMA,
        "reference_policy": "LONGEST_CONTIGUOUS",
        "equipment_id": "eq-alpha",
        "stream_id": f"stream/{deploy_id}",
        "time_origin": "seconds from trace start",
        "dataset": "Adversarial QA Fixture",
        "data_origin": "real",
        "origin": "local adversarial harness",
        "version": "1",
        "reference": [0, ref_rows],
        "evaluation": [ref_rows, ref_rows + extra_rows + 10],
        "tag_source": "C5_phase_x_batch_tier" if tagged else None,
        "sampling_interval": 1,
        "rate_time_unit": 3600,
        "quality_column": True,
        "features": [
            {
                "name": k,
                "unit": synthetic.FEATURE_UNITS[k],
                "engine_unit": synthetic.ENGINE_FEATURE_UNITS[k],
                "kind": synthetic.FEATURE_KINDS[k],
            }
            for k in synthetic.FEATURE_NAMES
        ],
        "csv_sha256": sha256_bytes(csv_path.read_bytes()),
    }
    spec_path = directory / f"{deploy_id}.json"
    spec_path.write_text(json.dumps(spec_obj), encoding="utf-8")
    return spec_path, csv_path, spec_obj


def make_pickle_bomb_bytes(marker_file: Path) -> bytes:
    """Create a pickle payload that writes `marker_file` if ever unpickled."""
    class _Exploit:
        def __reduce__(self):
            return (Path(marker_file).write_text, ("UNPICKLED_BEFORE_HASH_CHECK",))

    return pickle.dumps(_Exploit())


def run_f1_identity_rejections(work_root: Path) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    f1_dir = work_root / "f1"
    cat_dir = f1_dir / "catalog"
    stg_dir = f1_dir / "storage"
    src_dir = f1_dir / "src"
    cat_dir.mkdir(parents=True, exist_ok=True)

    spec_a, csv_a, meta_a = make_fixture_spec_and_csv(src_dir, "replay-alpha")
    spec_b, csv_b, meta_b = make_fixture_spec_and_csv(src_dir, "replay-beta", extra_rows=28)
    replay.prepare(spec_a, csv_a, cat_dir)
    replay.prepare(spec_b, csv_b, cat_dir)

    old_env = os.environ.get("NSAD_CONTROL_REPLAY_CATALOG")
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat_dir)
    try:
        # Establish baseline active session + committed checkpoint + durable ledger on storage
        from nsad_control.checkpoints import ensure_seal_key, reconcile_storage_durability
        from nsad_control.persistence import StorageLease, write_scope

        lease = StorageLease.acquire_owner(stg_dir, create_if_missing=True)
        assert lease.owned
        revs = RevisionCounter(stg_dir)
        assert revs.healthy
        with write_scope(stg_dir, lease=lease):
            revs.cleanup_temporaries()
            reconcile_storage_durability(stg_dir)
            ensure_seal_key(stg_dir)
            sess = Session.start("replay-alpha", stg_dir)
            sess.bind_revisions(revs)
            sess.advance(8)
            ckpt_meta = sess.save_checkpoint()
        ckpt_id = ckpt_meta["checkpoint_id"]
        baseline_storage_snap = tree_snapshot(stg_dir)
        baseline_ckpts = list_checkpoints(stg_dir)
        baseline_head = sess.next_row

        def assert_storage_and_session_unmodified(label: str) -> None:
            assert sess.next_row == baseline_head, f"{label}: active session head mutated!"
            assert list_checkpoints(stg_dir) == baseline_ckpts, f"{label}: checkpoint view mutated!"
            assert tree_snapshot(stg_dir) == baseline_storage_snap, f"{label}: storage mutated!"

        pkg_a = cat_dir / "replay-alpha"
        orig_pkg_backup = f1_dir / "replay-alpha-backup"
        shutil.copytree(pkg_a, orig_pkg_backup)

        def restore_pkg_a() -> None:
            shutil.rmtree(pkg_a, ignore_errors=True)
            shutil.copytree(orig_pkg_backup, pkg_a)

        # F1-01: Raw archive byte tamper rejected by alibaba_v2018.py verify
        fake_arch_dir = f1_dir / "fake_archives"
        fake_arch_dir.mkdir(parents=True, exist_ok=True)
        (fake_arch_dir / "machine_meta.tar.gz").write_bytes(b"corrupted-archive-bytes")
        p_arch = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/alibaba_v2018.py"), str(fake_arch_dir), "verify", "machine_meta"],
            capture_output=True,
            text=True,
        )
        results.append(
            {
                "id": "F1-01",
                "case": "raw_archive_sha256_or_size_mismatch",
                "passed": p_arch.returncode != 0 and "SHA-256" in p_arch.stderr,
                "detail": p_arch.stderr.strip().splitlines()[-1] if p_arch.stderr else "",
            }
        )

        # F1-02: Converted CSV tampered pre-prepare AND post-prepare (with pickle-bomb non-execution check!)
        bad_csv = f1_dir / "tampered.csv"
        bad_csv.write_bytes(csv_a.read_bytes() + b"\n")
        pre_rejected = False
        try:
            replay.prepare(spec_a, bad_csv, cat_dir)
        except ValueError as exc:
            pre_rejected = "CSV SHA-256" in str(exc)

        bomb_marker = f1_dir / "bomb_f1_02.txt"
        # Tamper deployed samples.csv AND plant pickle bomb in core.ref to verify CSV hash fails BEFORE unpickle!
        (pkg_a / "samples.csv").write_bytes(b"tampered")
        (pkg_a / "core.ref").write_bytes(make_pickle_bomb_bytes(bomb_marker))
        post_start_rej = post_restore_rej = False
        try:
            Session.start("replay-alpha", stg_dir)
        except ValueError as exc:
            post_start_rej = "CSV hash" in str(exc)
        try:
            with write_scope(stg_dir, lease=lease):
                Session.restore(ckpt_id, stg_dir)
        except (ValueError, CheckpointRejected):
            post_restore_rej = True
        assert not bomb_marker.exists(), "Pickle bomb executed before CSV hash verification!"
        assert_storage_and_session_unmodified("F1-02")
        restore_pkg_a()
        results.append(
            {
                "id": "F1-02",
                "case": "converted_csv_tamper_pre_and_post_install_and_pre_unpickle_gate",
                "passed": pre_rejected and post_start_rej and post_restore_rej and not bomb_marker.exists(),
            }
        )

        # Helper to test manifest field mutations (both un-receipted tamper
        # AND re-receipted conflict against checkpoint).
        def test_manifest_mutation(probe_id: str, case_name: str, mutator) -> None:
            restore_pkg_a()
            m_obj = json.loads((pkg_a / "manifest.json").read_bytes())
            mutator(m_obj)
            raw_m = replay.encoded(m_obj)
            # (a) Un-receipted modification -> READY mismatch rejects start & restore
            (pkg_a / "manifest.json").write_bytes(raw_m)
            unreceipted_start_rej = unreceipted_restore_rej = False
            try:
                Session.start("replay-alpha", stg_dir)
            except ValueError:
                unreceipted_start_rej = True
            try:
                with write_scope(stg_dir, lease=lease):
                    Session.restore(ckpt_id, stg_dir)
            except (ValueError, CheckpointRejected):
                unreceipted_restore_rej = True

            # (b) Even if operator re-wrote READY to match mutated manifest, existing checkpoint restore MUST reject!
            (pkg_a / "READY").write_text(replay.digest(raw_m), encoding="utf-8")
            rereceipted_restore_rej = False
            try:
                with write_scope(stg_dir, lease=lease):
                    Session.restore(ckpt_id, stg_dir)
            except (ValueError, CheckpointRejected, KeyError):
                rereceipted_restore_rej = True
            assert_storage_and_session_unmodified(probe_id)
            restore_pkg_a()
            results.append(
                {
                    "id": probe_id,
                    "case": case_name,
                    "passed": unreceipted_start_rej and unreceipted_restore_rej and rereceipted_restore_rej,
                }
            )

        # F1-03: equipment_id / stream_id change
        test_manifest_mutation(
            "F1-03",
            "equipment_id_and_stream_id_change_rejected",
            lambda m: m["spec"].update(equipment_id="eq-other", stream_id="stream/other"),
        )

        # F1-04: feature order & unit change
        def mutate_features(m: dict[str, Any]) -> None:
            m["spec"]["features"] = list(reversed(m["spec"]["features"]))
            m["spec"]["features"][0]["unit"] = "kPa"

        test_manifest_mutation("F1-04", "feature_order_and_unit_change_rejected", mutate_features)

        # F1-05: tag_source / tag rule change + future tag_available_at rejection
        test_manifest_mutation(
            "F1-05a",
            "tag_source_or_rule_change_rejected",
            lambda m: m["spec"].update(tag_source="C2_batch_plan_tier"),
        )
        future_tag_rej = False
        try:
            dep_tmp = replay.deployment_for(meta_a)
            bad_lines = csv_a.read_text(encoding="utf-8").splitlines()
            cols = bad_lines[1].split(",")
            cols[-1] = str(int(cols[1]) + 10)  # tag_available_at > timestamp
            bad_lines[1] = ",".join(cols)
            replay.samples("\n".join(bad_lines).encode("utf-8"), meta_a, dep_tmp, meta_a["evaluation"])
        except ValueError as exc:
            future_tag_rej = "unavailable at acquisition" in str(exc)
        results.append(
            {
                "id": "F1-05b",
                "case": "future_tag_available_at_rejected",
                "passed": future_tag_rej,
            }
        )

        # F1-06: reference interval & reference_policy change
        test_manifest_mutation(
            "F1-06",
            "reference_interval_or_policy_change_rejected",
            lambda m: m["spec"].update(
                reference_policy="FIRST_CONTIGUOUS",
                reference=[0, m["spec"]["reference"][1] - 10],
            ),
        )

        # F1-07: Static .ref corruption, core/phase2 swap, and untrusted pickle bomb blocked BEFORE unpickle
        restore_pkg_a()
        bomb_marker_07 = f1_dir / "bomb_f1_07.txt"
        (pkg_a / "core.ref").write_bytes(make_pickle_bomb_bytes(bomb_marker_07))
        ref_bomb_rej_start = ref_bomb_rej_restore = False
        try:
            Session.start("replay-alpha", stg_dir)
        except ValueError as exc:
            ref_bomb_rej_start = "static model hash mismatch" in str(exc)
        try:
            with write_scope(stg_dir, lease=lease):
                Session.restore(ckpt_id, stg_dir)
        except (ValueError, CheckpointRejected):
            ref_bomb_rej_restore = True
        assert not bomb_marker_07.exists(), "Untrusted pickle bomb was unpickled before SHA-256 check!"

        restore_pkg_a()
        # Swap core.ref and phase2.ref bytes
        c_bytes = (pkg_a / "core.ref").read_bytes()
        p_bytes = (pkg_a / "phase2.ref").read_bytes()
        (pkg_a / "core.ref").write_bytes(p_bytes)
        (pkg_a / "phase2.ref").write_bytes(c_bytes)
        swap_rej = False
        try:
            Session.start("replay-alpha", stg_dir)
        except ValueError as exc:
            swap_rej = "static model hash mismatch" in str(exc)
        assert_storage_and_session_unmodified("F1-07")
        restore_pkg_a()
        results.append(
            {
                "id": "F1-07",
                "case": "static_ref_corruption_swap_and_pickle_bomb_blocked_before_unpickle",
                "passed": ref_bomb_rej_start and ref_bomb_rej_restore and swap_rej and not bomb_marker_07.exists(),
            }
        )

        # F1-08: Cross-deployment checkpoint mixing (replace replay-alpha dir with replay-beta contents re-ID'd)
        shutil.rmtree(pkg_a)
        spec_a_reinstall = f1_dir / "reinstall_alpha.json"
        meta_re = dict(meta_b, id="replay-alpha", stream_id="stream/replay-alpha")
        spec_a_reinstall.write_text(json.dumps(meta_re), encoding="utf-8")
        replay.prepare(spec_a_reinstall, csv_b, cat_dir)
        cross_deploy_rej = False
        try:
            with write_scope(stg_dir, lease=lease):
                Session.restore(ckpt_id, stg_dir)
        except CheckpointRejected as exc:
            cross_deploy_rej = "replay deployment has changed" in str(exc) or "stream" in str(exc)
        assert_storage_and_session_unmodified("F1-08")
        restore_pkg_a()
        results.append(
            {
                "id": "F1-08",
                "case": "cross_deployment_checkpoint_mix_rejected",
                "passed": cross_deploy_rej,
            }
        )

        # F1-09: Mid-session source_stamp detection on advance + missing catalogue rejection on cold restore
        stg_live = f1_dir / "storage_live"
        lease_live = StorageLease.acquire_owner(stg_live, create_if_missing=True)
        try:
            with write_scope(stg_live, lease=lease_live):
                sess_live = Session.start("replay-alpha", stg_live)
            sess_live.advance(2)
            os.utime(pkg_a / "samples.csv", ns=(1_000_000_000, 1_000_000_000))
            # Touching ctime changes source_stamp -> advance(1) refuses
            mid_advance_rej = False
            try:
                sess_live.advance(1)
            except ValueError as exc:
                mid_advance_rej = "replay source changed" in str(exc)
        finally:
            lease_live.release()
        restore_pkg_a()

        # Missing catalogue at cold restore
        shutil.rmtree(pkg_a)
        missing_restore_rej = False
        try:
            with write_scope(stg_dir, lease=lease):
                Session.restore(ckpt_id, stg_dir)
        except (CheckpointRejected, ValueError):
            missing_restore_rej = True
        assert_storage_and_session_unmodified("F1-09")
        restore_pkg_a()

        # Verify valid checkpoint STILL restores cleanly after all 9 adversarial attacks!
        with write_scope(stg_dir, lease=lease):
            restored_ok = Session.restore(ckpt_id, stg_dir)
        assert restored_ok.next_row == baseline_head
        lease.release()

        results.append(
            {
                "id": "F1-09",
                "case": "mid_session_source_stamp_and_missing_catalogue_restore_refusal_plus_clean_recovery",
                "passed": mid_advance_rej and missing_restore_rej and (restored_ok.next_row == baseline_head),
            }
        )
    finally:
        if old_env is None:
            os.environ.pop("NSAD_CONTROL_REPLAY_CATALOG", None)
        else:
            os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = old_env

    return results


def _run_prepare_child_with_hook(spec: Path, csv_path: Path, cat: Path, hook_code: str) -> subprocess.CompletedProcess:
    script = f"""
import errno, os, signal, sys
from pathlib import Path
sys.path.insert(0, {str(REPO_ROOT / "backend")!r})
from nsad_control import replay
{hook_code}
replay.prepare(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
"""
    return subprocess.run(
        [sys.executable, "-c", script, str(spec), str(csv_path), str(cat)],
        capture_output=True,
        text=True,
    )


def run_f2_and_f4_transaction_faults(work_root: Path) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    f2_dir = work_root / "f2"
    src_dir = f2_dir / "src"
    spec, csv_path, meta = make_fixture_spec_and_csv(src_dir, "replay-tx")
    _, csv_alt, meta_alt = make_fixture_spec_and_csv(src_dir, "replay-tx-alt", extra_rows=30)
    spec_conflict = src_dir / "conflict.json"
    spec_conflict.write_text(json.dumps(dict(meta_alt, id="replay-tx")), encoding="utf-8")

    # F2-01: EIO during save_reference
    cat = f2_dir / "cat_eio"
    cat.mkdir(parents=True)
    p = _run_prepare_child_with_hook(
        spec,
        csv_path,
        cat,
        'def _eio(*a, **k): raise OSError(errno.EIO, "simulated disk EIO")\nreplay.save_reference = _eio',
    )
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
    results.append(
        {
            "id": "F2-01",
            "case": "eio_during_model_write",
            "passed": p.returncode != 0 and not (cat / "replay-tx").exists() and replay.catalogue_entries() == [],
        }
    )

    # F2-02: Injected ENOSPC during file fsync
    cat = f2_dir / "cat_enospc_inj"
    cat.mkdir(parents=True)
    p = _run_prepare_child_with_hook(
        spec,
        csv_path,
        cat,
        'def _full(path): raise OSError(errno.ENOSPC, "injected ENOSPC")\nreplay.fsync_file_strict = _full',
    )
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
    results.append(
        {
            "id": "F2-02",
            "case": "injected_enospc_aborts_cleanly",
            "passed": p.returncode != 0 and not (cat / "replay-tx").exists() and replay.catalogue_entries() == [],
        }
    )

    # F2-03 (QA-F4): Real kernel ENOSPC on size-capped tmpfs via `unshare -Ur -m`
    tmpfs_mnt = f2_dir / "cat_real_tmpfs"
    tmpfs_mnt.mkdir(parents=True)
    real_enospc_script = f"""
import errno, json, os, sys
from pathlib import Path
sys.path.insert(0, {str(REPO_ROOT / "backend")!r})
from nsad_control import replay
cat = Path(sys.argv[3])
os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
err_no = None
err_msg = ""
try:
    replay.prepare(Path(sys.argv[1]), Path(sys.argv[2]), cat)
except OSError as exc:
    err_no = exc.errno
    err_msg = str(exc)
entries = replay.catalogue_entries()
load_ok = False
try:
    replay.load_replay("replay-tx", root=cat)
    load_ok = True
except Exception:
    load_ok = False
out = {{"errno": err_no, "enospc_code": errno.ENOSPC, "entries": entries, "load_ok": load_ok, "msg": err_msg}}
print(json.dumps(out))
"""
    tmpfs_child_py = f2_dir / "tmpfs_enospc_child.py"
    tmpfs_child_py.write_text(real_enospc_script, encoding="utf-8")
    p_tmpfs = subprocess.run(
        [
            "unshare",
            "-Ur",
            "-m",
            "sh",
            "-c",
            f'mount -t tmpfs -o size=128k tmpfs "{tmpfs_mnt}" && '
            f'"{sys.executable}" "{tmpfs_child_py}" "{spec}" "{csv_path}" "{tmpfs_mnt}"',
        ],
        capture_output=True,
        text=True,
    )
    tmpfs_info = json.loads(p_tmpfs.stdout.strip()) if p_tmpfs.returncode == 0 and p_tmpfs.stdout.strip() else {
        "rc": p_tmpfs.returncode,
        "stderr": p_tmpfs.stderr,
    }
    results.append(
        {
            "id": "F2-03",
            "case": "real_kernel_tmpfs_enospc_via_unshare",
            "passed": (
                tmpfs_info.get("errno") == errno.ENOSPC
                and tmpfs_info.get("entries") == []
                and tmpfs_info.get("load_ok") is False
            ),
            "detail": tmpfs_info,
        }
    )

    # F2-04: Pre-rename directory fsync failure (`fsync_dir_strict(dest)`)
    cat = f2_dir / "cat_dir_fsync_pre"
    cat.mkdir(parents=True)
    p = _run_prepare_child_with_hook(
        spec,
        csv_path,
        cat,
        'def _dfail(path): raise OSError(errno.EIO, "staging dir fsync failed")\nreplay.fsync_dir_strict = _dfail',
    )
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
    results.append(
        {
            "id": "F2-04",
            "case": "pre_rename_staging_dir_fsync_failure",
            "passed": p.returncode != 0 and not (cat / "replay-tx").exists() and replay.catalogue_entries() == [],
        }
    )

    # F2-05: Post-rename catalogue parent `os.fsync(fd)` failure BEFORE `READY` link + clean retry
    cat = f2_dir / "cat_parent_fsync_post_rename"
    cat.mkdir(parents=True)
    hook_parent_fsync = """
_real_fsync = os.fsync
_cat_ino = os.stat(sys.argv[3]).st_ino
def _selective_fsync(fd):
    if os.fstat(fd).st_ino == _cat_ino:
        raise OSError(errno.EIO, "catalogue dir fsync failed post-rename")
    return _real_fsync(fd)
os.fsync = _selective_fsync
"""
    p = _run_prepare_child_with_hook(spec, csv_path, cat, hook_parent_fsync)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
    invisible_after_fail = (
        p.returncode != 0
        and (cat / "replay-tx").is_dir()
        and not (cat / "replay-tx" / "READY").exists()
        and replay.catalogue_entries() == []
    )
    # Retry with healthy fsync must recover and publish READY
    replay.prepare(spec, csv_path, cat)
    recovered_ok = len(replay.catalogue_entries()) == 1 and len(replay.load_replay("replay-tx", root=cat).trace()) > 0
    results.append(
        {
            "id": "F2-05",
            "case": "post_rename_catalogue_fsync_failure_invisible_and_retryable",
            "passed": invisible_after_fail and recovered_ok,
        }
    )

    # F2-06: SIGKILL after rename before READY: invisible, rejects conflicting retry
    # & damaged model, succeeds on exact retry.
    cat = f2_dir / "cat_sigkill_post_rename"
    cat.mkdir(parents=True)
    hook_kill_before_link = """
_real_link = os.link
def _kill_on_ready(src, dst, *a, **k):
    if Path(dst).name == "READY":
        os.kill(os.getpid(), signal.SIGKILL)
    return _real_link(src, dst, *a, **k)
os.link = _kill_on_ready
"""
    p_kill = _run_prepare_child_with_hook(spec, csv_path, cat, hook_kill_before_link)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat)
    assert p_kill.returncode == -signal.SIGKILL
    assert replay.catalogue_entries() == []

    # (a) Conflicting retry rejected
    conflict_rej = False
    try:
        replay.prepare(spec_conflict, csv_alt, cat)
    except ValueError as exc:
        conflict_rej = "conflicts with requested deployment" in str(exc)
    assert not (cat / "replay-tx" / "READY").exists()

    # (b) Damaged model retry rejected
    core_backup = (cat / "replay-tx" / "core.ref").read_bytes()
    (cat / "replay-tx" / "core.ref").write_bytes(core_backup[:-1] + bytes([core_backup[-1] ^ 0xFF]))
    damaged_rej = False
    try:
        replay.prepare(spec, csv_path, cat)
    except ValueError as exc:
        damaged_rej = "damaged models" in str(exc)
    assert not (cat / "replay-tx" / "READY").exists()

    # (c) Restore undamaged byte and retry exact spec -> succeeds!
    (cat / "replay-tx" / "core.ref").write_bytes(core_backup)
    replay.prepare(spec, csv_path, cat)
    exact_retry_ok = len(replay.catalogue_entries()) == 1
    results.append(
        {
            "id": "F2-06",
            "case": "sigkill_after_rename_before_ready_conflict_and_damage_rejected_exact_retry_ok",
            "passed": conflict_rej and damaged_rej and exact_retry_ok,
        }
    )

    # F2-07: Concurrent 2-process `prepare()` race on identical deployment ID
    cat_race = f2_dir / "cat_race"
    cat_race.mkdir(parents=True)
    barrier_dir = f2_dir / "race_barrier"
    barrier_dir.mkdir(parents=True)
    race_worker = f"""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, {str(REPO_ROOT / "backend")!r})
from nsad_control import replay
tag = sys.argv[4]
bdir = Path(sys.argv[5])
(bdir / f"ready_{{tag}}").write_text("1")
deadline = time.monotonic() + 15.0
while len(list(bdir.glob("ready_*"))) < 2 and time.monotonic() < deadline:
    time.sleep(0.01)
try:
    b = replay.prepare(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
    print(json.dumps({{"outcome": "installed", "id": b["spec"]["id"]}}))
except Exception as exc:
    print(json.dumps({{"outcome": "rejected", "error": f"{{type(exc).__name__}}: {{exc}}"}}))
"""
    w1 = subprocess.Popen(
        [sys.executable, "-c", race_worker, str(spec), str(csv_path), str(cat_race), "w1", str(barrier_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    w2 = subprocess.Popen(
        [sys.executable, "-c", race_worker, str(spec), str(csv_path), str(cat_race), "w2", str(barrier_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    o1, e1 = w1.communicate(timeout=60)
    o2, e2 = w2.communicate(timeout=60)
    r1 = json.loads(o1.strip())
    r2 = json.loads(o2.strip())
    outcomes = sorted([r1["outcome"], r2["outcome"]])
    race_loaded = replay.load_replay("replay-tx", root=cat_race)
    results.append(
        {
            "id": "F2-07",
            "case": "concurrent_two_process_prepare_flock_serialization",
            "passed": outcomes == ["installed", "rejected"] and len(race_loaded.trace()) > 0,
            "detail": [r1, r2],
        }
    )

    # F2-08: Symlink / path-replacement rejections
    cat_sym = f2_dir / "cat_sym"
    cat_sym.mkdir(parents=True)
    outside = f2_dir / "outside_dir"
    outside.mkdir(parents=True)
    os.symlink(outside, cat_sym / "replay-tx")
    sym_prep_rej = sym_load_rej = False
    try:
        replay.prepare(spec, csv_path, cat_sym)
    except ValueError:
        sym_prep_rej = True
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat_sym)
    sym_entries_empty = replay.catalogue_entries() == []
    try:
        replay.load_replay("replay-tx", root=cat_sym)
    except ValueError:
        sym_load_rej = True

    # Member symlink inside valid directory rejected by source_stamp (S_ISREG via lstat)
    (cat_sym / "replay-tx").unlink()
    replay.prepare(spec, csv_path, cat_sym)
    real_csv = cat_sym / "replay-tx" / "samples.csv"
    moved_csv = f2_dir / "moved_samples.csv"
    real_csv.rename(moved_csv)
    os.symlink(moved_csv, real_csv)
    member_sym_rej = False
    try:
        replay.load_replay("replay-tx", root=cat_sym)
    except ValueError as exc:
        member_sym_rej = "not a regular file" in str(exc)
    results.append(
        {
            "id": "F2-08",
            "case": "deployment_dir_and_member_symlink_substitution_rejected",
            "passed": sym_prep_rej and sym_entries_empty and sym_load_rej and member_sym_rej,
        }
    )

    # F2-09: Post-`os.link(READY)` final `fsync_dir_strict(target)` failure probe (trust/durability boundary check)
    cat_post_link = f2_dir / "cat_post_link_fsync"
    cat_post_link.mkdir(parents=True)
    hook_post_link_fsync = """
_real_dfsync = replay.fsync_dir_strict
_calls = {"n": 0}
def _fail_second(path):
    _calls["n"] += 1
    if Path(path).name == "replay-tx":
        raise OSError(errno.EIO, "post-READY target dir fsync failed")
    return _real_dfsync(path)
replay.fsync_dir_strict = _fail_second
"""
    p_post_link = _run_prepare_child_with_hook(spec, csv_path, cat_post_link, hook_post_link_fsync)
    os.environ["NSAD_CONTROL_REPLAY_CATALOG"] = str(cat_post_link)
    vfs_visible_while_live = len(replay.catalogue_entries()) == 1
    retry_while_ready_in_vfs_err = None
    try:
        replay.prepare(spec, csv_path, cat_post_link)
    except Exception as exc:  # noqa: BLE001
        retry_while_ready_in_vfs_err = f"{type(exc).__name__}: {exc}"
    # Simulate volatile dentry loss on power failure (READY dentry not flushed, unlink READY)
    (cat_post_link / "replay-tx" / "READY").unlink()
    visible_after_volatile_loss = len(replay.catalogue_entries())
    # After volatile loss of READY, operator re-running prepare() recovers cleanly!
    replay.prepare(spec, csv_path, cat_post_link)
    recovered_after_reboot = len(replay.catalogue_entries()) == 1
    observations.append(
        {
            "id": "OBS-F2-POST-LINK-FSYNC",
            "prepare_returned_error": p_post_link.returncode != 0,
            "payload_files_already_fsynced_before_link": True,
            "vfs_visible_before_reboot_without_target_dir_resync": vfs_visible_while_live,
            "live_retry_behavior_before_reboot": retry_while_ready_in_vfs_err,
            "visible_after_simulated_volatile_dentry_loss": visible_after_volatile_loss,
            "post_reboot_retry_recovers_cleanly": recovered_after_reboot,
        }
    )
    results.append(
        {
            "id": "F2-09",
            "case": "post_link_target_dir_fsync_failure_reports_error_and_post_crash_retry_recovers",
            "passed": p_post_link.returncode != 0 and visible_after_volatile_loss == 0 and recovered_after_reboot,
        }
    )

    return {
        "probes": results,
        "all_passed": all(r["passed"] for r in results),
        "boundary_observations": observations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    t0 = time.monotonic()
    work = args.work_dir / "adv_p2"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    st_fs = os.statvfs(work)

    f1 = run_f1_identity_rejections(work)
    f2_f4 = run_f2_and_f4_transaction_faults(work)

    report = {
        "elapsed_sec": round(time.monotonic() - t0, 2),
        "work_dir": str(work),
        "filesystem_block_size": st_fs.f_bsize,
        "f1_identity_rejections": {
            "total": len(f1),
            "passed": sum(1 for r in f1 if r["passed"]),
            "all_passed": all(r["passed"] for r in f1),
            "probes": f1,
        },
        "f2_and_f4_deployment_transactions": {
            "total": len(f2_f4["probes"]),
            "passed": sum(1 for r in f2_f4["probes"] if r["passed"]),
            "all_passed": f2_f4["all_passed"],
            "probes": f2_f4["probes"],
            "boundary_observations": f2_f4["boundary_observations"],
        },
    }
    shutil.rmtree(work, ignore_errors=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    all_ok = (
        report["f1_identity_rejections"]["all_passed"]
        and report["f2_and_f4_deployment_transactions"]["all_passed"]
    )
    if not all_ok:
        raise SystemExit(f"Adversarial probe failure: {json.dumps(report, indent=2)}")
    summary_out = {
        "status": "OK",
        "f1_passed": len(f1),
        "f2_passed": len(f2_f4["probes"]),
        "elapsed_sec": report["elapsed_sec"],
    }
    print(json.dumps(summary_out))


if __name__ == "__main__":
    main()
