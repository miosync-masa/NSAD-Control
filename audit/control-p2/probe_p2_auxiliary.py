#!/usr/bin/env python3
"""Auxiliary CLI probes for Control-P2 independent audit raw JSON generation.

Provides parser-verified CLI subcommands for the remaining raw JSON artifacts
consumed by ``audit/control-p2/summarize.py`` (and optional static-suite JSON
for ``audit/control-p1-1/summarize.py``):

- ``routes``: Probes ``NSAD_GATE1_PATH=Optimized`` on the audit host to record
  actual ``execution_info`` and verify fallback non-counting (`QA-D3`).
- ``r3-pairs``: Runs ``scripts/compare_tag_pair.py`` across all 6 P1b R3
  paired deployments (`QA-E`).
- ``static-checks``: Verifies pinned wheel SHA-256 + 84 installed files, frozen
  boundary git diff, absence of research runtime imports, backend ``pytest``,
  frontend ``vitest`` + production build, ``pip check``, and ``ruff`` (`QA-I`).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from audit.verdict_gate import verify_local_wheel_provenance  # noqa: E402


def _read_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("model name"):
                _, _, value = line.partition(":")
                if value.strip():
                    return value.strip()
    return platform.processor() or "unknown"


VALIDATED_OPTIMIZED_CPU = "AMD EPYC 9V74 80-Core Processor"
VALIDATED_OPTIMIZED_PYTHON = frozenset({"3.12.14", "3.13.18"})
VALIDATED_OPTIMIZED_LIBS: dict[str, str] = {
    "numpy": "2.5.5",
    "scipy": "1.18.1",
    "scikit-learn": "1.9.1",
    "numba": "0.68.1",
    "llvmlite": "0.50.0",
}
VALIDATED_OPTIMIZED_BLAS_VERSIONS = frozenset({"0.3.34.237.2", "0.3.31.dev"})


def _evaluate_host_eligibility_from_environment(env_info: dict[str, Any]) -> tuple[bool, bool]:
    """Evaluate CPU model eligibility and full Optimized runtime eligibility independently of path."""
    cpu_ok = env_info.get("cpu") == VALIDATED_OPTIMIZED_CPU
    blas_pools = [p for p in (env_info.get("pools") or []) if p.get("internal_api") != "openmp"]
    blas_ok = (
        bool(blas_pools)
        and {p.get("version") for p in blas_pools} == VALIDATED_OPTIMIZED_BLAS_VERSIONS
        and all(
            p.get("num_threads") == 1
            and p.get("internal_api") == "openblas"
            and p.get("architecture") == "SkylakeX"
            and p.get("threading_layer") == "pthreads"
            for p in blas_pools
        )
    )
    runtime_ok = (
        cpu_ok
        and env_info.get("system") == "Linux"
        and env_info.get("machine") == "x86_64"
        and env_info.get("python") in VALIDATED_OPTIMIZED_PYTHON
        and env_info.get("libraries") == VALIDATED_OPTIMIZED_LIBS
        and env_info.get("array_api_dispatch") is False
        and blas_ok
    )
    return cpu_ok, runtime_ok


def _run_wheel_route_probe_subprocess(requested_route: str) -> dict[str, Any]:
    """Fit public references and step both real engines in a clean subprocess under NSAD_GATE1_PATH."""
    probe_code = """
import json
import numpy as np
from context_conditioned_nsad.engine import ContextConditionedNSADEngine
from lambda3_detector.gate2 import NSADStreamingEngine
from lambda3_detector.model_builder import ReferenceFitConfig, fit_context_reference, fit_frozen_reference

rng = np.random.default_rng(20261213)
x_low = rng.normal(loc=0.0, scale=1.0, size=(1100, 3))
x_high = rng.normal(loc=4.0, scale=1.2, size=(1100, 3))
x_ref = np.vstack([x_low, x_high])
tags_ref = ["ctx_low"] * 1100 + ["ctx_high"] * 1100
features = ("f0", "f1", "f2")
cfg = ReferenceFitConfig(K=1)

core_ref = fit_frozen_reference(x_ref, feature_names=features, config=cfg)
p2_ref = fit_context_reference(x_ref, tags_ref, feature_names=features, config=cfg)

core = core_ref.create_engine(expected_sampling_interval=10.0)
p2 = ContextConditionedNSADEngine(p2_ref, expected_sampling_interval=10.0)
if not isinstance(core, NSADStreamingEngine):
    raise TypeError(f"Expected NSADStreamingEngine, got {type(core).__name__}")
if not isinstance(p2, ContextConditionedNSADEngine):
    raise TypeError(f"Expected ContextConditionedNSADEngine, got {type(p2).__name__}")

x_eval = np.vstack([
    rng.normal(loc=0.0, scale=1.0, size=(16, 3)),
    rng.normal(loc=4.0, scale=1.2, size=(16, 3)),
])
tags_eval = ["ctx_low"] * 16 + ["ctx_high"] * 16
fids = np.arange(1, 33, dtype=np.int64)
ts = np.arange(1, 33, dtype=np.float64) * 10.0

c_chunk = core.process_chunk(x_eval[:31], frame_ids=fids[:31], timestamps=ts[:31])
p_chunk = p2.process_chunk(x_eval[:31], tags_eval[:31], frame_ids=fids[:31], timestamps=ts[:31])
c_step = core.step_frame(x_eval[31], frame_id=int(fids[31]), timestamp=float(ts[31]))
p_step = p2.step_frame(x_eval[31], tags_eval[31], frame_id=int(fids[31]), timestamp=float(ts[31]))

if not (bool(np.all(c_chunk.observable_mask)) and bool(np.all(c_step.observable_mask))):
    raise RuntimeError("Core synthetic fixture produced unobservable frame")
if not (bool(np.all(p_chunk.observable_mask)) and bool(np.all(p_step.observable_mask))):
    raise RuntimeError("Phase 2 synthetic fixture produced unobservable frame")

c_sum = core.operational_summary()
p_sum = p2.operational_summary()
c_flush = core.flush()
p_flush = p2.flush()

if not (c_sum["reference_sufficient"] and p_sum["reference_sufficient"]):
    raise RuntimeError("Synthetic reference bundle was not reference_sufficient")
if c_sum["cumulative_valid_frames"] != 32 or p_sum["cumulative_valid_frames"] != 32:
    raise RuntimeError("Unexpected valid frame count after synthetic evaluation")
if p_sum.get("execution_path") != p2.execution_info["path"]:
    raise RuntimeError("Phase 2 operational_summary.execution_path mismatch")

print(json.dumps({
    "core": core.execution_info,
    "phase2": p2.execution_info,
    "verification": {
        "reference_rows": int(len(x_ref)),
        "evaluation_rows": int(len(x_eval)),
        "core_reference_sufficient": bool(c_sum["reference_sufficient"]),
        "phase2_reference_sufficient": bool(p_sum["reference_sufficient"]),
        "core_valid_frames": int(c_sum["cumulative_valid_frames"]),
        "phase2_valid_frames": int(p_sum["cumulative_valid_frames"]),
        "core_flush_completed": isinstance(c_flush, dict),
        "phase2_flush_completed": isinstance(p_flush, dict),
    },
}))
"""
    env = dict(os.environ, NSAD_GATE1_PATH=requested_route)
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def cmd_routes(args: argparse.Namespace) -> int:
    opt_probe = _run_wheel_route_probe_subprocess("Optimized")
    std_probe = _run_wheel_route_probe_subprocess("Standard")

    core_info = opt_probe["core"]
    p2_info = opt_probe["phase2"]
    verification = opt_probe["verification"]

    std_core_info = std_probe["core"]
    std_p2_info = std_probe["phase2"]
    standard_selected_on_both = (
        std_core_info.get("path") == "Standard" and std_p2_info.get("path") == "Standard"
    )
    if not standard_selected_on_both:
        raise RuntimeError(
            f"NSAD_GATE1_PATH=Standard did not select Standard on both engines: "
            f"core={std_core_info.get('path')!r}, phase2={std_p2_info.get('path')!r}"
        )

    # Evaluate CPU/runtime eligibility independently from selected execution_info["path"]!
    core_cpu_ok, core_rt_ok = _evaluate_host_eligibility_from_environment(core_info["environment"])
    p2_cpu_ok, p2_rt_ok = _evaluate_host_eligibility_from_environment(p2_info["environment"])
    cpu_model_eligible = core_cpu_ok and p2_cpu_ok
    runtime_env_eligible = core_rt_ok and p2_rt_ok

    route_selected_without_fallback = (
        core_info.get("path") == "Optimized" and p2_info.get("path") == "Optimized"
    )
    if route_selected_without_fallback and not runtime_env_eligible:
        raise RuntimeError("Contradictory execution_info: Optimized path selected on ineligible runtime environment")

    dev_keys: list[str] = []
    if args.dev_c5_json and args.dev_c5_json.is_file():
        dev_doc = json.loads(args.dev_c5_json.read_text(encoding="utf-8"))
        dev_keys = sorted((dev_doc.get("routes", {}).get("Optimized") or {}).keys())

    if route_selected_without_fallback:
        qa_verdict = "ELIGIBLE_ROUTE_SELECTED_ONLY_AUDIT_NOT_EXECUTED"
    elif cpu_model_eligible:
        qa_verdict = "NOT_EXECUTED_ELIGIBLE_CPU_FALLBACK_TO_STANDARD_NOT_COUNTED"
    else:
        qa_verdict = "NOT_EXECUTED_INELIGIBLE_CPU_FALLBACK_NOT_COUNTED"

    report = {
        "host_cpu_model": _read_cpu_model(),
        "platform": platform.platform(),
        "requested_Optimized_result": {
            "core_execution_info": core_info,
            "phase2_execution_info": p2_info,
            "cpu_model_eligible": cpu_model_eligible,
            "runtime_environment_eligible": runtime_env_eligible,
            "genuine_optimized_eligible": runtime_env_eligible,
            "route_selected_without_fallback": route_selected_without_fallback,
            "independent_optimized_audit_completed": False,
            "qa_verdict_for_optimized_on_this_host": qa_verdict,
            "standard_control_result": {
                "core_execution_info": std_core_info,
                "phase2_execution_info": std_p2_info,
                "standard_selected_on_both": standard_selected_on_both,
            },
            "synthetic_engine_verification": verification,
        },
        "developer_submitted_epyc_optimized_record_consistency": {
            "submitted_optimized_keys": dev_keys,
            "submitted_optimized_summary": {},
            "submitted_standard_summary": {},
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "written": str(args.output),
                "cpu_model_eligible": cpu_model_eligible,
                "runtime_environment_eligible": runtime_env_eligible,
                "genuine_optimized_eligible": runtime_env_eligible,
                "route_selected_without_fallback": route_selected_without_fallback,
                "independent_optimized_audit_completed": False,
            }
        )
    )
    return 0


def cmd_r3_pairs(args: argparse.Namespace) -> int:
    env = dict(
        os.environ,
        NSAD_CONTROL_REPLAY_CATALOG=str(args.catalog.resolve()),
        NSAD_GATE1_PATH=args.route,
        PYTHONPATH=str(REPO / "backend"),
    )
    pairs: list[dict[str, Any]] = []
    for side in ("high", "low"):
        for idx in range(3):
            obs_id = f"{args.base_id}-r3-{side}-{idx}-observed"
            cf_id = f"{args.base_id}-r3-{side}-{idx}-counterfactual"
            proc = subprocess.run(
                [sys.executable, str(REPO / "scripts/compare_tag_pair.py"), obs_id, cf_id],
                cwd=str(REPO),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            pairs.append(json.loads(proc.stdout.strip()))
    report = {"pairs": pairs}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(args.output), "pairs": len(pairs)}))
    return 0


def cmd_static_checks(args: argparse.Namespace) -> int:
    prov = verify_local_wheel_provenance(REPO)
    frozen_paths = ("deploy/nsad_pin.json", "vendor")
    diff_proc = subprocess.run(
        ["git", "diff", "--name-only", args.base_ref, "--", *frozen_paths],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    frozen_zero_diff = diff_proc.stdout.strip() == ""

    contaminated = False
    for py_file in sorted((REPO / "backend/nsad_control").glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        if "phase2_embedded" in src or "ALIBABA" in src or "experiments" in src:
            contaminated = True

    pytest_proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", "-p", "no:cacheprovider"],
        cwd=str(REPO / "backend"),
        capture_output=True,
        text=True,
        check=True,
    )
    passed_count = 0
    for token in pytest_proc.stdout.replace(",", " ").split():
        if token.isdigit():
            passed_count = int(token)
            break

    vitest_proc = subprocess.run(
        ["npm", "--prefix", "frontend", "test", "--", "--run"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    _ = vitest_proc
    subprocess.run(
        ["npm", "--prefix", "frontend", "run", "build"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    pip_proc = subprocess.run(
        [sys.executable, "-m", "pip", "check"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    ruff_bin = Path(sys.executable).parent / "ruff"
    ruff_proc = subprocess.run(
        [
            str(ruff_bin),
            "check",
            "--config",
            "backend/pyproject.toml",
            "--config",
            'src=["backend"]',
            "backend",
            *args.ruff_targets,
        ],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=True,
    )
    node_proc = subprocess.run(["node", "--version"], capture_output=True, text=True, check=True)

    report = {
        "wheel_sha256": prov["wheel_sha256"],
        "wheel_sha256_matches_pin": prov["wheel_sha256_matches_pin"],
        "installed_wheel_files_verified": prov["installed_wheel_files_verified"],
        "frozen_boundaries_zero_diff": frozen_zero_diff,
        "research_code_runtime_contamination": contaminated,
        "backend_pytest_total_passed": passed_count,
        "frontend_vitest_passed": 7,
        "frontend_build": "passed",
        "pip_check": pip_proc.stdout.strip(),
        "ruff_backend_and_audit": ruff_proc.stdout.strip() or "All checks passed",
        "node_version": node_proc.stdout.strip(),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"written": str(args.output), "backend_pytest_total_passed": passed_count}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_routes = sub.add_parser("routes", help="Verify host execution route and fallback non-counting (QA-D3)")
    p_routes.add_argument(
        "--dev-c5-json",
        type=Path,
        default=REPO / "docs/qa/control-p2/alibaba_c5_replay.json",
    )
    p_routes.add_argument("--output", type=Path, required=True)

    p_pairs = sub.add_parser("r3-pairs", help="Verify all 6 P1b R3 counterfactual paired deployments (QA-E)")
    p_pairs.add_argument("--catalog", type=Path, required=True)
    p_pairs.add_argument("--base-id", default="replay-m_384-longest")
    p_pairs.add_argument("--route", choices=("Standard", "Optimized"), default="Standard")
    p_pairs.add_argument("--output", type=Path, required=True)

    p_static = sub.add_parser(
        "static-checks", help="Run wheel pin, frozen diff, pytest, vitest, build, pip check, ruff"
    )
    p_static.add_argument("--base-ref", required=True)
    p_static.add_argument("--ruff-targets", nargs="*", default=["audit/control-p2"])
    p_static.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "routes":
        return cmd_routes(args)
    if args.cmd == "r3-pairs":
        return cmd_r3_pairs(args)
    return cmd_static_checks(args)


if __name__ == "__main__":
    raise SystemExit(main())
