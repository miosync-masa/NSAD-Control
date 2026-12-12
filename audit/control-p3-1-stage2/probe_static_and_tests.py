#!/usr/bin/env python3
"""Static boundary, wheel provenance, CPU route eligibility, and test-suite verification for Control-P3.1 Stage 2."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from verdict_gate import (  # noqa: E402
    EXPECTED_NSAD_SOURCE_COMMIT,
    EXPECTED_WHEEL_FILES_COUNT,
    EXPECTED_WHEEL_SHA256,
    verify_local_wheel_provenance,
)

REPO_ROOT = THIS_DIR.parents[1]
EXPECTED_TARGET_HEAD = "8f5822ce6df86767fb192b0f2ef6ec7a537f85aa"
EXPECTED_BASELINE_MAIN = "cf7c22406b82b6a791ac65a6cb778cd2d6e0ea71"
EXPECTED_PRODUCT_COMMIT_PREFIX = "b5a3cc2"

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


def run_static_and_tests() -> dict[str, Any]:
    t0 = time.monotonic()

    # 1. Git lineage and frozen-asset zero-diff checks against target commit
    target_rev = run_cmd(["git", "rev-parse", EXPECTED_TARGET_HEAD], REPO_ROOT)
    base_rev = run_cmd(["git", "rev-parse", EXPECTED_BASELINE_MAIN], REPO_ROOT)
    merge_base = run_cmd(["git", "merge-base", EXPECTED_BASELINE_MAIN, EXPECTED_TARGET_HEAD], REPO_ROOT)
    log_commits = run_cmd(
        ["git", "log", "--format=%H", f"{EXPECTED_BASELINE_MAIN}..{EXPECTED_TARGET_HEAD}"],
        REPO_ROOT,
    )
    commit_list = [ln.strip() for ln in log_commits.stdout.splitlines() if ln.strip()]
    has_product_commit = any(c.startswith(EXPECTED_PRODUCT_COMMIT_PREFIX) for c in commit_list)

    frozen_diffs: dict[str, list[str]] = {}
    for rel in FROZEN_PATHS_FROM_BASELINE:
        diff_res = run_cmd(
            ["git", "diff", "--name-status", EXPECTED_BASELINE_MAIN, EXPECTED_TARGET_HEAD, "--", rel],
            REPO_ROOT,
        )
        lines = [ln.strip() for ln in diff_res.stdout.splitlines() if ln.strip()]
        frozen_diffs[rel] = lines

    # Also verify working tree has zero modifications to product/baseline files relative to EXPECTED_TARGET_HEAD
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
        ],
        REPO_ROOT,
    )
    wt_modified = [ln.strip() for ln in product_wt_diff.stdout.splitlines() if ln.strip()]

    # 2. Wheel provenance (SHA-256 + all 84 installed files)
    wheel_prov = verify_local_wheel_provenance(REPO_ROOT)

    # 3. Runtime research-dependency hygiene & route eligibility
    import_hygiene = check_runtime_research_imports(REPO_ROOT / "backend" / "nsad_control")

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
    # Genuine Optimized requires engine.execution_info["path"] == "Optimized" (no fallback to Standard)
    eligible_for_real_optimized = str(opt_exec.get("path", "Standard")) == "Optimized"

    # 4. Backend pytest & ruff (2 isolated 1-thread workers across the 2 vCPUs covering 100% of test_*.py files)
    import tempfile
    import xml.etree.ElementTree as ET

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

    # 5. Frontend npm test (node --test) & npm run build (tsc --noEmit && vite build), matching ci.yml
    fe_dir = REPO_ROOT / "frontend"
    vitest_res = run_cmd(["npm", "test"], fe_dir)
    clean_vt = re.sub(r"\x1b\[[0-9;]*m", "", vitest_res.stdout + "\n" + vitest_res.stderr)
    m_vt = re.search(r"pass\s+(\d+)", clean_vt)
    frontend_passed = int(m_vt.group(1)) if m_vt else 0

    build_res = run_cmd(["npm", "run", "build"], fe_dir)

    frozen_clean = all(len(v) == 0 for v in frozen_diffs.values()) and len(wt_modified) == 0
    git_lineage_ok = (
        target_rev.returncode == 0
        and target_rev.stdout.strip() == EXPECTED_TARGET_HEAD
        and base_rev.returncode == 0
        and base_rev.stdout.strip() == EXPECTED_BASELINE_MAIN
        and merge_base.stdout.strip() == EXPECTED_BASELINE_MAIN
        and has_product_commit
    )

    checks = {
        "git_lineage_verified": git_lineage_ok,
        "frozen_boundaries_zero_diff": frozen_clean,
        "wheel_provenance_84_files_verified": (
            wheel_prov["wheel_sha256"] == EXPECTED_WHEEL_SHA256
            and wheel_prov["source_commit"] == EXPECTED_NSAD_SOURCE_COMMIT
            and wheel_prov["installed_wheel_files_verified"] == EXPECTED_WHEEL_FILES_COUNT
        ),
        "no_research_runtime_imports": import_hygiene["clean"],
        "backend_pytest_passed": pytest_rc == 0 and backend_failed == 0 and backend_passed >= 218,
        "backend_ruff_clean": ruff_res.returncode == 0,
        "frontend_vitest_passed": vitest_res.returncode == 0 and frontend_passed >= 7,
        "frontend_build_passed": build_res.returncode == 0,
    }

    return {
        "area": "STATIC-AND-TESTS",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "all_passed": all(checks.values()),
        "checks": checks,
        "environment": {
            "os": platform.platform(),
            "kernel": platform.release(),
            "python": sys.version.split()[0],
            "cpu_model": cpu_model,
            "cpu_count": os.cpu_count(),
            "standard_route_executed": True,
            "eligible_for_real_optimized": eligible_for_real_optimized,
            "standard_provenance_status": std_prov.get("status"),
            "optimized_probe_execution_info": opt_exec,
        },
        "git_audit_boundary": {
            "baseline_main": EXPECTED_BASELINE_MAIN,
            "target_head": EXPECTED_TARGET_HEAD,
            "commits_in_range": commit_list,
            "has_product_commit_b5a3cc2": has_product_commit,
            "frozen_diffs_vs_baseline": frozen_diffs,
            "working_tree_product_modifications": wt_modified,
        },
        "wheel_provenance": wheel_prov,
        "runtime_import_hygiene": import_hygiene,
        "test_suites": {
            "backend_pytest_returncode": pytest_rc,
            "backend_pytest_passed": backend_passed,
            "backend_pytest_failed": backend_failed,
            "backend_ruff_returncode": ruff_res.returncode,
            "frontend_vitest_returncode": vitest_res.returncode,
            "frontend_vitest_passed": frontend_passed,
            "frontend_build_returncode": build_res.returncode,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_static_and_tests()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "area": "STATIC-AND-TESTS",
                "all_passed": report["all_passed"],
                "backend_pytest_passed": report["test_suites"]["backend_pytest_passed"],
                "frontend_vitest_passed": report["test_suites"]["frontend_vitest_passed"],
                "eligible_for_real_optimized": report["environment"]["eligible_for_real_optimized"],
                "written": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
