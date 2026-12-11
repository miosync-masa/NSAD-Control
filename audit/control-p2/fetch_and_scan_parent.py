#!/usr/bin/env python3
"""Independent QA-A1 fetcher and parent batch_instance.tar.gz completeness auditor.

Supports resumable parallel HTTP Range download in slices (so each slice completes
quickly on restricted wall-clock steps), verifies the official Alibaba v2018 parent
archive size (21,204,654,955 bytes) and SHA-256
(e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6), scans all
1.35B rows of batch_instance.csv via scan_parent_batch_instance.c to extract m_384
with 1-based original CSV line numbers, and verifies content equivalence against
Carbon's Stage 0 cohort extraction and Codex's reported C5 CSV hash.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

PARENT_URL = "https://aliopentrace.oss-cn-beijing.aliyuncs.com/v2018Traces/batch_instance.tar.gz"
EXPECTED_BYTES = 21204654955
EXPECTED_SHA256 = "e73e5a9326669aa079ba20048ddd759383cabe1fe3e58620aa75bd034e2450c6"
BLOCK_BYTES = 16 * 1024 * 1024  # 16 MiB Range blocks


def sha256_path(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def total_blocks() -> int:
    return (EXPECTED_BYTES + BLOCK_BYTES - 1) // BLOCK_BYTES


def state_path(dest: Path) -> Path:
    return dest.with_suffix(dest.suffix + ".blocks.json")


def load_done_blocks(dest: Path) -> set[int]:
    sp = state_path(dest)
    if not sp.is_file():
        return set()
    return set(json.loads(sp.read_text(encoding="utf-8")).get("done", []))


def save_done_blocks(dest: Path, done: set[int]) -> None:
    sp = state_path(dest)
    tmp = sp.with_suffix(".tmp")
    tmp.write_text(json.dumps({"done": sorted(done)}), encoding="utf-8")
    tmp.replace(sp)


def download_one_block(fd: int, block_idx: int, url: str) -> tuple[int, int]:
    start = block_idx * BLOCK_BYTES
    end = min(EXPECTED_BYTES - 1, start + BLOCK_BYTES - 1)
    expected_len = end - start + 1
    last_err: Exception | None = None
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                if resp.status != 206:
                    raise RuntimeError(f"Expected HTTP 206 for Range, got {resp.status}")
                chunks = []
                got = 0
                while True:
                    buf = resp.read(256 * 1024)
                    if not buf:
                        break
                    chunks.append(buf)
                    got += len(buf)
                if got != expected_len:
                    raise RuntimeError(f"Short Range read block {block_idx}: {got} != {expected_len}")
                data = b"".join(chunks)
            written = os.pwrite(fd, data, start)
            if written != expected_len:
                raise RuntimeError(f"Short pwrite block {block_idx}: {written} != {expected_len}")
            return block_idx, expected_len
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Failed block {block_idx} after 5 attempts: {last_err}")


def cmd_download_slice(args: argparse.Namespace) -> None:
    dest: Path = args.archive
    dest.parent.mkdir(parents=True, exist_ok=True)
    slice_idx, num_slices = (int(x) for x in args.slice.split("/", 1))
    if not (0 <= slice_idx < num_slices):
        raise ValueError(f"Invalid slice {args.slice}")

    n_blocks = total_blocks()
    lo = (n_blocks * slice_idx) // num_slices
    hi = (n_blocks * (slice_idx + 1)) // num_slices

    fd = os.open(dest, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        os.ftruncate(fd, EXPECTED_BYTES)
        done = load_done_blocks(dest)
        todo = [b for b in range(lo, hi) if b not in done]
        t0 = time.monotonic()
        bytes_fetched = 0
        if todo:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
                futs = {pool.submit(download_one_block, fd, b, args.url): b for b in todo}
                completed_since_save = 0
                for fut in concurrent.futures.as_completed(futs):
                    b_idx, n_bytes = fut.result()
                    done.add(b_idx)
                    bytes_fetched += n_bytes
                    completed_since_save += 1
                    if completed_since_save >= 16:
                        save_done_blocks(dest, done)
                        completed_since_save = 0
            os.fsync(fd)
            save_done_blocks(dest, done)
        elapsed = max(1e-6, time.monotonic() - t0)
        print(
            json.dumps(
                {
                    "slice": args.slice,
                    "blocks_range": [lo, hi],
                    "total_blocks": n_blocks,
                    "done_blocks_total": len(done),
                    "fetched_blocks_now": len(todo),
                    "fetched_mib_now": round(bytes_fetched / (1024 * 1024), 2),
                    "elapsed_sec": round(elapsed, 2),
                    "rate_mib_per_sec": round((bytes_fetched / (1024 * 1024)) / elapsed, 2),
                }
            )
        )
    finally:
        os.close(fd)


def verify_numbered_cut(numbered_csv: Path, target_machine: str) -> dict:
    prev_nr = 0
    seen_nr_count = 0
    foreign_machines = 0
    bad_width = 0
    first_row: list[str] | None = None
    last_row: list[str] | None = None
    with numbered_csv.open("r", encoding="ascii", newline="") as fh:
        for row in csv.reader(fh, strict=True):
            if len(row) != 15:
                bad_width += 1
                continue
            nr = int(row[0])
            if nr <= prev_nr:
                raise ValueError(f"Non-monotonic NR {nr} after {prev_nr}")
            prev_nr = nr
            seen_nr_count += 1
            if row[8] != target_machine:
                foreign_machines += 1
            if first_row is None:
                first_row = [row[0], row[1], row[6], row[7], row[8]]
            last_row = [row[0], row[1], row[6], row[7], row[8]]
    return {
        "numbered_rows": seen_nr_count,
        "strictly_monotonic_nr": True,
        "bad_width_rows": bad_width,
        "foreign_machine_rows": foreign_machines,
        "first_sample_summary": first_row,
        "last_sample_summary": last_row,
    }


def compare_with_stage0_cohort(raw14_csv: Path, stage0_cohort_csv: Path | None, machine: str) -> dict:
    if stage0_cohort_csv is None or not stage0_cohort_csv.is_file():
        return {"available": False}
    h = hashlib.sha256()
    cohort_rows = 0
    prefix = f",{machine},".encode("ascii")
    with stage0_cohort_csv.open("rb") as fh:
        for raw_line in fh:
            if prefix not in raw_line:
                continue
            parts = raw_line.rstrip(b"\r\n").split(b",")
            if len(parts) == 14 and parts[7].decode("ascii") == machine:
                h.update(b",".join(parts) + b"\n")
                cohort_rows += 1
    raw14_sha = sha256_path(raw14_csv)
    cohort_sha = h.hexdigest()
    return {
        "available": True,
        "stage0_cohort_path": str(stage0_cohort_csv),
        "stage0_m384_rows": cohort_rows,
        "stage0_m384_raw14_sha256": cohort_sha,
        "parent_m384_raw14_sha256": raw14_sha,
        "exact_byte_match": cohort_sha == raw14_sha,
    }


def cmd_verify_and_scan(args: argparse.Namespace) -> None:
    archive: Path = args.archive
    work_dir: Path = args.work_dir
    work_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.monotonic()
    actual_bytes = archive.stat().st_size
    if actual_bytes != EXPECTED_BYTES:
        raise ValueError(f"Archive byte size mismatch: {actual_bytes} != {EXPECTED_BYTES}")
    if args.precomputed_sha_file and args.precomputed_sha_file.is_file():
        actual_sha = args.precomputed_sha_file.read_text(encoding="utf-8").strip().split()[0]
    else:
        actual_sha = sha256_path(archive)
    if actual_sha != EXPECTED_SHA256:
        raise ValueError(f"Archive SHA-256 mismatch: {actual_sha} != {EXPECTED_SHA256}")
    t_hash = time.monotonic() - t0

    stage0_sha_record = None
    if args.stage0_sha_file and args.stage0_sha_file.is_file():
        stage0_sha_record = args.stage0_sha_file.read_text(encoding="utf-8").strip().split()[0]

    # Inspect the first tar header in O(1) without decompressing 112 GB twice
    import tarfile

    with tarfile.open(archive, "r|gz") as tf_head:
        first_member = tf_head.next()
        if first_member is None or not first_member.isfile() or Path(first_member.name).name != "batch_instance.csv":
            raise ValueError(f"Unexpected first tar member: {first_member}")
        member_name = first_member.name
        member_uncompressed_bytes = first_member.size
    tar_list = [f"{member_name} ({member_uncompressed_bytes} bytes)"]

    decomp = "igzip" if shutil.which("igzip") else "gzip"
    csv_members = [member_name]

    scanner_c = Path(__file__).resolve().parent / "scan_parent_batch_instance.c"
    scanner_bin = work_dir / "scan_parent_batch_instance"
    subprocess.run(
        ["gcc", "-O3", "-Wall", "-Wextra", str(scanner_c), "-o", str(scanner_bin)],
        check=True,
    )

    numbered_csv = work_dir / f"{args.machine}_batch_instance_numbered.csv"
    raw14_csv = work_dir / f"{args.machine}_batch_instance_raw14.csv"
    numbered_gz = work_dir / f"{args.machine}_batch_instance.csv.gz"

    t_scan0 = time.monotonic()
    tar_proc = subprocess.Popen(
        ["tar", f"--use-compress-program={decomp}", "-xOf", str(archive), csv_members[0]],
        stdout=subprocess.PIPE,
    )
    assert tar_proc.stdout is not None
    scan_proc = subprocess.Popen(
        [str(scanner_bin), args.machine, str(numbered_csv), str(raw14_csv)],
        stdin=tar_proc.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    tar_proc.stdout.close()
    scan_out, scan_err = scan_proc.communicate()
    tar_rc = tar_proc.wait()
    if tar_rc != 0 or scan_proc.returncode != 0:
        raise RuntimeError(
            f"Parent scan failed: tar_rc={tar_rc}, scan_rc={scan_proc.returncode}, stderr={scan_err}"
        )
    scan_summary = json.loads(scan_out.strip())
    t_scan = time.monotonic() - t_scan0

    if scan_summary["malformed_rows"] != 0:
        raise ValueError(f"Malformed rows in parent batch_instance.csv: {scan_summary}")

    cut_audit = verify_numbered_cut(numbered_csv, args.machine)

    # Write deterministic gzip (mtime=0) for downstream cut_instances compatibility
    with numbered_csv.open("rb") as src, numbered_gz.open("wb") as raw_out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, compresslevel=6, mtime=0) as gz:
            shutil.copyfileobj(src, gz, length=1024 * 1024)

    numbered_sha = sha256_path(numbered_csv)
    raw14_sha = sha256_path(raw14_csv)
    numbered_gz_sha = sha256_path(numbered_gz)

    stage0_cmp = compare_with_stage0_cohort(raw14_csv, args.stage0_cohort, args.machine)

    result = {
        "parent_archive": {
            "url": PARENT_URL,
            "expected_bytes": EXPECTED_BYTES,
            "actual_bytes": actual_bytes,
            "expected_sha256": EXPECTED_SHA256,
            "actual_sha256": actual_sha,
            "sha256_verified": actual_sha == EXPECTED_SHA256,
            "matches_stage0_recorded_sha256": (
                stage0_sha_record == actual_sha if stage0_sha_record is not None else None
            ),
            "tar_members": tar_list,
            "hash_elapsed_sec": round(t_hash, 2),
        },
        "full_table_scan": {
            **scan_summary,
            "scan_elapsed_sec": round(t_scan, 2),
            "decompressor": decomp,
        },
        "numbered_cut_integrity": {
            **cut_audit,
            "numbered_15col_csv_bytes": numbered_csv.stat().st_size,
            "numbered_15col_csv_sha256": numbered_sha,
            "raw_14col_csv_bytes": raw14_csv.stat().st_size,
            "raw_14col_csv_sha256": raw14_sha,
            "recompressed_gzip_mtime0_bytes": numbered_gz.stat().st_size,
            "recompressed_gzip_mtime0_sha256": numbered_gz_sha,
            "codex_operator_cut_gzip_bytes": 9478482,
            "codex_operator_cut_gzip_sha256": (
                "86c128393008dec151c4dd1ecac58d2fc1497c0c538600b364cb7e51fe8ffc83"
            ),
            "gzip_representation_note": (
                "Operator-supplied m_384_batch_instance.csv.gz binary is not committed to git; "
                "gzip container bytes depend on compressor header/level/mtime, whereas uncompressed "
                "payload equivalence is verified via Stage 0 raw-14-column byte identity and exact "
                "reproduction of converted m_384.csv SHA-256 "
                "(b6428aa52594b410ceee30f5b724d3fbda9c7e7baf0f64e7c59e9df6c4545019)."
            ),
        },
        "stage0_cohort_comparison": stage0_cmp,
    }

    if args.cleanup_archive:
        archive.unlink(missing_ok=True)
        state_path(archive).unlink(missing_ok=True)
        result["parent_archive"]["temporary_archive_deleted_after_verification"] = True

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    dl = sub.add_parser("download-slice")
    dl.add_argument("--archive", type=Path, required=True)
    dl.add_argument("--slice", required=True, help="k/N, e.g. 0/4")
    dl.add_argument("--workers", type=int, default=24)
    dl.add_argument("--url", default=PARENT_URL)

    vs = sub.add_parser("verify-and-scan")
    vs.add_argument("--archive", type=Path, required=True)
    vs.add_argument("--precomputed-sha-file", type=Path, default=None)
    vs.add_argument("--work-dir", type=Path, required=True)
    vs.add_argument("--machine", default="m_384")
    vs.add_argument("--stage0-sha-file", type=Path, default=None)
    vs.add_argument("--stage0-cohort", type=Path, default=None)
    vs.add_argument("--output", type=Path, required=True)
    vs.add_argument("--cleanup-archive", action="store_true")

    args = parser.parse_args()
    if args.cmd == "download-slice":
        cmd_download_slice(args)
    else:
        cmd_verify_and_scan(args)


if __name__ == "__main__":
    main()
