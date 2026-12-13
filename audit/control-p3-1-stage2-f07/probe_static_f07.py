#!/usr/bin/env python3
"""Static boundary, wheel 84-file provenance, unmodified PR #26/#27/#28 probe hash check,
A06 4-slot/30s contract check, and 298-test-suite verification for Control-P3.1 Stage 2
F07 independent final closure audit (`28d3d31` / product commit `23aba9a` vs `dadbbd0`)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parents[1]
STAGE2_INITIAL_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2"
STAGE2_PR27_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2-closure"
STAGE2_PR28_AUDIT_DIR = REPO_ROOT / "audit" / "control-p3-1-stage2-f05-f06"
if str(STAGE2_INITIAL_AUDIT_DIR) not in sys.path:
    sys.path.insert(0, str(STAGE2_INITIAL_AUDIT_DIR))

from verdict_gate import (  # noqa: E402
    EXPECTED_NSAD_SOURCE_COMMIT,
    EXPECTED_WHEEL_FILES_COUNT,
    EXPECTED_WHEEL_SHA256,
    verify_local_wheel_provenance,
)

EXPECTED_TARGET_HEAD = "28d3d31a537633431593d81f0d9868c38f3028fd"
EXPECTED_PRODUCT_FIX_COMMIT = "23aba9afc2ad60e1e836622e8aa3ea98aecfeaa7"
EXPECTED_PRIOR_HEAD = "dadbbd05fa25ed12c2b0c5e7d615185c695f29de"
EXPECTED_PRIOR_CLOSURE_HEAD = "aa53c505c4c86dbde49af10c3750b16989845c45"
EXPECTED_INITIAL_STAGE2_HEAD = "8f5822ce6df86767fb192b0f2ef6ec7a537f85aa"
EXPECTED_BASELINE_MAIN = "cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71"

EXPECTED_PR26_PROBE_SHA256 = {
    "probe_a01_canonical_and_index.py": "39d7ff8ecd66db105b183785522bff80c407be6c4f6dfeeeb2ec3bffd1e2ee90",
    "probe_a02_durability_and_ownership.py": "7a832244cacdf824cfc202d83c13d6effd78ead31ae30ba2c2b1a1366a56a2ce",
    "probe_a03_generations_and_transitions.py": "3235b9a1cbcd99d559264195e178d3c1dd86448857f4d4d6139e228162474bec",
    "probe_a04_wheel_equivalence.py": "09ee30ad62f7074a3528b1f443274ec253a9f20ecbc46ac714584ae2d8c7b379",
    "probe_a05_memory_and_perf.py": "9cc9e04ccb12ed70bc74033f849219ed87a4b6e52d082294217fa170b1653036",
    "probe_a06_concurrency_and_leaks.py": "7c7f52e20d6ae1987dda9895e6f28aa17d24259dcce17f46d5c0189b38676b0e",
}

EXPECTED_PR27_PROBE_SHA256 = {
    "probe_closure_a06_investigation.py": "d8d8dcab12e72b3859c7d47c2bc7fd5a7e90920a5d4d0b401bc83b7f3308e074",
    "probe_closure_f01_f04.py": "da6702a28a95d536690053b5ae0094c45a4203ecc5a5d71b5e67bea26b658e43",
    "probe_closure_hmac_perf.py": "6c30d35bed50565ab550f91bdc60b1d5c330b6ee4988fd279299333754e8a963",
    "probe_static_closure.py": "613907977b6fe194a78d0b070f9f090b50e90c5bc349d652a586bd81fb9a3468",
    "summarize.py": "1d7ea5ea4ae9ee423722d332b85437cce01bbda40c99293bd96e55fee7c23115",
    "test_closure_summarizer.py": "40cd460cb3adc0e1e470839bd36b8098d549817b56d8",
}
# Exact SHA-256 of PR #27 test_closure_summarizer.py (64 hex chars)
EXPECTED_PR27_PROBE_SHA256["test_closure_summarizer.py"] = (
    "40cd460cb3adc0e1e47085b593aac282944afe70839bd36b8098d549817b56d8"
)

EXPECTED_PR28_PROBE_SHA256 = {
    "probe_a06_recheck.py": "0504ddf17ce4e271693417d116da8a1f257c185238916aa9dfd28840fbf1542e",
    "probe_f05_admission_and_projection.py": "628eea0494f32e93398b3b01e4d603958bca52f6e65a819d1ebac50b5bd5a125",
    "probe_f06_lock_contract.py": "297e36b405c0eb91a26c7dc5b5327129208d56d0f5557623e1c9334095bfb2a1",
    "probe_local_perf.py": "787d864e2cce6e47b46af0af48953ee4476f8031e6088edf5ce984f56fd67277",
    "probe_static_f05_f06.py": "21ed1af4f237e14a22705052a16ad028224231f4ffa04e65d8e61669539bb4d4",
    "summarize.py": "caf758930e5e8efaa0c54316b6b64b52ad6522df91088215ef984462ce57d2e9",
    "test_f05_f06_summarizer.py": "89c065841939dd2f2f102e9fdb51c73e112031b7e6cb26aa7bc88077ae9d953c",
}

EXPECTED_DIFF_FILES_VS_PRIOR = sorted(
    [
        "backend/nsad_control/history.py",
        "backend/nsad_control/runner.py",
        "backend/nsad_control/session.py",
        "backend/tests/test_stage2_unpolled.py",
        "docs/qa/control-p3-1/measure_f07.py",
        "docs/qa/control-p3-1/stage2-f07.json",
        "docs/qa/control-p3-1/stage2-f07.md",
    ]
)

FROZEN_PATHS_FROM_BASELINE = [
    "vendor",
    "deploy",
    "backend/nsad_control/provenance.py",
    "backend/nsad_control/scenarios.py",
    "backend/nsad_control/preprocess.py",
    "docs/qa/independent-control-p1-1",
    "docs/qa/independent-control-p2",
    "audit/control-p1-1",
    "audit/control-p2",
]


def read_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def run_cmd(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged_env = {**os.environ, **(env or {})}
    return subprocess.run(cmd, cwd=str(cwd), env=merged_env, text=True, capture_output=True, check=False)


def check_runtime_research_imports(backend_pkg: Path) -> dict[str, Any]:
    forbidden_patterns = ("experiments", "alibaba_stage", "p1b_", "tests.")
    hits: list[dict[str, Any]] = []
    files_scanned = 0
    for py in sorted(backend_pkg.rglob("*.py")):
        files_scanned += 1
        for lineno, line in enumerate(py.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                for pat in forbidden_patterns:
                    if pat in stripped:
                        hits.append({"file": str(py.relative_to(REPO_ROOT)), "line": lineno, "text": stripped})
    return {"files_scanned": files_scanned, "forbidden_imports": hits, "clean": len(hits) == 0}


def verify_probe_hash_group(directory: Path, expected_map: dict[str, str]) -> dict[str, Any]:
    details: dict[str, dict[str, Any]] = {}
    all_match = True
    for name, expected_sha in expected_map.items():
        path = directory / name
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
        matched = actual_sha == expected_sha
        all_match = all_match and matched
        details[name] = {"expected_sha256": expected_sha, "actual_sha256": actual_sha, "matched": matched}
    return {"all_matched": all_match, "probes": details}


def check_a06_static_limits(app_py: Path) -> dict[str, Any]:
    src = app_py.read_text(encoding="utf-8")
    has_http_4slot = "if runner.readers >= 4:" in src
    has_ws_4slot = src.count("runner.readers >= 4") >= 2
    has_http_30s = "await asyncio.wait_for(send(message), timeout=30)" in src
    has_ws_30s = "await asyncio.wait_for(websocket.send_text(message), timeout=30)" in src
    return {
        "http_4slot_limit_preserved": has_http_4slot,
        "ws_4slot_limit_preserved": has_ws_4slot,
        "http_30s_send_deadline_preserved": has_http_30s,
        "ws_30s_send_deadline_preserved": has_ws_30s,
        "all_preserved": has_http_4slot and has_ws_4slot and has_http_30s and has_ws_30s,
    }


def run_static_f07() -> dict[str, Any]:
    t0 = time.monotonic()

    target_rev = run_cmd(["git", "rev-parse", EXPECTED_TARGET_HEAD], REPO_ROOT)
    prior_rev = run_cmd(["git", "rev-parse", EXPECTED_PRIOR_HEAD], REPO_ROOT)
    closure_rev = run_cmd(["git", "rev-parse", EXPECTED_PRIOR_CLOSURE_HEAD], REPO_ROOT)
    init_rev = run_cmd(["git", "rev-parse", EXPECTED_INITIAL_STAGE2_HEAD], REPO_ROOT)
    base_rev = run_cmd(["git", "rev-parse", EXPECTED_BASELINE_MAIN], REPO_ROOT)
    mb_main = run_cmd(["git", "merge-base", EXPECTED_BASELINE_MAIN, EXPECTED_TARGET_HEAD], REPO_ROOT)
    mb_prior = run_cmd(["git", "merge-base", EXPECTED_PRIOR_HEAD, EXPECTED_TARGET_HEAD], REPO_ROOT)

    log_commits = run_cmd(
        ["git", "log", "--format=%H", f"{EXPECTED_BASELINE_MAIN}..{EXPECTED_TARGET_HEAD}"],
        REPO_ROOT,
    )
    commit_list = [ln.strip() for ln in log_commits.stdout.splitlines() if ln.strip()]
    has_b5a3cc2 = any(c.startswith("b5a3cc2") for c in commit_list)
    has_480f8e9 = any(c.startswith("480f8e9") for c in commit_list)
    has_dadbbd0 = any(c == EXPECTED_PRIOR_HEAD for c in commit_list)
    has_23aba9a = any(c == EXPECTED_PRODUCT_FIX_COMMIT for c in commit_list)
    has_28d3d31 = any(c == EXPECTED_TARGET_HEAD for c in commit_list)

    diff_vs_prior = run_cmd(
        ["git", "diff", "--name-only", EXPECTED_PRIOR_HEAD, EXPECTED_TARGET_HEAD],
        REPO_ROOT,
    )
    changed_vs_prior = sorted(ln.strip() for ln in diff_vs_prior.stdout.splitlines() if ln.strip())

    frozen_diffs: dict[str, list[str]] = {}
    for rel in FROZEN_PATHS_FROM_BASELINE:
        diff_res = run_cmd(
            ["git", "diff", "--name-status", EXPECTED_BASELINE_MAIN, EXPECTED_TARGET_HEAD, "--", rel],
            REPO_ROOT,
        )
        frozen_diffs[rel] = [ln.strip() for ln in diff_res.stdout.splitlines() if ln.strip()]

    product_wt_diff = run_cmd(
        [
            "git",
            "diff",
            "--name-status",
            EXPECTED_TARGET_HEAD,
            "--",
            "backend",
            "frontend",
            "scripts",
            "vendor",
            "deploy",
            "docs/qa/control-p3-1",
        ],
        REPO_ROOT,
    )
    wt_modified = [ln.strip() for ln in product_wt_diff.stdout.splitlines() if ln.strip()]

    wheel_prov = verify_local_wheel_provenance(REPO_ROOT)
    pr26_probes = verify_probe_hash_group(STAGE2_INITIAL_AUDIT_DIR, EXPECTED_PR26_PROBE_SHA256)
    pr27_probes = verify_probe_hash_group(STAGE2_PR27_AUDIT_DIR, EXPECTED_PR27_PROBE_SHA256)
    pr28_probes = verify_probe_hash_group(STAGE2_PR28_AUDIT_DIR, EXPECTED_PR28_PROBE_SHA256)
    import_hygiene = check_runtime_research_imports(REPO_ROOT / "backend" / "nsad_control")
    a06_limits = check_a06_static_limits(REPO_ROOT / "backend" / "nsad_control" / "app.py")

    sys.path.insert(0, str(REPO_ROOT / "backend"))
    from nsad_control.provenance import runtime_provenance  # noqa: E402

    std_prov = runtime_provenance()
    opt_check = run_cmd(
        [
            sys.executable,
            "-c",
            (
                "import json, os, numpy as np; "
                "os.environ['NSAD_GATE1_PATH']='Optimized'; "
                "from lambda3_detector.model_builder import fit_frozen_reference; "
                "ref = fit_frozen_reference(np.random.default_rng(0).normal(size=(300, 3)), "
                "feature_names=['a', 'b', 'c']); "
                "print(json.dumps(ref.create_engine().execution_info))"
            ),
        ],
        REPO_ROOT,
        env={"PYTHONPATH": str(REPO_ROOT / "backend")},
    )
    opt_exec = json.loads(opt_check.stdout) if opt_check.returncode == 0 and opt_check.stdout.strip() else {}
    cpu_model = read_cpu_model()
    eligible_for_real_optimized = str(opt_exec.get("path", "Standard")) == "Optimized"

    all_test_files = sorted(p.name for p in (REPO_ROOT / "backend" / "tests").glob("test_*.py"))
    heavy_shard = ["test_state_machine_properties.py", "test_sync_and_access.py"]
    shard_b = [f for f in all_test_files if f in heavy_shard]
    shard_a = [f for f in all_test_files if f not in heavy_shard]
    shards = [s for s in (shard_a, shard_b) if s]

    pytest_env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "backend"),
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }
    backend_passed = 0
    backend_failed = 0
    pytest_rcs: list[int] = []
    with tempfile.TemporaryDirectory() as td:
        procs: list[tuple[subprocess.Popen[str], Path]] = []
        for idx, shard_files in enumerate(shards):
            xml_p = Path(td) / f"junit_{idx}.xml"
            btemp = Path(td) / f"basetemp_{idx}"
            cmd = [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                f"--basetemp={btemp}",
                f"--junitxml={xml_p}",
                *[f"tests/{fn}" for fn in shard_files],
            ]
            p = subprocess.Popen(
                cmd,
                cwd=str(REPO_ROOT / "backend"),
                env=pytest_env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            procs.append((p, xml_p))

        for p, xml_p in procs:
            p.communicate()
            pytest_rcs.append(p.returncode)
            if xml_p.is_file():
                root_el = ET.parse(xml_p).getroot()
                suites = list(root_el.findall("testsuite")) if root_el.tag == "testsuites" else [root_el]
                tot_t = sum(int(s.attrib.get("tests", "0")) for s in suites)
                tot_f = sum(int(s.attrib.get("failures", "0")) + int(s.attrib.get("errors", "0")) for s in suites)
                tot_sk = sum(int(s.attrib.get("skipped", "0")) for s in suites)
                backend_failed += tot_f
                backend_passed += max(0, tot_t - tot_f - tot_sk)
    pytest_rc = 0 if all(rc == 0 for rc in pytest_rcs) else max(pytest_rcs)

    ruff_bin = Path(sys.executable).parent / "ruff"
    ruff_res = run_cmd(
        [str(ruff_bin), "check", "--config", "backend/pyproject.toml", "--config", 'src=["backend"]', "backend"],
        REPO_ROOT,
    )

    fe_dir = REPO_ROOT / "frontend"
    vitest_res = run_cmd(["npm", "test"], fe_dir)
    clean_vt = re.sub(r"\x1b\[[0-9;]*m", "", vitest_res.stdout + "\n" + vitest_res.stderr)
    m_vt = re.search(r"pass\s+(\d+)", clean_vt) or re.search(r"(\d+)\s+passed", clean_vt)
    fe_passed = int(m_vt.group(1)) if m_vt else 0
    fe_build_res = run_cmd(["npm", "run", "build"], fe_dir)

    git_lineage_ok = (
        target_rev.returncode == 0
        and target_rev.stdout.strip() == EXPECTED_TARGET_HEAD
        and prior_rev.returncode == 0
        and prior_rev.stdout.strip() == EXPECTED_PRIOR_HEAD
        and closure_rev.returncode == 0
        and closure_rev.stdout.strip() == EXPECTED_PRIOR_CLOSURE_HEAD
        and init_rev.returncode == 0
        and init_rev.stdout.strip() == EXPECTED_INITIAL_STAGE2_HEAD
        and base_rev.returncode == 0
        and base_rev.stdout.strip() == EXPECTED_BASELINE_MAIN
        and mb_main.stdout.strip() == EXPECTED_BASELINE_MAIN
        and mb_prior.stdout.strip() == EXPECTED_PRIOR_HEAD
        and has_b5a3cc2
        and has_480f8e9
        and has_dadbbd0
        and has_23aba9a
        and has_28d3d31
        and changed_vs_prior == EXPECTED_DIFF_FILES_VS_PRIOR
    )
    frozen_zero_ok = all(len(v) == 0 for v in frozen_diffs.values()) and len(wt_modified) == 0
    wheel_ok = (
        wheel_prov["wheel_sha256"] == EXPECTED_WHEEL_SHA256
        and wheel_prov["installed_wheel_sha256"] == EXPECTED_WHEEL_SHA256
        and wheel_prov["wheel_sha256_matches_pin"] is True
        and wheel_prov["installed_wheel_files_verified"] == EXPECTED_WHEEL_FILES_COUNT
        and wheel_prov["source_commit"] == EXPECTED_NSAD_SOURCE_COMMIT
    )

    checks = {
        "git_lineage_verified": git_lineage_ok,
        "frozen_boundaries_zero_diff": frozen_zero_ok,
        "wheel_provenance_84_files_verified": wheel_ok,
        "pr26_probe_hashes_unmodified": pr26_probes["all_matched"],
        "pr27_probe_hashes_unmodified": pr27_probes["all_matched"],
        "pr28_probe_hashes_unmodified": pr28_probes["all_matched"],
        "a06_4slot_and_30s_limits_preserved": a06_limits["all_preserved"],
        "no_research_runtime_imports": import_hygiene["clean"],
        "backend_pytest_passed": pytest_rc == 0 and backend_failed == 0 and backend_passed >= 298,
        "backend_ruff_clean": ruff_res.returncode == 0,
        "frontend_vitest_passed": vitest_res.returncode == 0 and fe_passed >= 7,
        "frontend_build_passed": fe_build_res.returncode == 0,
    }

    return {
        "area": "STATIC-AND-TESTS-F07-FINAL-CLOSURE",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all(checks.values()),
        "checks": checks,
        "environment": {
            "os": platform.platform(),
            "kernel": platform.release(),
            "python": platform.python_version(),
            "cpu_model": cpu_model,
            "cpu_count": os.cpu_count() or 1,
            "standard_route_executed": True,
            "eligible_for_real_optimized": eligible_for_real_optimized,
            "standard_provenance_status": std_prov.get("status"),
            "optimized_probe_execution_info": opt_exec,
        },
        "git_audit_boundary": {
            "baseline_main": EXPECTED_BASELINE_MAIN,
            "initial_stage2_head": EXPECTED_INITIAL_STAGE2_HEAD,
            "prior_closure_head": EXPECTED_PRIOR_CLOSURE_HEAD,
            "prior_audited_head": EXPECTED_PRIOR_HEAD,
            "product_fix_commit": EXPECTED_PRODUCT_FIX_COMMIT,
            "target_head": EXPECTED_TARGET_HEAD,
            "commits_in_range": commit_list,
            "has_product_commit_b5a3cc2": has_b5a3cc2,
            "has_closure_commit_480f8e9": has_480f8e9,
            "has_f05_f06_commit_dadbbd0": has_dadbbd0,
            "has_f07_product_commit_23aba9a": has_23aba9a,
            "has_f07_head_commit_28d3d31": has_28d3d31,
            "changed_files_vs_prior_head": changed_vs_prior,
            "frozen_diffs_vs_baseline": frozen_diffs,
            "working_tree_product_modifications": wt_modified,
        },
        "wheel_provenance": wheel_prov,
        "pr26_unmodified_probes": pr26_probes,
        "pr27_unmodified_probes": pr27_probes,
        "pr28_unmodified_probes": pr28_probes,
        "a06_static_limits": a06_limits,
        "runtime_import_hygiene": import_hygiene,
        "test_suites": {
            "backend_pytest_returncode": pytest_rc,
            "backend_pytest_passed": backend_passed,
            "backend_pytest_failed": backend_failed,
            "backend_ruff_returncode": ruff_res.returncode,
            "frontend_vitest_returncode": vitest_res.returncode,
            "frontend_vitest_passed": fe_passed,
            "frontend_build_returncode": fe_build_res.returncode,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "qa" / "independent-control-p3-1-stage2-f07" / "raw" / "static_and_tests.json",
        help="Output path for static_and_tests.json",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out = run_static_f07()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"area": out["area"], "all_passed": out["all_passed"], "written": str(args.output)}))
    return 0 if out["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
